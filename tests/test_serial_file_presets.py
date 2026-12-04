import base64
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import datadir
from tests import test_serial_channels as channel_cases
from tests import test_serial_integration as migration_cases
from tests.fake_serial import wait_for
from tests.shell_serial import ShellSerial
from tools.serial_file_presets import SerialFilePresets

SHELL = os.environ.get("SERIAL_TEST_SHELL")


def board_path(path):
    value = Path(path).as_posix()
    return "/" + value[0].lower() + value[2:] if os.name == "nt" else value


class FilePresetStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SerialFilePresets(self.temp.name)

    def save(self, **fields):
        data = {"name": "诊断", "source": "board", "path": "/root/check.sh", "overwrite": True, **fields}
        reply, code = self.store.api("file-presets/save", data)
        self.assertEqual(code, 200, reply)
        return reply["presets"][-1]

    def test_paths_options_edit_and_restart(self):
        record = self.save(args="'one two'", remoteDir="/tmp/target", interpreter="sh -e", timeout=12)
        self.assertEqual(self.store.execution(record["id"])["path"], "/root/check.sh")
        edited = self.save(**{**record, "name": "新版诊断", "args": "--flag"})
        restored = SerialFilePresets(self.temp.name)
        self.assertEqual(restored.listing()["presets"], [edited])
        self.assertEqual(restored.execution(record["id"])["args"], "--flag")

    def test_import_copy_is_normalized_and_retained_when_editing(self):
        record = self.save(source="upload", originalName="check.sh", data=base64.b64encode(b"\xef\xbb\xbfecho okay\r\n").decode())
        self.assertEqual(record["source"], "stored")
        self.assertNotIn("fileKey", record)
        self.assertNotIn("data", record)
        self.assertEqual(base64.b64decode(self.store.execution(record["id"])["data"]), b"echo okay\n")
        edited = self.save(**{**record, "args": "--latest", "name": "改名"})
        restored = SerialFilePresets(self.temp.name)
        self.assertEqual(restored.listing()["presets"], [edited])
        self.assertEqual(base64.b64decode(restored.execution(record["id"])["data"]), b"echo okay\n")
        self.assertEqual(len(list(Path(self.store.directory).glob("*.sh"))), 1)

    def test_failed_import_edit_keeps_manifest_and_old_copy(self):
        record = self.save(source="upload", originalName="old.sh", data=base64.b64encode(b"echo old\n").decode())
        before = Path(self.store.path).read_bytes()
        with patch("tools.serial_file_presets.os.replace", side_effect=OSError("disk is read only")):
            reply, code = self.store.api("file-presets/save", {**record, "source": "upload", "originalName": "new.sh",
                                                               "data": base64.b64encode(b"echo new\n").decode()})
        self.assertEqual(code, 500)
        self.assertEqual(Path(self.store.path).read_bytes(), before)
        self.assertEqual(self.store.listing()["presets"], [record])
        self.assertEqual(base64.b64decode(self.store.execution(record["id"])["data"]), b"echo old\n")
        self.assertEqual(len(list(Path(self.store.directory).glob("*.sh"))), 1)

    def test_delete_removes_only_owned_import_and_never_windows_source(self):
        original = Path(self.temp.name) / "user-script.sh"
        original.write_bytes(b"echo source\n")
        reference = self.save(source="windows", path=str(original))
        self.assertEqual(self.store.api("file-presets/delete", {"id": reference["id"]})[1], 200)
        self.assertEqual(original.read_bytes(), b"echo source\n")
        imported = self.save(source="upload", originalName="copy.sh", data="ZWNobyBvawo=")
        self.assertEqual(self.store.api("file-presets/delete", {"id": imported["id"]})[1], 200)
        self.assertEqual(self.store.listing()["presets"], [])
        self.assertEqual(list(Path(self.store.directory).glob("*.sh")), [])

    def test_invalid_config_and_records_preserve_data(self):
        invalid = ({"path": "relative"}, {"filename": "../bad.sh"}, {"source": "stored", "fileKey": "../bad"},
                   {"source": "upload", "data": "AA==", "originalName": "binary.sh"}, {"timeout": -1},
                   {"interpreter": "sh\necho bad"}, {"id": "not-an-id"})
        for extra in invalid:
            _, code = self.store.api("file-presets/save", {"source": "board", "path": "/root/test.sh", **extra})
            self.assertEqual(code, 400, extra)
        path = Path(self.store.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"this is not valid JSON")
        restored = SerialFilePresets(self.temp.name)
        self.assertEqual(restored.api("file-presets/save", {"source": "board", "path": "/root/test.sh"})[1], 500)
        self.assertEqual(path.read_bytes(), b"this is not valid JSON")

    def test_data_directory_migration_keeps_imported_preset(self):
        case = migration_cases.SerialDataMigrationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        original = SerialFilePresets(str(case.source))
        reply, code = original.api("file-presets/save", {"source": "upload", "originalName": "saved.sh", "data": "ZWNobyBvawo="})
        self.assertEqual(code, 200)
        datadir.migrate(str(case.target))
        restored = SerialFilePresets(str(case.target))
        self.assertEqual(restored.listing()["presets"], reply["presets"])
        self.assertEqual(base64.b64decode(restored.execution(reply["presets"][0]["id"])["data"]), b"echo ok\n")


