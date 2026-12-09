#!/usr/bin/env python3
"""Desktop app for bulk email validation."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import webview

from validator import (
    EXPORT_FILENAMES,
    CheckResult,
    emails_for_category,
    parse_email_text,
    save_to_csv,
    validate_email_list,
)

CATEGORIES = ("valid", "catch_all", "invalid", "unknown")


def resource_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base.joinpath(*parts)


def default_output_dir() -> Path:
    path = Path.home() / "Documents" / "EmailValidator"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _copy_windows(text: str) -> None:
    import ctypes

    payload = text.encode("utf-16-le") + b"\x00\x00"
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(None):
        raise RuntimeError("Could not open the clipboard")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(0x0002, len(payload))
        if not handle:
            raise RuntimeError("Could not allocate clipboard memory")
        locked = kernel32.GlobalLock(handle)
        ctypes.memmove(locked, payload, len(payload))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(13, handle):
            kernel32.GlobalFree(handle)
            raise RuntimeError("Could not set clipboard data")
    finally:
        user32.CloseClipboard()


def copy_to_clipboard(text: str) -> None:
    encoded = text.encode("utf-8")
    if sys.platform == "darwin":
        subprocess.run(["pbcopy"], input=encoded, check=True)
        return
    if sys.platform == "win32":
        try:
            _copy_windows(text)
            return
        except Exception:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", "$input | Set-Clipboard"],
                input=text,
                text=True,
                encoding="utf-8",
                check=True,
                timeout=15,
                creationflags=flags,
            )
            return
    for command in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        try:
            subprocess.run(command, input=encoded, check=True)
            return
        except (FileNotFoundError, subprocess.CalledProcessError):
            continue
    raise RuntimeError("No clipboard tool is available")


def result_payload(result: CheckResult, done: int, total: int) -> Dict[str, Any]:
    return {
        "email": result.email,
        "status": result.status,
        "category": result.category,
        "reason": result.reason,
        "domain": result.domain,
        "formatOk": result.format_ok,
        "mxOk": result.mx_ok,
        "done": done,
        "total": total,
    }


class Api:
    def __init__(self) -> None:
        self.window: Optional[webview.Window] = None
        self.emails: List[str] = []
        self.results: List[CheckResult] = []
        self.cancel_event: Optional[threading.Event] = None
        self.running = False
        self._lock = threading.Lock()
        self._total = 0
        self._finished: Optional[Dict[str, Any]] = None

    def _js(self, function: str, payload: Any) -> None:
        if self.window is None:
            return
        body = json.dumps(payload)
        self.window.evaluate_js(f"window.app.{function}({body})")

    def ready(self) -> Dict[str, str]:
        return {"outputDir": str(default_output_dir())}

    def load_text(self, text: str) -> Dict[str, Any]:
        emails = parse_email_text(text or "")
        self.emails = emails
        return {
            "ok": bool(emails),
            "count": len(emails),
            "preview": emails[:8],
            "message": None if emails else "I could not find any email addresses in that list.",
        }

    def choose_file(self) -> Dict[str, Any]:
        if self.window is None:
            return {"ok": False, "message": "Window is not ready yet."}
        selected = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=("Email lists (*.txt;*.csv;*.tsv)", "All files (*.*)"),
        )
        if not selected:
            return {"ok": False, "cancelled": True}
        path = Path(selected[0])
        try:
            payload = self.load_text(path.read_text(encoding="utf-8"))
        except OSError as exc:
            return {"ok": False, "message": f"Could not read file: {exc}"}
        payload["path"] = str(path)
        payload["source"] = path.name
        return payload

    def choose_folder(self) -> Dict[str, Any]:
        if self.window is None:
            return {"ok": False}
        selected = self.window.create_file_dialog(webview.FOLDER_DIALOG)
        if not selected:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": selected[0]}

    def get_progress(self, since: int = 0) -> Dict[str, Any]:
        start = max(0, int(since or 0))
        with self._lock:
            batch = self.results[start:]
            done = len(self.results)
            total = self._total
            running = self.running
            finished = self._finished
        return {
            "running": running,
            "done": done,
            "total": total,
            "results": [result_payload(row, start + index + 1, total) for index, row in enumerate(batch)],
            "finished": finished,
        }

    def start(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self.running:
                return {"ok": False, "message": "A check is already running."}
            if not self.emails:
                return {"ok": False, "message": "Load a list of emails first."}
            self.running = True
            self.results = []
            self._finished = None
            self._total = len(self.emails)
            self.cancel_event = threading.Event()

        thread = threading.Thread(target=self._run, args=(dict(settings), list(self.emails)), daemon=True)
        thread.start()
        return {"ok": True, "count": len(self.emails)}

    def stop(self) -> Dict[str, str]:
        if self.cancel_event is not None:
            self.cancel_event.set()
        return {"ok": True}

    def export_rows(self, rows: List[Dict[str, str]]) -> Dict[str, Any]:
        if self.window is None:
            return {"ok": False}
        selected = self.window.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename="email_results.csv",
            file_types=("CSV (*.csv)",),
        )
        if not selected:
            return {"ok": False, "cancelled": True}
        path = Path(selected if isinstance(selected, str) else selected[0])
        results = [
            CheckResult(
                email=row["email"],
                status=row.get("status", ""),
                category=row.get("category", "unknown"),
                reason=row.get("reason", ""),
                domain=row.get("domain", ""),
                format_ok=row.get("formatOk"),
                mx_ok=row.get("mxOk"),
            )
            for row in rows
        ]
        save_to_csv(results, path, quiet=True)
        return {"ok": True, "path": str(path), "count": len(results)}

    def copy_text(self, text: str) -> Dict[str, Any]:
        if not text:
            return {"ok": False, "message": "Nothing to copy"}
        try:
            copy_to_clipboard(text)
        except Exception as exc:
            return {"ok": False, "count": text.count("\n") + 1, "text": text, "clipboard": False, "message": str(exc)}
        return {"ok": True, "count": text.count("\n") + 1, "text": text, "clipboard": True}

    def copy_category(self, category: str) -> Dict[str, Any]:
        emails = emails_for_category(self.results, category or "all")
        if not emails:
            return {"ok": False, "message": "Nothing to copy in this tab."}
        return self.copy_text("\n".join(emails))

    def export_all(self, output_dir: str) -> Dict[str, Any]:
        if not self.results:
            return {"ok": False, "message": "Run a check first, then export."}
        folder = Path(output_dir.strip() or default_output_dir())
        grouped = {key: [row for row in self.results if row.category == key] for key in CATEGORIES}
        save_to_csv(self.results, folder / EXPORT_FILENAMES["all"], quiet=True)
        save_to_csv(grouped["valid"], folder / EXPORT_FILENAMES["valid"], quiet=True)
        save_to_csv(grouped["catch_all"], folder / EXPORT_FILENAMES["catch_all"], quiet=True)
        save_to_csv(grouped["invalid"], folder / EXPORT_FILENAMES["invalid"], quiet=True)
        save_to_csv(grouped["unknown"], folder / EXPORT_FILENAMES["unknown"], quiet=True)
        return {
            "ok": True,
            "path": str(folder),
            "count": len(self.results),
            "files": [str(folder / name) for name in EXPORT_FILENAMES.values()],
        }

    def _run(self, settings: Dict[str, Any], emails: List[str]) -> None:
        output_dir = str(settings.get("outputDir") or default_output_dir())
        autosave = bool(settings.get("autosave", True))
        try:
            validate_email_list(
                emails,
                max_workers=max(1, int(settings.get("workers", 10))),
                timeout=max(1, int(settings.get("timeout", 10))),
                delay=max(0.0, float(settings.get("delay", 0.4))),
                output_dir=output_dir,
                write_csv=autosave,
                on_result=self._on_result,
                cancel_event=self.cancel_event,
                probe_smtp=str(settings.get("method", "smtp")).lower() != "mx",
            )
            cancelled = self.cancel_event is not None and self.cancel_event.is_set()
            done_payload = {
                "cancelled": cancelled,
                "count": len(self.results),
                "autosave": autosave,
                "outputDir": output_dir,
            }
            with self._lock:
                self._finished = done_payload
            self._js("onDone", done_payload)
        except Exception as exc:
            fail = {
                "cancelled": True,
                "count": len(self.results),
                "autosave": autosave,
                "outputDir": output_dir,
            }
            with self._lock:
                self._finished = fail
            self._js("onError", {"message": str(exc)})
        finally:
            with self._lock:
                self.running = False

    def _on_result(self, result: CheckResult, done: int, total: int) -> None:
        with self._lock:
            self.results.append(result)
        self._js("onResult", result_payload(result, done, total))


def close_splash() -> None:
    if not getattr(sys, "frozen", False):
        return
    try:
        import pyi_splash

        pyi_splash.update_text("Starting Email Validator…")
        pyi_splash.close()
    except Exception:
        return


def main() -> int:
    api = Api()
    window = webview.create_window(
        "Email Validator",
        url=resource_path("web", "index.html").as_uri(),
        js_api=api,
        width=1180,
        height=760,
        min_size=(960, 640),
        background_color="#0b1220",
        text_select=True,
    )
    api.window = window
    try:
        window.events.loaded += close_splash
    except Exception:
        pass
    webview.start()
    close_splash()
    return 0


if __name__ == "__main__":
    sys.exit(main())
