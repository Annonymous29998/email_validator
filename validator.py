#!/usr/bin/env python3
"""Bulk-validate emails via format checks, MX lookup, and SMTP RCPT probes."""

from __future__ import annotations

import argparse
import csv
import random
import re
import smtplib
import socket
import string
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import dns.exception
import dns.resolver

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")

ACCEPT_CODES = {250, 251}
TEMP_CODES = {421, 450, 451, 452, 455}

# Consumer mailbox hosts that accept or reject RCPT without revealing real mailboxes.
OPAQUE_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "msn.com",
    "yahoo.com",
    "ymail.com",
    "yahoo.co.uk",
    "icloud.com",
    "me.com",
    "mac.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "gmx.com",
    "gmx.net",
    "zoho.com",
    "mail.com",
}

EXPORT_FILENAMES = {
    "all": "all_results.csv",
    "valid": "valid_emails.csv",
    "catch_all": "catch_all_emails.csv",
    "invalid": "invalid_emails.csv",
    "unknown": "unknown_emails.csv",
}


STATUS_LABELS = {
    "valid": "Valid",
    "catch_all": "Catch-all",
    "invalid": "Invalid",
    "unknown": "Unknown",
}


@dataclass(frozen=True)
class CheckResult:
    email: str
    status: str
    category: str  # valid | catch_all | invalid | unknown
    reason: str = ""
    domain: str = ""
    format_ok: Optional[bool] = None
    mx_ok: Optional[bool] = None


@dataclass
class DomainInfo:
    mx_hosts: List[str]
    is_catch_all: Optional[bool] = None
    error: Optional[str] = None
    smtp_error: Optional[str] = None


def email_domain(email: str) -> str:
    if "@" not in email:
        return ""
    return email.rsplit("@", 1)[1].lower()


def make_result(
    email: str,
    category: str,
    reason: str,
    format_ok: Optional[bool] = None,
    mx_ok: Optional[bool] = None,
) -> CheckResult:
    return CheckResult(
        email=email,
        status=STATUS_LABELS[category],
        category=category,
        reason=reason,
        domain=email_domain(email),
        format_ok=format_ok,
        mx_ok=mx_ok,
    )


def check_format(email: str) -> Tuple[bool, str]:
    """Return (ok, reason) using the same style of format reasons as EmailFilter."""
    if not email:
        return False, "Empty address"
    if "@" not in email:
        return False, "Missing @ symbol"
    if email.count("@") != 1:
        return False, "Multiple @ symbols"
    if len(email) > 254:
        return False, "Email too long"
    local, domain = email.split("@", 1)
    if not local:
        return False, "Empty local part"
    if len(local) > 64:
        return False, "Local part too long"
    if local.startswith(".") or local.endswith("."):
        return False, "Leading/trailing dot"
    if ".." in local:
        return False, "Double dot in address"
    if not re.match(r"^[a-zA-Z0-9._%+-]+$", local):
        return False, "Invalid local characters"
    if not domain:
        return False, "Empty domain"
    if ".." in domain:
        return False, "Double dot in domain"
    if "." not in domain:
        return False, "Missing TLD"
    tld = domain.rsplit(".", 1)[-1]
    if len(tld) < 2 or not tld.isalpha():
        return False, "TLD too short"
    if not EMAIL_RE.match(email):
        return False, "Invalid domain characters"
    return True, "Valid format"


def is_valid_email_format(email: str) -> bool:
    return check_format(email)[0]


def normalize_email(email: str) -> str:
    email = email.strip()
    if "@" not in email:
        return email
    local, domain = email.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


def classify_rcpt_code(code: int) -> str:
    """Map an SMTP RCPT reply to accept, reject, or temp."""
    if code in ACCEPT_CODES:
        return "accept"
    if code in TEMP_CODES or 400 <= code < 500:
        return "temp"
    if 500 <= code < 600:
        return "reject"
    return "temp"


def generate_nonsense_user(domain: str) -> str:
    token = "".join(random.choices(string.ascii_lowercase + string.digits, k=20))
    return f"no-mailbox-{token}@{domain}"