class FilePresetHttpTests(unittest.TestCase):
    def setUp(self):
        self.case = channel_cases.SerialChannelTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_large_import_is_shared_between_channels_and_cannot_run_as_observer(self):
        a = self.case.join()
        b = self.case.join(self.case.create())
        payload = b"#" * 1700000 + b"\n"
        status, reply = self.case.request("file-presets/save", {**a, "source": "upload", "name": "shared",
                                                               "originalName": "large.sh", "data": base64.b64encode(payload).decode()})
        self.assertEqual(status, 200, reply)
        record = reply["presets"][0]
        status, reply = self.case.request("file-presets/list", b)
        self.assertEqual(status, 200)
        self.assertEqual(reply["presets"], [record])
        child = self.case.connect(a, "PORT_A")
        reader = self.case.join(a["channelId"])
        status, _ = self.case.request("file-presets/run", {**reader, "id": record["id"], "requestId": "reader"})
        self.assertEqual(status, 409)
        status, _ = self.case.request("file-presets/run", {**a, "sessionId": "stale", "id": record["id"], "requestId": "old"})
        self.assertEqual(status, 409)
        self.assertEqual(self.case.factory.devices[0].writes, [])
        status, _ = self.case.request("file-presets/run", {**a, "channelId": b["channelId"], "id": record["id"], "requestId": "wrong"})
        self.assertEqual(status, 401)
        self.assertFalse(child.transfer.snapshot()["active"])

    @unittest.skipUnless(SHELL, "set SERIAL_TEST_SHELL for a real local shell behind simulated UARTs")
    def test_click_execution_rereads_windows_file_and_uses_selected_channel(self):
        self.case.factory.device_factory = lambda: ShellSerial(SHELL)
        source = Path(self.case.temp.name) / "latest.sh"
        source.write_bytes(b"echo VERSION_ONE\n")
        a, b = self.case.join(), self.case.join(self.case.create())
        first = self.case.connect(a, "PORT_A")
        second = self.case.connect(b, "PORT_B")
        status, reply = self.case.request("file-presets/save", {**a, "source": "windows", "path": str(source),
                                                               "name": "运行脚本", "remoteDir": board_path(Path(self.case.temp.name) / "target"),
                                                               "overwrite": True})
        self.assertEqual(status, 200)
        preset_id = reply["presets"][0]["id"]
        for actor, child, version in ((a, first, b"VERSION_ONE"), (b, second, b"VERSION_TWO")):
            source.write_bytes(b"echo " + version + b"\n")
            before = len(self.case.factory.devices[0 if actor is b else 1].writes)
            status, result = self.case.request("file-presets/run", {**actor, "id": preset_id, "requestId": secrets.token_hex(8)})
            self.assertEqual(status, 200, result)
            wait_for(lambda: not child.transfer.snapshot()["active"], timeout=12)
            self.assertEqual(child.transfer.snapshot()["phase"], "completed", child.transfer.snapshot())
            self.assertEqual(child.transfer.snapshot()["filePresetId"], preset_id)
            self.assertEqual(len(self.case.factory.devices[0 if actor is b else 1].writes), before)
            self.assertEqual((Path(self.case.temp.name) / "target/latest.sh").read_bytes(), b"echo " + version + b"\n")
