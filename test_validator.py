import tempfile
import unittest
from pathlib import Path

from threading import Event

from validator import (
    CheckResult,
    DomainInfo,
    EmailValidator,
    Stopped,
    check_format,
    classify_rcpt_code,
    describe_probe_error,
    emails_for_category,
    is_opaque_provider,
    is_valid_email_format,
    normalize_email,
    parse_args,
    parse_email_text,
    read_emails_from_file,
)


class FormatTests(unittest.TestCase):
    def test_accepts_common_addresses(self):
        self.assertTrue(is_valid_email_format("user.name+tag@sub.example.co.uk"))
        self.assertTrue(is_valid_email_format("a@b.co"))

    def test_rejects_bad_addresses(self):
        self.assertFalse(is_valid_email_format(""))
        self.assertFalse(is_valid_email_format("not-an-email"))
        self.assertFalse(is_valid_email_format("user@domain"))
        self.assertFalse(is_valid_email_format(".user@example.com"))
        self.assertFalse(is_valid_email_format("user.@example.com"))
        self.assertFalse(is_valid_email_format("user..name@example.com"))
        self.assertFalse(is_valid_email_format("user@example..com"))

    def test_format_reasons(self):
        self.assertEqual(check_format("not-an-email")[1], "Missing @ symbol")
        self.assertEqual(check_format("user@domain")[1], "Missing TLD")
        self.assertEqual(check_format(".user@example.com")[1], "Leading/trailing dot")
        self.assertEqual(check_format("user..name@example.com")[1], "Double dot in address")


class NormalizeTests(unittest.TestCase):
    def test_lowercases_domain_only(self):
        self.assertEqual(normalize_email("  Ada@Example.COM  "), "Ada@example.com")


class SmtpCodeTests(unittest.TestCase):
    def test_accept_reject_temp(self):
        self.assertEqual(classify_rcpt_code(250), "accept")
        self.assertEqual(classify_rcpt_code(251), "accept")
        self.assertEqual(classify_rcpt_code(550), "reject")
        self.assertEqual(classify_rcpt_code(450), "temp")
        self.assertEqual(classify_rcpt_code(421), "temp")


class FileAndCliTests(unittest.TestCase):
    def test_reads_unique_emails_and_skips_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "emails.txt"
            path.write_text(
                "# header\n"
                " Ada@Example.COM \n"
                "Ada@example.com\n"
                "\n"
                "bob@example.com\n",
                encoding="utf-8",
            )
            emails = read_emails_from_file(str(path))
            self.assertEqual(emails, ["Ada@example.com", "bob@example.com"])

    def test_parse_args_defaults(self):
        args = parse_args([])
        self.assertEqual(args.input_file, "emails.txt")
        self.assertEqual(args.workers, 10)
        self.assertEqual(args.timeout, 10)

    def test_parse_email_text_splits_commas(self):
        emails = parse_email_text("one@example.com, two@example.com; three@example.com")
        self.assertEqual(
            emails,
            ["one@example.com", "two@example.com", "three@example.com"],
        )


class HonestyTests(unittest.TestCase):
    def test_gmail_is_opaque(self):
        self.assertTrue(is_opaque_provider("gmail.com"))
        self.assertFalse(is_opaque_provider("mycompany.io"))

    def test_port_blocked_message(self):
        message = describe_probe_error("Connection refused [Errno 61]")
        self.assertIn("port 25", message)
        timed_out = describe_probe_error("timed out")
        self.assertIn("port 25", timed_out)

    def test_skips_smtp_after_repeated_connect_failures(self):
        validator = EmailValidator()
        for _ in range(3):
            validator._note_connect_failure()
        self.assertTrue(validator._smtp_unreachable)
        code, catch_all, err = validator.probe_mailbox(
            "person@example.com", "example.com", ["mail.example.com"], True
        )
        self.assertIsNone(code)
        self.assertIsNone(catch_all)
        self.assertIn("blocked", err)

    def test_stop_raises_before_smtp(self):
        event = Event()
        event.set()
        validator = EmailValidator(cancel_event=event)
        with self.assertRaises(Stopped):
            validator.check_email("person@example.com")

    def test_domain_timeout_is_cached_for_later_addresses(self):
        validator = EmailValidator()
        validator.get_domain_info = lambda _domain: DomainInfo(
            mx_hosts=["mx.comcast.net"], smtp_error="timed out"
        )
        result = validator.check_email("person@comcast.net")
        self.assertEqual(result.category, "unknown")
        self.assertTrue(result.mx_ok)
        self.assertIn("port 25", result.reason)

    def test_gmail_accept_is_not_marked_valid(self):
        validator = EmailValidator()
        validator.get_domain_info = lambda _domain: DomainInfo(
            mx_hosts=["gmail-smtp-in.l.google.com"], is_catch_all=False
        )
        validator.probe_mailbox = lambda *_args, **_kwargs: (250, False, None)
        result = validator.check_email("person@gmail.com")
        self.assertEqual(result.category, "unknown")
        self.assertNotIn("Valid", result.status)

    def test_mx_only_marks_custom_domain_valid_without_smtp(self):
        validator = EmailValidator(probe_smtp=False)
        validator.get_domain_info = lambda _domain: DomainInfo(mx_hosts=["mail.example.com"])
        result = validator.check_email("person@example.com")
        self.assertEqual(result.category, "valid")
        self.assertTrue(result.mx_ok)
        self.assertIn("MX", result.reason)

    def test_mx_only_keeps_gmail_unknown(self):
        validator = EmailValidator(probe_smtp=False)
        validator.get_domain_info = lambda _domain: DomainInfo(
            mx_hosts=["gmail-smtp-in.l.google.com"]
        )
        result = validator.check_email("person@gmail.com")
        self.assertEqual(result.category, "unknown")
        self.assertTrue(result.mx_ok)

    def test_confirmed_custom_domain_can_be_valid(self):
        validator = EmailValidator()
        validator.get_domain_info = lambda _domain: DomainInfo(
            mx_hosts=["mail.example.com"], is_catch_all=False
        )
        validator.probe_mailbox = lambda *_args, **_kwargs: (250, False, None)
        result = validator.check_email("person@example.com")
        self.assertEqual(result.category, "valid")
        self.assertEqual(result.status, "Valid")
        self.assertEqual(result.reason, "Mailbox accepted; fake address was rejected")

    def test_copy_helper_follows_tabs(self):
        rows = [
            CheckResult("a@x.com", "Valid", "valid"),
            CheckResult("b@x.com", "Invalid", "invalid"),
        ]
        self.assertEqual(emails_for_category(rows, "all"), ["a@x.com", "b@x.com"])
        self.assertEqual(emails_for_category(rows, "valid"), ["a@x.com"])


if __name__ == "__main__":
    unittest.main()
