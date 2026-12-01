"""Shared UART compatibility with the global transport and data directory settings."""
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import connection
import datadir
import server
from tests import test_serial_http as http_cases
from tools.serial_macros import SerialMacros
from tools.serial_monitor import MAX_INPUT
from tools.serial_scripts import ScriptLibrary


class SerialDataMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source"
        self.target = Path(self.temp.name) / "target"
        self.source.mkdir()
        self.script = ScriptLibrary(str(self.source)).save("", "check.sh", "printf 'ready\\n'\n")
        self.macro = SerialMacros(str(self.source), MAX_INPUT).api(
            "macros/save", {"content": "root", "ending": "none"})[0]["macro"]
        settings = patch.multiple(datadir.apppaths,
                                  data_dir=lambda: str(self.source),
                                  default_data_dir=lambda: str(self.source),
                                  logs_dir=lambda: str(self.target / "logs"),
                                  data_dir_pointer_path=lambda: str(Path(self.temp.name) / "pointer.json"))
        settings.start()
        self.addCleanup(settings.stop)
        pointer_patch = patch.object(datadir.apppaths, "write_data_dir_pointer")
        self.pointer = pointer_patch.start()
        self.addCleanup(pointer_patch.stop)
        apply_patch = patch.object(datadir.apppaths, "apply_data_dir")
        apply_patch.start()
        self.addCleanup(apply_patch.stop)

    def test_move_data_directory_keeps_macro_and_script_contents(self):
        result = datadir.migrate(str(self.target))
        restored = ScriptLibrary(str(self.target)).get(self.script["id"])
        self.assertEqual(restored, self.script)
        self.assertEqual(SerialMacros(str(self.target), MAX_INPUT).listing()["macros"], [self.macro])
        self.assertEqual(result["dirs"]["serial_scripts"]["files"], 1)
        self.assertEqual(ScriptLibrary(str(self.source)).get(self.script["id"]), self.script)
        self.pointer.assert_called_once_with(str(self.target))

    def test_existing_serial_script_blocks_migration_without_overwrite(self):
        path = self.target / "serial_scripts" / (self.script["id"] + ".sh")
        path.parent.mkdir(parents=True)
        path.write_text("existing script\n", encoding="utf-8")
        with self.assertRaises(datadir.MigrateError) as caught:
            datadir.migrate(str(self.target))
        self.assertIn("serial_scripts", caught.exception.conflicts[0])
        self.assertEqual(path.read_text(encoding="utf-8"), "existing script\n")
        self.assertFalse((self.target / "config").exists())
        self.pointer.assert_not_called()


class SerialTransportIntegrationTests(unittest.TestCase):
    def test_global_ssh_mode_does_not_route_uart_input_through_ssh(self):
        case = http_cases.SerialHttpTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        selected = connection.Connection(case.temp.name)
        selected.save({"mode": "ssh", "ssh": {"host": "board.example.invalid", "user": "root"}})
        with patch.object(connection, "_connection", selected), \
             patch.object(server.sshkit, "probe", side_effect=AssertionError("UART must not probe SSH")):
            case.connect()
            _, summary = case.request("state", method="GET")
            self.assertEqual(summary["connection"]["mode"], "ssh")
            status, reply = case.request("input", case.auth(
                data=base64.b64encode(b"root").decode(), writeId="ssh-mode-uart"))
            self.assertEqual(status, 200)
            self.assertEqual(reply["bytesSent"], 4)
            self.assertEqual(case.factory.devices[-1].writes, [b"root"])
            self.assertEqual(len(case.factory.calls), 1)


if __name__ == "__main__":
    unittest.main()
