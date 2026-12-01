"""Test the desktop bridge with an isolated clipboard, never the user's clipboard."""
import sys
import types
import unittest
from unittest.mock import patch

from desktop.app import PageApi


class ClipboardBridgeTests(unittest.TestCase):
    def setUp(self):
        self.active_ui = False
        self.invocations = 0
        self.calls = []
        self.text = "测试剪贴板\r\nUnicode ✔"
        self.failure = False
        test = self

        class Clipboard:
            @staticmethod
            def GetText(format):
                test.assertTrue(test.active_ui)
                test.calls.append(("read", format))
                if test.failure:
                    raise RuntimeError("busy")
                return test.text

            @staticmethod
            def SetText(text, format):
                test.assertTrue(test.active_ui)
                test.calls.append(("write", format))
                if test.failure:
                    raise RuntimeError("busy")
                test.text = text

        def invoke(callback):
            self.invocations += 1
            self.active_ui = True
            try:
                callback()
            finally:
                self.active_ui = False

        self.url = "http://127.0.0.1:8765/serial-monitor"
        self.window = types.SimpleNamespace(get_current_url=lambda: self.url,
                                            native=types.SimpleNamespace(Invoke=invoke))
        modules = {"webview": types.SimpleNamespace(windows=[self.window]),
                   "System": types.SimpleNamespace(Action=lambda callback: callback),
                   "System.Windows.Forms": types.SimpleNamespace(Clipboard=Clipboard,
                       TextDataFormat=types.SimpleNamespace(UnicodeText="unicode"))}
        self.module_patch = patch.dict(sys.modules, modules)
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        self.platform_patch = patch("desktop.app.sys.platform", "win32")
        self.platform_patch.start()
        self.addCleanup(self.platform_patch.stop)
        self.api = PageApi("http://127.0.0.1:8765/")

    def test_read_and_write_unicode_on_the_ui_thread(self):
        self.assertEqual(self.api.read_clipboard(), {"ok": True, "text": self.text})
        self.assertEqual(self.api.write_clipboard("选中内容\r\n第二行"), {"ok": True})
        self.assertEqual(self.text, "选中内容\r\n第二行")
        self.assertEqual(self.invocations, 2)
        self.assertEqual(self.calls, [("read", "unicode"), ("write", "unicode")])

    def test_other_origins_and_pages_cannot_access_the_clipboard(self):
        for url in ("http://evil.example/serial-monitor", "http://127.0.0.1:9999/serial-monitor",
                    "http://127.0.0.1:8765/help", "file:///serial-monitor", "about:blank"):
            self.url = url
            self.assertFalse(self.api.read_clipboard()["ok"])
            self.assertFalse(self.api.write_clipboard("blocked")["ok"])
        self.assertFalse(self.calls)

    def test_empty_or_invalid_copy_does_not_clear_the_clipboard(self):
        original = self.text
        for value in ("", None, 42, "x" * 1000001):
            self.assertFalse(self.api.write_clipboard(value)["ok"])
        self.assertEqual(self.text, original)
        self.assertFalse(self.calls)

    def test_busy_clipboard_has_an_error_without_text_or_exception_details(self):
        self.failure = True
        reply = self.api.read_clipboard()
        self.assertFalse(reply["ok"])
        self.assertNotIn("text", reply)
        self.assertNotIn(self.text, repr(reply))
        self.assertNotIn("busy", repr(reply))

    def test_no_origin_is_not_a_clipboard_permission(self):
        self.assertFalse(PageApi().read_clipboard()["ok"])
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