def idna_domain(domain: str) -> str:
    try:
        return domain.encode("idna").decode("ascii")
    except UnicodeError:
        return domain


def is_opaque_provider(domain: str) -> bool:
    return domain.lower() in OPAQUE_DOMAINS


class Stopped(Exception):
    """Raised when the user hits Stop during a check."""


def describe_probe_error(err: Optional[str]) -> str:
    text = (err or "could not reach mail server").strip()
    lower = text.lower()
    if "stopped" in lower:
        return "Stopped by user"
    if any(
        token in lower
        for token in (
            "refused",
            "10061",
            "10060",
            "errno 61",
            "10013",
            "permission denied",
            "blocked",
            "timed out",
            "timeout",
        )
    ):
        return "Could not reach mail server (port 25 may be blocked by your network)"
    if "disconnected" in lower:
        return "Mail server disconnected"
    return text or "Could not reach mail server"


def emails_for_category(results: Iterable[CheckResult], category: str) -> List[str]:
    if category == "all":
        return [row.email for row in results]
    return [row.email for row in results if row.category == category]


class EmailValidator:
    def __init__(
        self,
        timeout: int = 10,
        delay: float = 0.4,
        cancel_event: Optional[Event] = None,
        probe_smtp: bool = True,
    ) -> None:
        self.timeout = timeout
        self.delay = delay
        self.cancel_event = cancel_event
        self.probe_smtp = probe_smtp
        self._resolver = dns.resolver.Resolver()
        self._resolver.lifetime = timeout
        self._resolver.timeout = timeout
        self._domain_info: Dict[str, DomainInfo] = {}
        self._cache_lock = Lock()
        self._domain_locks: Dict[str, Lock] = {}
        self._last_probe: Dict[str, float] = {}
        self._connect_failures = 0
        self._connect_successes = 0
        self._smtp_unreachable = False
        self._smtp_fail_limit = 3

    def _cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def _lock_for(self, domain: str) -> Lock:
        with self._cache_lock:
            return self._domain_locks.setdefault(domain, Lock())

    def _acquire_domain(self, domain: str) -> Lock:
        lock = self._lock_for(domain)
        while True:
            if self._cancelled():
                raise Stopped()
            if lock.acquire(timeout=0.15):
                return lock

    def _throttle(self, domain: str) -> None:
        if self.delay <= 0:
            return
        with self._cache_lock:
            last = self._last_probe.get(domain, 0.0)
            wait = self.delay - (time.time() - last)
        end = time.monotonic() + max(0.0, wait)
        while time.monotonic() < end:
            if self._cancelled():
                raise Stopped()
            time.sleep(min(0.15, end - time.monotonic()))
        with self._cache_lock:
            self._last_probe[domain] = time.time()

    def resolve_mx(self, domain: str) -> List[str]:
        answers = self._resolver.resolve(idna_domain(domain), "MX")
        records = sorted(answers, key=lambda r: r.preference)
        hosts = [str(r.exchange).rstrip(".") for r in records]
        if not hosts:
            raise dns.resolver.NoAnswer
        return hosts

    def _connect_socket(self, host: str, port: int = 25) -> socket.socket:
        deadline = time.monotonic() + self.timeout
        last_exc: Optional[BaseException] = None
        while time.monotonic() < deadline:
            if self._cancelled():
                raise Stopped()
            slice_timeout = min(0.4, max(0.05, deadline - time.monotonic()))
            try:
                return socket.create_connection((host, port), timeout=slice_timeout)
            except socket.timeout as exc:
                last_exc = exc
            except OSError as exc:
                text = str(exc).lower()
                if exc.errno in (110, 10060, 10035) or "timed out" in text or "timeout" in text:
                    last_exc = exc
                    continue
                raise
        raise TimeoutError("timed out") from last_exc

    def _open_smtp(self, host: str) -> smtplib.SMTP:
        sock = self._connect_socket(host)
        smtp = smtplib.SMTP()
        smtp.timeout = self.timeout
        smtp.sock = sock
        code, msg = smtp.getreply()
        if code != 220:
            smtp.close()
            raise smtplib.SMTPConnectError(code, msg)
        smtp.ehlo_or_helo_if_needed()
        if smtp.has_extn("starttls"):
            smtp.starttls()
            smtp.ehlo()
        return smtp

    def _mail_from(self, smtp: smtplib.SMTP) -> None:
        try:
            smtp.mail("")
            return
        except smtplib.SMTPSenderRefused:
            pass
        smtp.rset()
        smtp.mail("probe@localhost")

    def _rcpt(self, smtp: smtplib.SMTP, address: str) -> int:
        try:
            code, _ = smtp.rcpt(address)
            return int(code)
        except smtplib.SMTPRecipientsRefused as exc:
            refused = list(exc.recipients.values())
            if refused:
                return int(refused[0][0])
            return 550
        except smtplib.SMTPResponseException as exc:
            return int(exc.smtp_code)

    def get_domain_info(self, domain: str) -> DomainInfo:
        with self._cache_lock:
            cached = self._domain_info.get(domain)
            if cached is not None:
                return cached

        try:
            info = DomainInfo(mx_hosts=self.resolve_mx(domain))
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
            info = DomainInfo(mx_hosts=[], error="Invalid - domain not found")
        except dns.exception.Timeout:
            info = DomainInfo(mx_hosts=[], error="Unknown - DNS timeout")
        except Exception as exc:
            info = DomainInfo(mx_hosts=[], error=f"Unknown - DNS error: {exc}")

        with self._cache_lock:
            existing = self._domain_info.get(domain)
            if existing is not None:
                return existing
            self._domain_info[domain] = info
            return info

    def _remember_catch_all(self, domain: str, is_catch_all: Optional[bool]) -> None:
        if is_catch_all is None:
            return
        with self._cache_lock:
            info = self._domain_info.get(domain)
            if info is not None and info.is_catch_all is None:
                info.is_catch_all = is_catch_all

    def _note_connect_failure(self) -> None:
        with self._cache_lock:
            self._connect_failures += 1
            if self._connect_successes == 0 and self._connect_failures >= self._smtp_fail_limit:
                self._smtp_unreachable = True

    def _note_connect_success(self) -> None:
        with self._cache_lock:
            self._connect_successes += 1
            self._connect_failures = 0
            self._smtp_unreachable = False

    def probe_mailbox(self, email: str, domain: str, mx_hosts: List[str], need_catch_all: bool) -> Tuple[Optional[int], Optional[bool], Optional[str]]:
        if self._cancelled():
            raise Stopped()
        if self._smtp_unreachable:
            return None, None, "port 25 blocked"
        last_error: Optional[str] = None
        for host in mx_hosts[:2]:
            if self._cancelled():
                raise Stopped()
            self._throttle(domain)
            try:
                smtp = self._open_smtp(host)
                self._note_connect_success()
                try:
                    self._mail_from(smtp)
                    code = self._rcpt(smtp, email)
                    catch_all: Optional[bool] = None
                    if need_catch_all and classify_rcpt_code(code) == "accept":
                        nonsense_code = self._rcpt(smtp, generate_nonsense_user(domain))
                        kind = classify_rcpt_code(nonsense_code)
                        if kind == "accept":
                            catch_all = True
                        elif kind == "reject":
                            catch_all = False
                    return code, catch_all, None
                finally:
                    try:
                        smtp.quit()
                    except smtplib.SMTPException:
                        smtp.close()
            except smtplib.SMTPServerDisconnected:
                last_error = "server disconnected"
            except Stopped:
                raise
            except (TimeoutError, smtplib.SMTPConnectError, OSError) as exc:
                if self._cancelled():
                    raise Stopped()
                last_error = str(exc) or exc.__class__.__name__
                self._note_connect_failure()
                if self._smtp_unreachable:
                    return None, None, "port 25 blocked"
                break
            except smtplib.SMTPException as exc:
                last_error = str(exc) or exc.__class__.__name__
        return None, None, last_error or "could not reach mail server"

    def check_email(self, email: str) -> CheckResult:
        email = normalize_email(email)
        format_ok, format_reason = check_format(email)
        if not format_ok:
            return make_result(email, "invalid", format_reason, format_ok=False, mx_ok=False)
        if self._cancelled():
            raise Stopped()

        domain = email.split("@", 1)[1]
        lock = self._acquire_domain(domain)
        try:
            info = self.get_domain_info(domain)
            if not info.mx_hosts:
                error = info.error or "Invalid - domain not found"
                if error.startswith("Unknown"):
                    reason = "DNS check timed out" if "timeout" in error.lower() else "DNS lookup failed"
                    return make_result(email, "unknown", reason, format_ok=True, mx_ok=None)
                return make_result(email, "invalid", "No mail server found", format_ok=True, mx_ok=False)

            if not self.probe_smtp:
                if is_opaque_provider(domain):
                    return make_result(
                        email,
                        "unknown",
                        "MX found; this provider does not confirm mailboxes",
                        format_ok=True,
                        mx_ok=True,
                    )
                return make_result(
                    email,
                    "valid",
                    "Mail server found (MX). Mailbox was not probed.",
                    format_ok=True,
                    mx_ok=True,
                )

            if info.smtp_error or self._smtp_unreachable:
                return make_result(
                    email,
                    "unknown",
                    describe_probe_error(info.smtp_error or "port 25 blocked"),
                    format_ok=True,
                    mx_ok=True,
                )

            need_catch_all = info.is_catch_all is None
            code, catch_all, err = self.probe_mailbox(email, domain, info.mx_hosts, need_catch_all)
            self._remember_catch_all(domain, catch_all)

            if code is None:
                if self._cancelled() or (err and "stopped" in err.lower()):
                    raise Stopped()
                info.smtp_error = err or "port 25 blocked"
                return make_result(email, "unknown", describe_probe_error(err), format_ok=True, mx_ok=True)

            kind = classify_rcpt_code(code)
            opaque = is_opaque_provider(domain)
            if kind == "temp":
                return make_result(
                    email,
                    "unknown",
                    f"Mail server returned a temporary error ({code})",
                    format_ok=True,
                    mx_ok=True,
                )
            if kind == "reject":
                if opaque:
                    return make_result(
                        email,
                        "unknown",
                        "Provider does not confirm whether this mailbox exists",
                        format_ok=True,
                        mx_ok=True,
                    )
                return make_result(
                    email,
                    "invalid",
                    f"Mail server rejected this username ({code})",
                    format_ok=True,
                    mx_ok=True,
                )

            is_catch_all = info.is_catch_all
            if is_catch_all is True:
                return make_result(
                    email,
                    "catch_all",
                    "Domain accepts all addresses (catch-all)",
                    format_ok=True,
                    mx_ok=True,
                )
            if opaque:
                return make_result(
                    email,
                    "unknown",
                    "Provider does not confirm whether this mailbox exists",
                    format_ok=True,
                    mx_ok=True,
                )
            if is_catch_all is False:
                return make_result(
                    email,
                    "valid",
                    "Mailbox accepted; fake address was rejected",
                    format_ok=True,
                    mx_ok=True,
                )
            return make_result(
                email,
                "unknown",
                "Mailbox accepted, but catch-all could not be confirmed",
                format_ok=True,
                mx_ok=True,
            )
        finally:
            lock.release()


