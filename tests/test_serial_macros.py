import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tools.serial_macros import SerialMacros
from tools.serial_monitor import MAX_INPUT, SerialMonitorTool


class SerialMacroTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        self.addCleanup(self.tool.cleanup)
        joined, _ = self.tool.api("clients/join", b"", {"name": "operator"}, {})
        self.actor = {"clientId": joined["clientId"], "token": joined["token"]}

    def call(self, action, **body):
        return self.tool.api(action, b"", {**self.actor, **body}, {})

    def test_root_is_saved_as_literal_text_with_no_automatic_enter(self):
        reply, status = self.call("macros/save", content="root")
        self.assertEqual(status, 200)
        item = reply["macro"]
        self.assertEqual(item["name"], "root")
        self.assertEqual(item["content"], "root")
        self.assertEqual(item["ending"], "none")
        restored = SerialMacros(self.temp.name, MAX_INPUT)
        self.assertEqual(restored.listing()["macros"], [item])
        self.assertEqual(self.tool.extra()["macroRevision"], 1)
        self.assertFalse(self.factory.calls)

    def test_edit_delete_and_crlf_setting_persist_without_serial_writes(self):
        self.assertTrue(self.tool.start({**self.actor, "config": {"port": "SIMULATED_PORT"}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        item = self.call("macros/save", content="root")[0]["macro"]
        reply, status = self.call("macros/save", id=item["id"], name="查看状态", content="  help\\r\n", ending="crlf")
        self.assertEqual(status, 200)
        self.assertEqual(reply["macro"]["content"], "  help\\r\n")
        self.assertEqual(reply["macro"]["ending"], "crlf")
        self.assertEqual(self.tool.extra()["macroRevision"], 2)
        self.assertEqual(self.call("macros/delete", id=item["id"])[1], 200)
        self.assertEqual(SerialMacros(self.temp.name, MAX_INPUT).listing()["macros"], [])
        self.assertFalse(self.factory.devices[-1].writes)

    def test_failed_save_preserves_the_existing_file_and_memory(self):
        item = self.call("macros/save", content="root")[0]["macro"]
        original = Path(self.tool.macros.path).read_bytes()
        with patch("tools.serial_macros.os.replace", side_effect=OSError("read only")):
            self.assertEqual(self.call("macros/save", id=item["id"], content="different")[1], 500)
        self.assertEqual(Path(self.tool.macros.path).read_bytes(), original)
        self.assertEqual(self.call("macros/list")[0]["macros"], [item])
        self.assertEqual(self.tool.extra()["macroRevision"], 1)

    def test_invalid_data_is_not_truncated_or_saved(self):
        self.call("macros/save", content="root")
        original = Path(self.tool.macros.path).read_bytes()
        for body in ({"content": ""}, {"content": 42}, {"content": "x" * MAX_INPUT, "ending": "cr"},
                     {"content": "中" * MAX_INPUT}, {"content": "x", "ending": "invalid"},
                     {"content": "x", "name": "bad\nname"}, {"content": "x", "id": "../file"}):
            self.assertEqual(self.call("macros/save", **body)[1], 400)
        self.assertEqual(Path(self.tool.macros.path).read_bytes(), original)

    def test_bad_config_is_preserved_and_does_not_break_other_serial_features(self):
        path = Path(self.temp.name) / "config/serial_monitor.macros.json"
        path.parent.mkdir()
        path.write_bytes(b"not json")
        store = SerialMacros(self.temp.name, MAX_INPUT)
        self.assertEqual(store.api("macros/list", {})[1], 500)
        self.assertEqual(store.api("macros/save", {"content": "root"})[1], 500)
        self.assertEqual(path.read_bytes(), b"not json")
        self.assertEqual(self.tool.api("ports", b"", {}, {})[1], 200)

    def test_state_and_events_only_publish_revision_not_macro_content_or_tokens(self):
        queue = self.tool.subscribe()
        self.call("macros/save", name="测试", content="saved-private-macro-text")
        state = self.tool.snapshot(True)
        self.assertNotIn("saved-private-macro-text", json.dumps(state))
        self.assertNotIn(self.actor["token"], json.dumps(state))
        event = queue.get_nowait()
        self.assertEqual(event["type"], "state")
        self.assertEqual(event["data"]["extra"]["macroRevision"], 1)
        saved = Path(self.tool.macros.path).read_text(encoding="utf-8")
        self.assertNotIn(self.actor["token"], saved)
        self.assertEqual(self.tool.api("macros/save", b"", {"content": "no identity"}, {})[1], 401)


if __name__ == "__main__":
    unittest.main()
