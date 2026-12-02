import tempfile
import unittest
from pathlib import Path

from tests.fake_serial import FakeFactory, fake_ports
from tools.serial_monitor import SerialMonitorTool


class SerialPresetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        self.addCleanup(self.tool.cleanup)
        reply, _ = self.tool.api("clients/join", b"", {"name": "operator"}, {})
        self.actor = {"clientId": reply["clientId"], "token": reply["token"]}

    def call(self, action, **body):
        return self.tool.api(action, b"", {**self.actor, **body}, {})

    def save(self, **overrides):
        body = {"name": "RK3576 调试口", "port": "/dev/ttyUSB0", "baudrate": 115200,
                "bytesize": 8, "parity": "N", "stopbits": 1, "flow": "none",
                "saveLog": True}
        body.update(overrides)
        return self.call("presets/save", **body)

    def test_save_list_delete_roundtrip(self):
        reply, status = self.save()
        self.assertEqual(status, 200)
        self.assertTrue(reply["ok"])
        preset = reply["preset"]
        self.assertEqual(preset["name"], "RK3576 调试口")
        self.assertEqual(preset["port"], "/dev/ttyUSB0")
        self.assertEqual(preset["baudrate"], 115200)
        self.assertTrue(preset["saveLog"])

        listing, status = self.call("presets/list")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in listing["presets"]], [preset["id"]])

        _, status = self.call("presets/delete", id=preset["id"])
        self.assertEqual(status, 200)
        listing, _ = self.call("presets/list")
        self.assertEqual(listing["presets"], [])

    def test_update_keeps_one_entry(self):
        first, _ = self.save()
        preset_id = first["preset"]["id"]
        second, status = self.save(id=preset_id, name="改过的名字", baudrate=921600)
        self.assertEqual(status, 200)
        self.assertEqual(second["preset"]["id"], preset_id)
        self.assertEqual(second["preset"]["baudrate"], 921600)
        self.assertEqual(len(second["presets"]), 1)

    def test_name_defaults_from_port(self):
        reply, _ = self.save(name="")
        self.assertIn("/dev/ttyUSB0", reply["preset"]["name"])

    def test_invalid_values_rejected(self):
        cases = (
            {"port": ""},
            {"baudrate": 0},
            {"baudrate": 4000001},
            {"bytesize": 9},
            {"parity": "X"},
            {"stopbits": 3},
            {"flow": "bad"},
        )
        for overrides in cases:
            reply, status = self.call("presets/save", **{
                "port": "/dev/ttyUSB0", "baudrate": 115200, "bytesize": 8,
                "parity": "N", "stopbits": 1, "flow": "none", **overrides})
            self.assertEqual(status, 400, overrides)
            self.assertFalse(reply["ok"], overrides)
        listing, _ = self.call("presets/list")
        self.assertEqual(listing["presets"], [])

    def test_persisted_across_instances(self):
        reply, _ = self.save()
        preset_id = reply["preset"]["id"]
        other = SerialMonitorTool(self.temp.name, FakeFactory(), fake_ports,
                                  str(Path(self.temp.name) / "logs"))
        self.addCleanup(other.cleanup)
        joined, _ = other.api("clients/join", b"", {"name": "second"}, {})
        data, _ = other.api("presets/list", b"", {
            "clientId": joined["clientId"], "token": joined["token"]}, {})
        self.assertEqual([item["id"] for item in data["presets"]], [preset_id])