def parse_email_text(text: str) -> List[str]:
    """Pull unique emails from pasted or file text (one per line, commas, or semicolons)."""
    seen = set()
    emails: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for part in re.split(r"[,;]+", stripped):
            email = normalize_email(part)
            if not email or "@" not in email or email in seen:
                continue
            seen.add(email)
            emails.append(email)
    return emails


def read_emails_from_file(file_path: str) -> List[str]:
    path = Path(file_path)
    try:
        emails = parse_email_text(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"File {file_path} not found. Check the path and try again.")
        return []
    except OSError as exc:
        print(f"Could not read {file_path}: {exc}")
        return []
    if not emails:
        print("File is empty. No emails to check.")
    return emails


def save_to_csv(rows: Iterable[CheckResult], filename: Path, quiet: bool = False) -> None:
    rows = list(rows)
    filename.parent.mkdir(parents=True, exist_ok=True)
    with filename.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Email", "Domain", "Status", "Reason", "Format", "MX"])
        writer.writerows(
            (
                row.email,
                row.domain,
                row.status,
                row.reason,
                "Pass" if row.format_ok else ("Fail" if row.format_ok is False else "—"),
                "Pass" if row.mx_ok else ("Fail" if row.mx_ok is False else "—"),
            )
            for row in rows
        )
    if not quiet:
        if rows:
            print(f"Saved {len(rows)} emails to {filename}")
        else:
            print(f"No emails to save to {filename}.")


