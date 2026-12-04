"""Copy/run integration through a real local shell behind simulated UARTs."""
import base64
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tests.shell_serial import ShellSerial
from tools.serial_manager import SerialMonitorManager
from tools.serial_monitor import SerialMonitorTool
from tools.serial_transfer import posix_checksum

SHELL = os.environ.get("SERIAL_TEST_SHELL")


def board_path(path):
    value = Path(path).as_posix()
    return "/" + value[0].lower() + value[2:] if os.name == "nt" else value


class TransferGuards(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports, self.temp.name)
        self.addCleanup(self.tool.cleanup)
        self.actor = self.join()
        self.assertTrue(self.tool.start({**self.actor, "config": {"port": "TEST"}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        self.actor["sessionId"] = self.tool.extra()["sessionId"]

    def join(self):
        reply, _ = self.tool.api("clients/join", b"", {"name": "test"}, {})
        return {"clientId": reply["clientId"], "token": reply["token"],
                "sessionId": self.tool.extra()["sessionId"]}

    def request(self, **extra):
        return {**self.actor, "source": "upload", "name": "test.sh", "data": "ZWNobyBvawo=",
                "requestId": secrets.token_hex(8), **extra}

    def api(self, action, data):
        return self.tool.api(action, b"", data, {})

    def test_reader_and_stale_generation_cannot_copy_or_read_host_file(self):
        for identity in (self.join(), {**self.actor, "sessionId": "old-session"}):
            reply, status = self.api("files/run", {**self.request(source="windows", path="Z:/missing.sh"), **identity})
            self.assertEqual(status, 409)
            self.assertFalse(reply["ok"])
        self.assertEqual(self.factory.devices[0].writes, [])

    def test_invalid_paths_encoding_and_binary_are_rejected_without_writes(self):
        cases = ({"remoteDir": "relative"}, {"filename": "../escape.sh"}, {"filename": "bad\nname.sh"},
                 {"source": "windows", "path": "relative.sh"}, {"source": "board", "path": "relative.sh"},
                 {"data": "////"}, {"data": "AA=="}, {"data": "not base64!"}, {"timeout": -1},
                 {"interpreter": "sh\necho bad"}, {"args": "'unclosed"})
        for fields in cases:
            reply, status = self.api("files/run", self.request(**fields))
            self.assertEqual(status, 409, fields)
            self.assertFalse(reply["ok"])
        self.assertEqual(self.factory.devices[0].writes, [])

    def test_dedup_busy_lock_and_cancel_are_scoped_to_the_current_job(self):
        request = self.request()
        reply, status = self.api("files/run", request)
        self.assertEqual(status, 200, reply)
        wait_for(lambda: bool(self.factory.devices[0].writes))
        reply, status = self.api("files/run", request)
        self.assertEqual(status, 200)
        self.assertTrue(reply["duplicate"])
        self.assertEqual(self.api("files/run", {**request, "name": "different.sh"})[1], 409)
        self.assertEqual(self.api("files/run", self.request())[1], 409)
        self.assertEqual(self.api("input", {**self.actor, "data": "cm9vdA0=", "writeId": "blocked"})[1], 409)
        self.assertEqual(self.api("files/cancel", {**self.actor, "jobId": "old"})[1], 409)
        reply, status = self.api("input", {**self.actor, "data": "Aw==", "writeId": "interrupt"})
        self.assertEqual(status, 200)
        wait_for(lambda: not self.tool.transfer.snapshot()["active"])
        self.assertEqual(self.tool.transfer.snapshot()["phase"], "cancelled")
        self.assertEqual(self.factory.devices[0].writes.count(b"\x03"), 1)

    def test_terminal_echo_is_not_an_ack_and_timeout_never_executes(self):
        device = self.factory.devices[0]
        device.on_write = lambda data: device.feed(data)
        with patch("tools.serial_transfer.ACK_TIMEOUT", 0.05):
            self.api("files/run", self.request())
            wait_for(lambda: not self.tool.transfer.snapshot()["active"])
        self.assertEqual(self.tool.transfer.snapshot()["phase"], "timeout")
        self.assertFalse(any(b":START:" in payload for payload in device.writes))

    def test_disconnect_does_not_send_late_interrupt_to_a_reopened_port(self):
        self.api("files/run", self.request())
        wait_for(lambda: bool(self.factory.devices[0].writes))
        self.tool.request_stop(self.actor)
        wait_for(lambda: not self.tool.is_alive() and not self.tool.transfer.snapshot()["active"])
        self.tool.start({**self.actor, "config": {"port": "OTHER"}})
        wait_for(lambda: self.tool.extra()["connected"])
        self.assertEqual(self.factory.devices[1].writes, [])


@unittest.skipUnless(SHELL, "set SERIAL_TEST_SHELL to a local POSIX shell; no board is used")
class TransferShellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ats-transfer-")
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory(lambda: ShellSerial(SHELL))
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports, self.temp.name)
        self.addCleanup(self.tool.cleanup)
        reply, _ = self.tool.api("clients/join", b"", {"name": "test"}, {})
        self.actor = {"clientId": reply["clientId"], "token": reply["token"]}
        self.tool.start({**self.actor, "config": {"port": "SHELL"}})
        wait_for(lambda: self.tool.extra()["connected"])
        self.actor["sessionId"] = self.tool.extra()["sessionId"]
        self.target = Path(self.temp.name) / "board dir ' $"

    def run_file(self, **fields):
        request = {**self.actor, "source": "upload", "name": "test.sh",
                   "data": base64.b64encode(b"echo COPIED_AND_EXECUTED\n").decode(),
                   "remoteDir": board_path(self.target), "requestId": secrets.token_hex(8), **fields}
        reply, status = self.tool.api("files/run", b"", request, {})
        self.assertEqual(status, 200, reply)
        wait_for(lambda: not self.tool.transfer.snapshot()["active"], timeout=12)
        return self.tool.transfer.snapshot(), request

    def output(self):
        return b"".join(base64.b64decode(frame["data"]) for frame in self.tool.snapshot(True)["serialHistory"])

    def test_windows_path_normalizes_bom_crlf_retains_copy_and_quotes_args(self):
        source = Path(self.temp.name) / "host input.sh"
        source.write_bytes(b"\xef\xbb\xbfprintf 'ARG=<%s>\\n' \"$1\"\r\nexit 0\r\n")
        job, request = self.run_file(source="windows", path='"' + str(source) + '"', args="'hello $world; tail'", filename="saved ' $.sh")
        self.assertEqual(job["phase"], "completed", job)
        self.assertTrue(job["copied"])
        self.assertEqual((self.target / "saved ' $.sh").read_bytes(), b"printf 'ARG=<%s>\\n' \"$1\"\nexit 0\n")
        self.assertIn(b"ARG=<hello $world; tail>", self.output())
        # A retry must not reread a changed Windows file or execute it again.
        source.unlink()
        count = len(self.factory.devices[0].writes)
        reply, status = self.tool.api("files/run", b"", request, {})
        self.assertEqual(status, 200)
        self.assertTrue(reply["duplicate"])
        self.assertEqual(len(self.factory.devices[0].writes), count)

    def test_uploaded_file_passes_cksum_and_preserves_utf8_content(self):
        payload = "echo '上传中文'\n".encode()
        job, _ = self.run_file(name="upload.sh", data=base64.b64encode(payload).decode())
        self.assertEqual(job["phase"], "completed", job)
        self.assertEqual((self.target / "upload.sh").read_bytes(), payload)
        self.assertEqual(list(self.target.glob("*.part")), [])

    def test_board_mv_without_n_still_saves_and_executes(self):
        # Match the real board: mv -n is unavailable, but ordinary POSIX commands work.
        self.factory.devices[0].write(
            b"mv() { if [ \"${1-}\" = -n ]; then printf 'mv: invalid option -- n\\n' >&2; return 1; fi; command mv \"$@\"; }\r")
        job, _ = self.run_file()
        self.assertEqual(job["phase"], "completed", job)
        self.assertEqual((self.target / "test.sh").read_bytes(), b"echo COPIED_AND_EXECUTED\n")

    def test_target_appearing_during_commit_is_not_overwritten_or_executed(self):
        original = self.tool.transfer._ack_command
        destination = self.target / "test.sh"
        def race(command, label, client_id):
            if label == "COMMIT":
                destination.write_bytes(b"created-by-another-process\n")
            return original(command, label, client_id)
        with patch.object(self.tool.transfer, "_ack_command", side_effect=race):
            job, _ = self.run_file()
        self.assertEqual(job["phase"], "failed", job)
        self.assertFalse(job["copied"])
        self.assertEqual(destination.read_bytes(), b"created-by-another-process\n")
        self.assertFalse(any(b":START:" in payload for payload in self.factory.devices[0].writes))

    def test_corrupted_final_copy_is_not_executed(self):
        self.factory.devices[0].write(b"cat() { printf 'corrupted-final-copy\\n'; }\r")
        job, _ = self.run_file()
        self.assertEqual(job["phase"], "failed", job)
        self.assertFalse(job["copied"])
        self.assertIn("保存目标文件失败", job["error"])
        self.assertEqual((self.target / "test.sh").read_bytes(), b"corrupted-final-copy\n")
        self.assertFalse(any(b":START:" in payload for payload in self.factory.devices[0].writes))

    def test_board_path_copies_to_destination_and_keeps_source(self):
        source = Path(self.temp.name) / "board ' source.sh"
        payload = b"printf 'BOARD_COPY_OK\\n'\n"
        source.write_bytes(payload)
        job, _ = self.run_file(source="board", path=board_path(source), filename="board-copy.sh")
        self.assertEqual(job["phase"], "completed", job)
        self.assertEqual(source.read_bytes(), payload)
        self.assertEqual((self.target / "board-copy.sh").read_bytes(), payload)
        self.assertIn(b"BOARD_COPY_OK\r\n", self.output())

    def test_missing_board_file_never_starts(self):
        job, _ = self.run_file(source="board", path=board_path(Path(self.temp.name) / "missing.sh"))
        self.assertEqual(job["phase"], "failed", job)
        self.assertFalse(job["copied"])
        self.assertFalse((self.target / "missing.sh").exists())
        self.assertFalse(any(b":START:" in payload for payload in self.factory.devices[0].writes))

    def test_existing_file_requires_overwrite_and_failed_transfer_preserves_it(self):
        self.target.mkdir()
        destination = self.target / "test.sh"
        destination.write_bytes(b"old file\n")
        job, _ = self.run_file()
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(destination.read_bytes(), b"old file\n")
        device, old_write = self.factory.devices[0], self.factory.devices[0].write
        def corrupt(data):
            if b"printf '%b'" in data:
                data = data.replace(b"\\0145", b"\\0146", 1)  # same size, different bytes
            return old_write(data)
        device.write = corrupt
        job, _ = self.run_file(overwrite=True)
        self.assertEqual(job["phase"], "failed", job)
        self.assertIn("完整性校验失败", job["error"])
        self.assertEqual(destination.read_bytes(), b"old file\n")
        device.write = old_write
        job, _ = self.run_file(overwrite=True)
        self.assertEqual(job["phase"], "completed", job)
        self.assertEqual(destination.read_bytes(), b"echo COPIED_AND_EXECUTED\n")

    def test_nonzero_exit_keeps_copy_and_reports_exit_code(self):
        job, _ = self.run_file(data=base64.b64encode(b"exit 7\n").decode())
        self.assertEqual(job["phase"], "failed", job)
        self.assertTrue(job["copied"])
        self.assertEqual(job["exitCode"], 7)
        self.assertEqual((self.target / "test.sh").read_bytes(), b"exit 7\n")

    def test_two_channels_can_copy_and_execute_independently(self):
        manager = SerialMonitorManager(str(Path(self.temp.name) / "manager"), self.factory, fake_ports, self.temp.name)
        self.addCleanup(manager.cleanup)
        created, _ = manager.api("channels/create", b"", {}, {})
        children = [manager.resolve_channel(), manager.resolve_channel(created["channelId"])]
        for index, child in enumerate(children):
            reply, _ = child.api("clients/join", b"", {"name": "multi"}, {})
            actor = {"clientId": reply["clientId"], "token": reply["token"]}
            self.assertTrue(manager.start({**actor, "channelId": child.channel_id, "config": {"port": "PORT%d" % index}})[0])
            wait_for(lambda: child.extra()["connected"])
            request = {**actor, "sessionId": child.extra()["sessionId"], "source": "upload", "name": "board.sh",
                       "data": base64.b64encode(("echo BOARD_%d\n" % index).encode()).decode(),
                       "remoteDir": board_path(self.target / str(index)), "requestId": "multi"}
            self.assertEqual(child.api("files/run", b"", request, {})[1], 200)
        wait_for(lambda: all(not child.transfer.snapshot()["active"] for child in children), timeout=12)
        for index, child in enumerate(children):
            self.assertEqual(child.transfer.snapshot()["phase"], "completed", child.transfer.snapshot())
            self.assertEqual((self.target / str(index) / "board.sh").read_bytes(), ("echo BOARD_%d\n" % index).encode())


class ChecksumTests(unittest.TestCase):
    def test_posix_known_vectors(self):
        self.assertEqual(posix_checksum(b""), "4294967295 0")
        self.assertEqual(posix_checksum(b"abc"), "1219131554 3")
