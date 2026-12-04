"""The serial script runner is retired; old stored files remain migratable."""
import tempfile
import unittest
from pathlib import Path
from tests.fake_serial import FakeFactory, fake_ports
from tools.serial_monitor import SerialMonitorTool
from tools.serial_scripts import ScriptLibrary

class RetiredSerialScriptTests(unittest.TestCase):
    def test_retired_api_preserves_old_library_and_sends_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            library = ScriptLibrary(directory)
            saved = library.save("", "old.sh", "echo legacy\n")
            factory = FakeFactory()
            tool = SerialMonitorTool(directory, factory, fake_ports, str(Path(directory) / "logs"))
            self.addCleanup(tool.cleanup)
            joined, _ = tool.api("clients/join", b"", {"name": "observer"}, {})
            for action in ("scripts/list", "scripts/run", "scripts/save", "scripts/cancel"):
                reply, status = tool.api(action, b"", {"clientId": joined["clientId"], "token": joined["token"]}, {})
                self.assertEqual(status, 410)
                self.assertFalse(reply["ok"])
            self.assertEqual(ScriptLibrary(directory).get(saved["id"])["content"], "echo legacy\n")
            self.assertEqual(factory.calls, [])