def empty_buckets() -> Dict[str, List[CheckResult]]:
    return {"valid": [], "catch_all": [], "invalid": [], "unknown": []}


def validate_email_list(
    emails: List[str],
    max_workers: int = 10,
    timeout: int = 10,
    delay: float = 0.4,
    output_dir: str = ".",
    write_csv: bool = True,
    on_result: Optional[Callable[[CheckResult, int, int], None]] = None,
    cancel_event: Optional[Event] = None,
    probe_smtp: bool = True,
) -> Dict[str, List[CheckResult]]:
    if not emails:
        if on_result is None:
            print("No emails to validate.")
        return empty_buckets()

    validator = EmailValidator(
        timeout=timeout, delay=delay, cancel_event=cancel_event, probe_smtp=probe_smtp
    )
    buckets = empty_buckets()
    start_time = time.time()
    total = len(emails)
    done = 0
    cancelled = False

    executor = ThreadPoolExecutor(max_workers=max_workers)
    try:
        futures = {executor.submit(validator.check_email, email): email for email in emails}
        for future in as_completed(futures):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            email = futures[future]
            try:
                result = future.result()
            except Stopped:
                cancelled = True
                break
            except Exception as exc:
                result = make_result(email, "unknown", f"Unexpected error: {exc}")
            done += 1
            buckets[result.category].append(result)
            if on_result is not None:
                on_result(result, done, total)
            else:
                print(f"[{done}/{total}] {result.email}: {result.status} — {result.reason}")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    if write_csv:
        out = Path(output_dir)
        quiet = on_result is not None
        save_to_csv(buckets["valid"], out / EXPORT_FILENAMES["valid"], quiet=quiet)
        save_to_csv(buckets["catch_all"], out / EXPORT_FILENAMES["catch_all"], quiet=quiet)
        save_to_csv(buckets["invalid"], out / EXPORT_FILENAMES["invalid"], quiet=quiet)
        save_to_csv(buckets["unknown"], out / EXPORT_FILENAMES["unknown"], quiet=quiet)

    if on_result is None:
        elapsed = time.time() - start_time
        if cancelled:
            print("Stopped early.")
        print(
            f"Finished {done}/{total} emails in {elapsed:.2f}s "
            f"(valid={len(buckets['valid'])}, catch-all={len(buckets['catch_all'])}, "
            f"invalid={len(buckets['invalid'])}, unknown={len(buckets['unknown'])})"
        )
    return buckets


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate emails with MX lookup and SMTP RCPT probes."
    )
    parser.add_argument(
        "input_file",
        nargs="?",
        default="emails.txt",
        help="Text file with one email per line (default: emails.txt)",
    )
    parser.add_argument("-o", "--output-dir", default=".", help="Directory for CSV results")
    parser.add_argument("-w", "--workers", type=int, default=10, help="Concurrent probes")
    parser.add_argument("-t", "--timeout", type=int, default=10, help="DNS/SMTP timeout in seconds")
    parser.add_argument(
        "-d",
        "--delay",
        type=float,
        default=0.4,
        help="Minimum seconds between SMTP probes to the same domain (default: 0.4)",
    )
    parser.add_argument(
        "--mx-only",
        action="store_true",
        help="Skip SMTP mailbox probes (works when port 25 is blocked)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    emails = read_emails_from_file(args.input_file)
    if not emails:
        return 1
    validate_email_list(
        emails,
        max_workers=max(1, args.workers),
        timeout=max(1, args.timeout),
        delay=max(0.0, args.delay),
        output_dir=args.output_dir,
        probe_smtp=not args.mx_only,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
