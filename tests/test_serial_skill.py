"""Exercise the portable AI client against the real HTTP layer and fake UART."""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tools.serial_monitor import SerialMonitorTool

SCRIPT = Path(__file__).resolve().parents[1] / "ai-skills/adb-tools-serial/scripts/serial_client.py"
spec = importlib.util.spec_from_file_location("serial_skill_client", SCRIPT)
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)


class SerialSkillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        registry = server.Registry(self.temp.name, [])
        registry.tools, registry.order = {self.tool.id: self.tool}, [self.tool.id]
        self.registry = patch.object(server, "registry", registry)
        self.registry.start()
        self.addCleanup(self.registry.stop)
        connection_patch = patch.multiple(server.connection,
                                          _connection=server.connection.Connection(self.temp.name),
                                          _monitor=None)
        connection_patch.start()
        self.addCleanup(connection_patch.stop)
        self.app = server.AppServer().start()
        self.addCleanup(self.app.stop)
        self.client = skill.Bridge(self.app.url + "serial-monitor", Path(self.temp.name) / "ai.json")
        self.client.join("AI test")

    def connect(self):
        args = skill.parser().parse_args(["connect", "--port", "SIMULATED_PORT", "--baud", "921600"])
        reply = self.client.connect(args)
        self.assertTrue(reply["connected"])
        return self.factory.devices[-1]

    def test_file_commands_upload_host_path_board_path_status_and_stop(self):
        self.connect()
        source = Path(self.temp.name) / "private-script.sh"
        source.write_text("echo test-only-script-content\n", encoding="utf-8")
        for selection in (("--file", str(source)), ("--windows-path", str(source)),
                          ("--board-path", "/root/existing.sh")):
            args = skill.parser().parse_args(["--session-file", str(self.client.path), "run-file",
                                              *selection, "--to", "/tmp/target"])
            result = skill.run(args)
            self.assertTrue(result["ok"])
            self.assertTrue(result["job"]["active"])
            self.assertNotIn("test-only-script-content", json.dumps(result))
            query = skill.parser().parse_args(["--session-file", str(self.client.path), "file-status"])
            self.assertEqual(skill.run(query)["job"]["id"], result["job"]["id"])
            stop = skill.parser().parse_args(["--session-file", str(self.client.path), "file-stop",
                                              "--job-id", result["job"]["id"]])
            self.assertTrue(skill.run(stop)["ok"])
            wait_for(lambda: not self.tool.transfer.thread.is_alive())
            self.assertEqual(self.tool.transfer.snapshot()["phase"], "cancelled")

    def test_file_preset_commands_save_list_run_and_delete(self):
        self.connect()
        source = Path(self.temp.name) / "preset.sh"
        source.write_bytes(b"echo PRESET\n")
        def command(*items):
            return skill.run(skill.parser().parse_args(["--session-file", str(self.client.path), *items]))
        reply = command("save-file-preset", "--title", "一键测试", "--file", str(source), "--overwrite")
        record = reply["presets"][0]
        self.assertEqual(record["source"], "stored")
        self.assertEqual(command("file-presets")["presets"], [record])
        reply = command("run-file-preset", "--id", record["id"])
        self.assertEqual(reply["job"]["filePresetId"], record["id"])
        command("file-stop", "--job-id", reply["job"]["id"])
        wait_for(lambda: not self.tool.transfer.thread.is_alive())
        self.assertEqual(command("delete-file-preset", "--id", record["id"])["presets"], [])

    def test_shared_reader_handoff_and_leave_keep_the_same_hardware_connection(self):
        port = self.connect()
        observer = skill.Bridge(self.app.url, Path(self.temp.name) / "observer.json")
        joined = observer.join("second AI")
        token = observer.session["token"]
        self.assertNotIn(token, json.dumps(joined))
        port.feed("中文输出\r\n".encode())
        wait_for(lambda: self.tool.stats["rxBytes"] == len("中文输出\r\n".encode()))
        self.assertIn("中文输出", observer.read()["text"])
        self.assertEqual(observer.read()["text"], "")
        with self.assertRaises(skill.BridgeError):
            observer.send(b"not allowed\r")
        with self.assertRaises(skill.BridgeError):
            observer.post("control/acquire", generation=True)
        self.assertFalse(port.writes)
        observer.post("control/acquire", {"force": True}, generation=True)
        self.assertFalse(self.client.status()["isController"])
        self.assertEqual(observer.send(b"uname -a\r")["bytesSent"], 9)
        self.assertEqual(port.writes, [b"uname -a\r"])
        self.assertEqual(observer.leave()["serialDisconnected"], False)
        self.assertFalse(observer.path.exists())
        self.assertTrue(self.tool.extra()["connected"])
        self.assertIsNone(self.tool.extra()["controller"])
        self.assertEqual(len(self.factory.calls), 1)

    def test_old_session_is_not_silently_reused_to_send_to_a_new_connection(self):
        self.connect()
        old_sid = self.client.session["sessionId"]
        self.client.post("stop", generation=True)
        wait_for(lambda: not self.tool.is_alive())
        other, _ = self.tool.api("clients/join", b"", {"name": "human"}, {})
        self.assertTrue(self.tool.start({**other, "config": {"port": "OTHER_PORT"}})[0])
        wait_for(lambda: self.tool.extra()["connected"])
        self.assertNotEqual(old_sid, self.tool.extra()["sessionId"])
        with self.assertRaisesRegex(skill.BridgeError, "会话已变化"):
            self.client.send(b"old command\r")
        self.assertFalse(self.factory.devices[-1].writes)
        self.assertTrue(self.client.read()["sessionChanged"])
        with self.assertRaises(skill.BridgeError):
            self.client.send(b"still read only\r")
        self.assertFalse(self.factory.devices[-1].writes)

    def test_secret_send_does_not_echo_or_persist_secret(self):
        port = self.connect()
        args = skill.parser().parse_args(["--session-file", str(self.client.path), "send", "--secret"])
        with patch.object(skill.getpass, "getpass", return_value="test-only-sensitive-value"):
            result = skill.run(args)
        self.assertEqual(port.writes, [b"test-only-sensitive-value\r"])
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertNotIn("sensitive", self.client.path.read_text())
        self.assertNotIn("sensitive", json.dumps(self.tool.snapshot(True)))

    def test_partial_write_is_never_automatically_retried(self):
        port = self.connect()
        port.partial_write = True
        with self.assertRaises(skill.BridgeError):
            self.client.send(b"command\r")
        wait_for(lambda: not self.tool.is_alive())
        self.assertEqual(port.writes, [b"command\r"])
        self.assertEqual(len(self.factory.calls), 1)

    def test_incremental_reads_preserve_utf8_across_command_invocations(self):
        port = self.connect()
        data = "跨块中文".encode()
        port.feed(data[:1])
        wait_for(lambda: self.tool.stats["rxBytes"] == 1)
        self.assertEqual(self.client.read()["text"], "")
        port.feed(data[1:])
        wait_for(lambda: self.tool.stats["rxBytes"] == len(data))
        restored = skill.Bridge(session_file=self.client.path)
        self.assertEqual(restored.read()["text"], "跨块中文")

    def test_discovery_and_ports_do_not_open_or_take_over_a_serial_port(self):
        logs = Path(self.temp.name) / "logs"
        logs.mkdir(exist_ok=True)
        (logs / "app.log").write_text("服务已启动: " + self.app.url, encoding="utf-8")
        with patch.dict(skill.os.environ, {"LOCALAPPDATA": self.temp.name, "APPDATA": self.temp.name}):
            discovered = skill.discover(self.temp.name)
        self.assertIn(self.app.url, [item["url"] for item in discovered["services"]])
        self.assertTrue(self.client.request(skill.API + "ports", {})["available"])
        self.assertFalse(self.factory.calls)
        self.assertIsNone(self.tool.extra()["controller"])

    def test_cli_runs_in_a_fresh_process_without_displaying_token(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--session-file", str(self.client.path), "status"],
                                capture_output=True, text=True, encoding="utf-8", timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        self.assertNotIn(self.client.session["token"], result.stdout + result.stderr)

    def test_join_does_not_abandon_an_existing_controller_identity(self):
        self.connect()
        original = self.client.session["clientId"]
        with self.assertRaisesRegex(skill.BridgeError, "仍持有控制权"):
            self.client.join("replacement")
        self.assertEqual(self.tool.extra()["controller"]["clientId"], original)
        self.assertEqual(self.client.session["clientId"], original)

    def test_expired_observer_can_explicitly_rejoin(self):
        with self.tool.lock:
            self.tool._clients[self.client.session["clientId"]]["seen"] = 0
        self.tool.extra()
        with self.assertRaises(skill.BridgeError) as error:
            self.client.read()
        self.assertEqual(error.exception.status, 401)
        old_token = self.client.session["token"]
        self.client.join("returned AI")
        self.assertNotEqual(self.client.session["token"], old_token)
        self.assertEqual(self.client.read()["text"], "")

    def test_only_explicit_disconnect_closes_hardware(self):
        port = self.connect()
        self.client.post("stop", generation=True)
        wait_for(lambda: not self.tool.is_alive())
        self.assertTrue(port.closed)

    def test_remote_and_credential_urls_are_rejected(self):
        for address in ("http://example.com:8765", "https://127.0.0.1:8765", "http://a:b@localhost:8765"):
            with self.subTest(address=address), self.assertRaises(skill.BridgeError):
                skill.Bridge(address)


    def test_powershell_observer_fallback_uses_the_same_live_connection(self):
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            self.skipTest("PowerShell is not installed")
        port = self.connect()
        text = "PowerShell observer 中文\r\n"
        port.feed(text.encode())
        wait_for(lambda: self.tool.stats["rxBytes"] == len(text.encode()))
        reference = (SCRIPT.parents[1] / "references/http-api.md").read_text(encoding="utf-8")
        source = reference.split("```powershell\n", 1)[1].split("```", 1)[0]
        source = source.replace("127.0.0.1:PORT", "127.0.0.1:%d" % self.app.port)
        source = source.replace("CHANNEL_ID", "default")
        source = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new();\n" + source
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", source],
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["text"], text)
        self.assertEqual(len(self.factory.calls), 1)
        self.assertFalse(port.writes)
        self.assertEqual(self.tool.extra()["controller"]["clientId"], self.client.session["clientId"])


if __name__ == "__main__":
    unittest.main()
