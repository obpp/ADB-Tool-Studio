import base64
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fake_serial import FakeFactory, FakeSerial, fake_ports, wait_for
from tests.shell_serial import ShellSerial
from tools.serial_monitor import SerialMonitorTool
from tools.serial_scripts import MAX_WIRE_LINE, ScriptLibrary, script_bytes


class SerialScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        self.addCleanup(self.tool.cleanup)
        reply, _ = self.tool.api("clients/join", b"", {"name": "operator"}, {})
        self.actor = {"clientId": reply["clientId"], "token": reply["token"]}
        reply, _ = self.tool.api("clients/join", b"", {"name": "observer"}, {})
        self.observer = {"clientId": reply["clientId"], "token": reply["token"]}

    def call(self, action, actor=None, **body):
        data = {**(actor or self.actor), "sessionId": self.tool.extra()["sessionId"], **body}
        return self.tool.api(action, b"", data, {})

    def connect(self):
        self.assertTrue(self.tool.start({**self.actor, "config": {"port": "SIMULATED_PORT", "saveLog": False}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        return self.factory.devices[-1]

    def start_script(self, content="printf 'script done\\n'\n", actor=None, **options):
        return self.call("scripts/run", actor, content=content, requestId="request-1", **options)

    def finish(self):
        wait_for(lambda: not self.tool.scripts.snapshot()["active"], timeout=8)
        return self.tool.scripts.snapshot()

    def board_protocol(self, port, payload, done=True, size_delta=0):
        def reply(data):
            job = self.tool.scripts.snapshot()
            labels = re.findall(rb"\\036ATS:%s:([^:']+):(?:%s|0)", data)
            for raw_label in labels:
                label = raw_label.decode()
                if label == "DONE" and not done:
                    continue
                value = str(len(script_bytes(payload)) + size_delta) if label == "SIZE" else "0"
                marker = b"\x1eATS:" + job["id"].encode() + b":" + label.encode() + b":" + value.encode() + b"\x1f\n"
                port.feed(marker[:7])
                port.feed(marker[7:])
        port.on_write = reply

    def output(self):
        return b"".join(base64.b64decode(frame["data"]) for frame in self.tool.snapshot(True)["serialHistory"])

    def test_library_import_normalizes_line_endings_and_survives_reload(self):
        reply, status = self.call("scripts/save", name="自定义.any", content="\ufeff#!/bin/sh\r\nfor x in a b; do echo $x; done\r\n")
        self.assertEqual(status, 200)
        item = reply["script"]
        self.assertEqual(item["name"], "自定义.any")
        self.assertNotIn("\r", item["content"])
        restored = ScriptLibrary(self.temp.name)
        self.assertEqual(restored.get(item["id"])["content"], item["content"])
        for invalid in ("../../escape", "missing", ""):
            self.assertEqual(self.call("scripts/get", id=invalid)[1], 400)
        self.assertEqual(self.call("scripts/delete", id=item["id"])[1], 200)
        self.assertEqual(self.call("scripts/list")[0]["scripts"], [])

    def test_observer_and_old_session_cannot_start_or_interrupt(self):
        port = self.connect()
        self.assertEqual(self.start_script(actor=self.observer)[1], 409)
        self.assertEqual(self.start_script(sessionId="old-session")[1], 409)
        self.assertFalse(port.writes)
        self.start_script()
        wait_for(lambda: len(port.writes) > 0)
        job = self.tool.scripts.snapshot()
        self.assertEqual(self.call("scripts/cancel", self.observer, jobId=job["id"])[1], 409)
        self.assertEqual(self.call("scripts/cancel", jobId=job["id"])[1], 200)
        self.assertEqual(self.finish()["phase"], "cancelled")
        self.assertEqual(port.writes[-1], b"\x03")
        self.assertTrue(self.tool.extra()["connected"])

    def test_transfer_locks_manual_input_and_echo_cannot_fake_acknowledgement(self):
        port = self.connect()
        port.on_write = lambda data: port.feed(data + b"\n")
        with patch("tools.serial_scripts.ACK_TIMEOUT", 0.1):
            self.start_script()
            wait_for(lambda: len(port.writes) > 0)
            self.assertEqual(self.call("input", data="eA==", writeId="manual")[1], 409)
            job = self.finish()
        self.assertEqual(job["phase"], "timeout")
        self.assertEqual(len(port.writes), 2)
        self.assertEqual(port.writes[-1], b"\x03")
        self.assertNotIn(b":DONE:", b"".join(port.writes))

    def test_acknowledged_transfer_and_duplicate_run_do_not_run_twice(self):
        port = self.connect()
        content = "echo arbitrary\n" * 200
        self.board_protocol(port, content)
        self.assertEqual(self.start_script(content)[1], 200)
        self.assertEqual(self.finish()["phase"], "completed")
        writes = list(port.writes)
        self.assertTrue(all(len(line) <= MAX_WIRE_LINE for line in writes))
        self.assertEqual(self.start_script(content)[0]["duplicate"], True)
        self.assertEqual(port.writes, writes)
        self.assertEqual(self.start_script("different")[1], 409)
        self.assertEqual(self.tool.scripts.snapshot()["uploadedBytes"], len(script_bytes(content)))

    def test_wrong_file_length_never_executes_partial_script(self):
        port = self.connect()
        content = "echo important\n"
        self.board_protocol(port, content, size_delta=-1)
        self.start_script(content)
        result = self.finish()
        self.assertEqual(result["phase"], "failed")
        self.assertIn("长度校验失败", result["error"])
        self.assertNotIn(b":DONE:", b"".join(port.writes))

    def test_unlimited_runtime_handoff_and_cancel_by_new_controller(self):
        port = self.connect()
        content = "while :; do sleep 1; done\n"
        self.board_protocol(port, content, done=False)
        self.start_script(content, timeout=0)
        wait_for(lambda: self.tool.scripts.snapshot()["phase"] == "running")
        time.sleep(0.15)
        self.assertTrue(self.tool.scripts.snapshot()["active"])
        self.assertEqual(self.call("control/acquire", self.observer, force=True)[1], 200)
        job = self.tool.scripts.snapshot()
        self.assertEqual(self.call("scripts/cancel", self.observer, jobId=job["id"])[1], 200)
        self.assertEqual(self.finish()["phase"], "cancelled")
        self.assertEqual(port.writes[-1], b"\x03")

    def test_execution_timeout_is_optional_and_sends_one_interrupt(self):
        port = self.connect()
        content = "sleep 30\n"
        self.board_protocol(port, content, done=False)
        self.start_script(content, timeout=0.1)
        result = self.finish()
        self.assertEqual(result["phase"], "timeout")
        self.assertEqual(port.writes.count(b"\x03"), 1)
        self.assertTrue(self.tool.extra()["connected"])

    def test_manual_ctrl_c_ends_the_job_without_sending_it_twice(self):
        port = self.connect()
        content = "read value\n"
        self.board_protocol(port, content, done=False)
        self.start_script(content)
        wait_for(lambda: self.tool.scripts.snapshot()["phase"] == "running")
        self.assertEqual(self.call("input", data="Aw==", writeId="interrupt")[1], 200)
        self.assertEqual(self.finish()["phase"], "cancelled")
        self.assertEqual(port.writes.count(b"\x03"), 1)

    def test_missing_request_id_and_invalid_options_send_nothing(self):
        port = self.connect()
        for body in ({"timeout": -1}, {"interpreter": ""}, {"remoteDir": "relative"},
                     {"args": "'unfinished"}, {"content": "bad\x00text"}, {"requestId": ""}):
            values = {"content": "echo ok\n", "requestId": "req", **body}
            self.assertEqual(self.call("scripts/run", **values)[1], 409)
        self.assertFalse(port.writes)

    def test_connection_loss_ends_job_without_reconnecting(self):
        port = self.connect()
        self.start_script()
        wait_for(lambda: len(port.writes) > 0)
        port.read_error = OSError("USB unplugged")
        self.assertEqual(self.finish()["phase"], "failed")
        self.assertEqual(len(self.factory.calls), 1)

    def test_disconnecting_does_not_send_a_late_interrupt_to_a_closed_port(self):
        port = self.connect()
        self.start_script()
        wait_for(lambda: len(port.writes) > 0)
        writes = list(port.writes)
        self.assertTrue(self.tool.request_stop({**self.actor, "sessionId": self.tool.extra()["sessionId"]})[0])
        self.finish()
        wait_for(lambda: not self.tool.is_alive())
        self.assertEqual(port.writes, writes)
        self.assertTrue(port.closed)

    def test_real_shell_runs_long_script_functions_pipelines_heredocs_and_literal_arguments(self):
        executable = os.environ.get("SERIAL_TEST_SHELL") or shutil.which("sh")
        if not executable:
            self.skipTest("Set SERIAL_TEST_SHELL to a local POSIX shell")
        self.tool._port_factory = lambda config: ShellSerial(executable)
        self.assertTrue(self.tool.start({**self.actor, "config": {"port": "SIMULATED_PORT", "saveLog": False}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        path = Path(self.temp.name).as_posix()
        directory = "/" + path[0].lower() + path[2:] if os.name == "nt" else path
        long_line = "x" * 7000
        content = ("#!/bin/sh\n" + "# " + long_line + "\n" +
                   "report() { printf 'item:%s\\n' \"$1\"; }\nfor i in 1 2 3; do report \"$i\"; done\n" +
                   "cat <<'CUSTOM_END' | tr 'a-z' 'A-Z'\nquoted $HOME ' \\\nCUSTOM_END\n" +
                   "printf 'args:<%s>:<%s>\\n' \"$1\" \"$2\"\nprintf '中文完成\\n'\n")
        reply, status = self.start_script(content, args="'with space' '$(echo must-remain-literal)'", remoteDir=directory)
        self.assertEqual(status, 200, reply)
        job = self.finish()
        self.assertEqual(job["phase"], "completed", (job, self.output()[-5000:]))
        out = self.output().decode("utf-8", "replace")
        self.assertIn("item:1", out)
        self.assertIn("item:3", out)
        self.assertIn("QUOTED $HOME", out)
        self.assertIn("args:<with space>:<$(echo must-remain-literal)>", out)
        self.assertIn("中文完成", out)
        self.assertEqual(job["uploadedBytes"], len(script_bytes(content)))
        self.assertEqual(list(Path(self.temp.name).glob("ats-serial-*.sh")), [])
        self.assertTrue(all(len(line) <= MAX_WIRE_LINE for line in self.tool._port.writes))

    def test_real_shell_reports_nonzero_exit_and_exec_completion(self):
        executable = os.environ.get("SERIAL_TEST_SHELL") or shutil.which("sh")
        if not executable:
            self.skipTest("Set SERIAL_TEST_SHELL to a local POSIX shell")
        self.tool._port_factory = lambda config: ShellSerial(executable)
        self.assertTrue(self.tool.start({**self.actor, "config": {"port": "SIMULATED_PORT", "saveLog": False}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        path = Path(self.temp.name).as_posix()
        directory = "/" + path[0].lower() + path[2:] if os.name == "nt" else path
        self.start_script("exit 7\n", remoteDir=directory)
        self.assertEqual(self.finish()["exitCode"], 7)
        reply, status = self.call("scripts/run", content="exec printf 'EXEC_DONE\\n'\n", remoteDir=directory,
                                  requestId="second-request")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.finish()["phase"], "completed")
        self.assertIn(b"EXEC_DONE", self.output())
        reply, status = self.call("scripts/run", content="read -r reply\nprintf 'INPUT:<%s>\\n' \"$reply\"\n",
                                  remoteDir=directory, requestId="interactive-request")
        self.assertEqual(status, 200, reply)
        wait_for(lambda: self.tool.scripts.snapshot()["phase"] == "running")
        self.assertEqual(self.call("input", data=base64.b64encode(b"typed answer\r").decode(), writeId="answer")[1], 200)
        self.assertEqual(self.finish()["phase"], "completed")
        self.assertIn(b"INPUT:<typed answer>", self.output())


if __name__ == "__main__":
    unittest.main()
