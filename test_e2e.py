#!/usr/bin/env python3
"""API path tests and browser e2e for buttons, tabs, copy, and export paths."""

from __future__ import annotations

import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import Api, default_output_dir
from validator import EXPORT_FILENAMES, CheckResult

ROOT = Path(__file__).resolve().parent


class ApiPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = Api()

    def test_default_output_dir(self) -> None:
        path = default_output_dir()
        self.assertEqual(path.name, "EmailValidator")
        self.assertTrue(path.exists())

    def test_load_text_and_start_guard(self) -> None:
        empty = self.api.load_text("not emails")
        self.assertFalse(empty["ok"])
        blocked = self.api.start({"workers": 1})
        self.assertFalse(blocked["ok"])
        loaded = self.api.load_text("ok@example.com\nbad@example.com")
        self.assertTrue(loaded["ok"])
        self.assertEqual(loaded["count"], 2)

    def test_get_progress_starts_empty(self) -> None:
        snap = self.api.get_progress(0)
        self.assertFalse(snap["running"])
        self.assertEqual(snap["done"], 0)
        self.assertEqual(snap["results"], [])
        self.assertIsNone(snap["finished"])

    def test_export_all_writes_expected_files(self) -> None:
        self.api.results = [
            CheckResult("ok@example.com", "Valid - username likely exists", "valid"),
            CheckResult("no@gmail.com", "Unknown - provider does not confirm", "unknown"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            result = self.api.export_all(tmp)
            self.assertTrue(result["ok"])
            self.assertEqual(result["path"], tmp)
            for name in EXPORT_FILENAMES.values():
                self.assertTrue((Path(tmp) / name).exists(), name)
            all_text = (Path(tmp) / EXPORT_FILENAMES["all"]).read_text(encoding="utf-8")
            self.assertIn("Email,Domain,Status,Reason,Format,MX", all_text)
            self.assertIn("ok@example.com", all_text)
            valid_text = (Path(tmp) / EXPORT_FILENAMES["valid"]).read_text(encoding="utf-8")
            self.assertIn("ok@example.com", valid_text)
            self.assertNotIn("no@gmail.com", valid_text)

    def test_copy_category_for_each_tab(self) -> None:
        self.api.results = [
            CheckResult("ok@example.com", "Valid", "valid"),
            CheckResult("x@catch.com", "Catch-all", "catch_all"),
            CheckResult("bad@x.com", "Invalid", "invalid"),
            CheckResult("hid@gmail.com", "Unknown", "unknown"),
        ]
        all_copy = self.api.copy_category("all")
        self.assertEqual(all_copy["count"], 4)
        self.assertIn("ok@example.com", all_copy["text"])
        valid_copy = self.api.copy_category("valid")
        self.assertEqual(valid_copy["text"], "ok@example.com")
        empty = self.api.copy_category("missing")
        self.assertFalse(empty["ok"])


class UiContractTests(unittest.TestCase):
    def test_required_buttons_and_paths_exist(self) -> None:
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for control_id in (
            "tabFile",
            "tabPaste",
            "chooseFile",
            "usePaste",
            "chooseFolder",
            "outputDir",
            "startBtn",
            "stopBtn",
            "copyTabBtn",
            "copyHeaderBtn",
            "exportView",
            "exportAll",
            "filters",
            "rows",
        ):
            self.assertIn(f'id="{control_id}"', html, control_id)
        self.assertIn("Copy all", html)
        self.assertIn("Copy valid", html)
        self.assertIn(">Reason<", html)
        self.assertIn(">Status<", html)
        self.assertIn(">Format<", html)
        self.assertIn(">MX<", html)
        self.assertIn('id="toast"', html)
        self.assertIn('id="method"', html)
        self.assertIn('id="boot"', html)
        self.assertIn("Documents", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))
        self.assertIn("EmailValidator", Path(__file__).with_name("app.py").read_text(encoding="utf-8"))


class BrowserE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/web/index.html"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_buttons_tabs_copy_and_paths(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright is not installed")
        try:
            playwright_cm = sync_playwright().start()
            playwright_cm.chromium.launch().close()
            playwright_cm.stop()
        except Exception as exc:
            self.skipTest(f"Playwright browser is unavailable: {exc}")

        mock = """
        window.__copied = [];
        window.__exported = null;
        window.pywebview = {
          api: {
            ready: async () => ({ outputDir: "/tmp/EmailValidator" }),
            load_text: async (text) => {
              const emails = text.split(/\\s+/).filter((item) => item.includes("@"));
              return { ok: emails.length > 0, count: emails.length, preview: emails };
            },
            choose_folder: async () => ({ ok: true, path: "/tmp/EmailValidator-out" }),
            start: async (settings) => {
              window.__settings = settings;
              const rows = [
                { email: "ok@company.com", status: "Valid - username likely exists", category: "valid" },
                { email: "a@gmail.com", status: "Unknown - provider hides mailbox", category: "unknown" },
                { email: "bad@nope.test", status: "Invalid - domain not found", category: "invalid" },
                { email: "all@catch.com", status: "Uncertain - domain is catch-all", category: "catch_all" }
              ];
              rows.forEach((row, index) => window.app.onResult({ ...row, done: index + 1, total: rows.length }));
              window.app.onDone({ cancelled: false, count: 4, autosave: true, outputDir: settings.outputDir });
              return { ok: true, count: 4 };
            },
            get_progress: async () => ({ running: false, done: 4, total: 4, results: [], finished: null }),
            stop: async () => ({ ok: true }),
            copy_text: async (text) => {
              window.__copied.push(text);
              return { ok: true, text, count: String(text).split("\\n").length };
            },
            export_rows: async (rows) => ({ ok: true, path: "/tmp/view.csv", count: rows.length }),
            export_all: async (dir) => {
              window.__exported = dir;
              return { ok: true, path: dir, count: 4, files: [dir + "/all_results.csv"] };
            }
          }
        };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.add_init_script(mock)
            page.goto(self.base)
            page.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
            page.wait_for_function("() => document.getElementById('outputDir').value.length > 0")

            self.assertEqual(page.locator("#outputDir").input_value(), "/tmp/EmailValidator")

            page.click("#tabPaste")
            self.assertTrue(page.locator("#pastePanel").is_visible())
            page.fill("#pasteBox", "ok@company.com\na@gmail.com")
            page.click("#usePaste")
            page.wait_for_function("() => document.getElementById('loadedLabel').innerText.includes('2 unique')")

            page.click("#startBtn")
            page.wait_for_function("() => document.getElementById('countValid').innerText === '1'")
            self.assertEqual(page.locator("#countUnknown").inner_text(), "1")
            self.assertEqual(page.locator("#countInvalid").inner_text(), "1")
            self.assertEqual(page.locator("#countCatch").inner_text(), "1")

            page.click("[data-filter='valid']")
            page.wait_for_function("() => document.getElementById('copyHeaderBtn').innerText === 'Copy valid'")
            page.click("#copyHeaderBtn")
            copied_valid = page.evaluate("window.__copied.at(-1)")
            self.assertEqual(copied_valid, "ok@company.com")

            page.click("[data-filter='all']")
            page.click("#copyTabBtn")
            copied_all = page.evaluate("window.__copied.at(-1)")
            self.assertIn("ok@company.com", copied_all)
            self.assertIn("a@gmail.com", copied_all)

            page.click(".row-copy")
            self.assertTrue(page.evaluate("window.__copied.at(-1).includes('@')"))

            page.click("#chooseFolder")
            page.wait_for_function("() => document.getElementById('outputDir').value.includes('EmailValidator-out')")
            page.click("#exportAll")
            exported = page.evaluate("window.__exported")
            self.assertEqual(exported, "/tmp/EmailValidator-out")

            settings = page.evaluate("window.__settings")
            self.assertEqual(settings["outputDir"], "/tmp/EmailValidator-out")
            browser.close()


if __name__ == "__main__":
    unittest.main()
