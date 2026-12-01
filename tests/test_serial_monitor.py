import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tools import serial_monitor as serial_module
from tools.serial_monitor import SerialMonitorTool


class SerialMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        self.addCleanup(self.tool.cleanup)
        self.a = self.join("operator")
        self.b = self.join("viewer")

    def join(self, name):
        reply, status = self.tool.api("clients/join", b"", {"name": name}, {})
        self.assertEqual(status, 200)
        return {"clientId": reply["clientId"], "token": reply["token"]}

    def call(self, action, actor=None, **body):
        data = {**(actor or self.a), "sessionId": self.tool.extra()["sessionId"], **body}
        return self.tool.api(action, b"", data, {})

    def connect(self, **config):
        ok, message = self.tool.start({**self.a, "config": {"port": "SIMULATED_PORT", **config}})
        self.assertTrue(ok, message)
        wait_for(lambda: self.tool.extra()["connected"])
        return self.factory.devices[-1]

    def send(self, payload, actor=None, write_id="write-1", **extra):
        return self.call("input", actor, data=base64.b64encode(payload).decode(),
                         writeId=write_id, **extra)

    def disconnect(self, actor=None):
        ok, message = self.tool.request_stop({**(actor or self.a),
                                             "sessionId": self.tool.extra()["sessionId"]})
        self.assertTrue(ok, message)
        wait_for(lambda: not self.tool.is_alive())

    def test_viewers_share_one_device_and_receive_identical_bytes(self):
        q1, q2 = self.tool.subscribe(), self.tool.subscribe()
        port = self.connect()
        self.assertFalse(self.tool.start({**self.b})[0])
        self.assertEqual(len(self.factory.calls), 1)
        payload = b"\x1b[32mboot\x1b[0m\r\n\xe4\xb8\xad\xe6\x96\x87\xff"
        port.feed(payload)
        wait_for(lambda: self.tool.stats["rxBytes"] == len(payload))
        for subscription in (q1, q2):
            frames = []
            while not subscription.empty():
                event = subscription.get_nowait()
                if event["type"] == "serial":
                    frames.append(base64.b64decode(event["data"]["data"]))
            self.assertEqual(b"".join(frames), payload)
        self.assertNotIn("serialHistory", self.tool.snapshot())
        self.assertNotIn("serialHistory", self.tool.summary())
        self.assertTrue(self.tool.snapshot(True)["serialHistory"])

    def test_read_only_window_cannot_write_or_disconnect(self):
        port = self.connect()
        self.assertEqual(self.send(b"reboot\r", self.b)[1], 409)
        denied = self.tool.authorize_api("stop", self.b)
        self.assertEqual(denied[1], 409)
        self.assertFalse(self.tool.request_stop({**self.b,
                         "sessionId": self.tool.extra()["sessionId"]})[0])
        self.assertFalse(port.writes)
        self.assertTrue(self.tool.extra()["connected"])

    def test_credentials_cannot_be_guessed_and_are_not_in_broadcasts(self):
        self.connect()
        self.assertEqual(self.send(b"x", {**self.a, "token": self.b["token"]})[1], 401)
        public = json.dumps(self.tool.snapshot(True)) + json.dumps(self.tool.summary())
        self.assertNotIn(self.a["token"], public)
        self.assertNotIn(self.b["token"], public)
        self.assertEqual(self.tool.authorize_api("start", {})[1], 401)
        self.assertEqual(self.tool.authorize_api("config", self.a)[1], 409)

    def test_explicit_takeover_release_and_leave_do_not_send_or_reopen(self):
        port = self.connect()
        self.assertEqual(self.call("control/acquire", self.b)[1], 409)
        self.assertEqual(self.call("control/acquire", self.b, force=True)[1], 200)
        self.assertEqual(self.send(b"old", self.a)[1], 409)
        self.assertEqual(self.send(b"new", self.b)[1], 200)
        self.assertEqual(self.call("clients/leave", self.b)[1], 200)
        self.assertTrue(self.tool.extra()["connected"])
        self.assertTrue(self.tool.extra()["controller"]["stale"])
        self.assertEqual(self.call("control/acquire", self.a)[1], 409)
        self.assertEqual(self.call("control/acquire", self.a, force=True)[1], 200)
        self.assertEqual(self.call("control/release", self.a)[1], 200)
        self.assertIsNone(self.tool.extra()["controller"])
        self.assertTrue(self.tool.extra()["connected"])
        self.b = self.join("viewer returned")
        self.assertEqual(self.call("control/acquire", self.b)[1], 200)
        self.assertEqual(port.writes, [b"new"])
        self.assertEqual(len(self.factory.calls), 1)

    def test_successful_write_id_is_deduplicated_without_retaining_contents(self):
        port = self.connect()
        sensitive = b"test-secret-do-not-log\r"
        reply, status = self.send(sensitive)
        self.assertEqual(status, 200)
        self.assertFalse(reply["duplicate"])
        self.assertTrue(self.send(sensitive)[0]["duplicate"])
        self.assertEqual(self.send(b"different")[1], 409)
        self.assertEqual(port.writes, [sensitive])
        self.assertEqual(self.tool.stats["txCount"], 1)
        self.assertNotIn(sensitive.decode().strip(), repr(self.tool._writes))
        self.assertNotIn(sensitive.decode().strip(), json.dumps(self.tool.snapshot(True)))
        self.disconnect()
        self.assertNotIn(sensitive.decode().strip(),
                         (Path(self.temp.name) / "logs/serial-monitor.log").read_text())

    def test_new_session_rejects_old_input_and_old_disconnect(self):
        self.connect()
        old_session = self.tool.extra()["sessionId"]
        self.disconnect()
        port = self.connect()
        self.assertNotEqual(old_session, self.tool.extra()["sessionId"])
        self.assertEqual(self.send(b"stale", sessionId=old_session)[1], 409)
        self.assertFalse(self.tool.request_stop({**self.a, "sessionId": old_session})[0])
        self.assertEqual(self.call("output", after=0, sessionId=old_session)[1], 409)
        self.assertFalse(port.writes)
        self.assertTrue(self.tool.extra()["connected"])

    def test_partial_write_stops_without_automatic_retry(self):
        port = self.connect()
        port.partial_write = True
        self.assertEqual(self.send(b"command\r")[1], 500)
        wait_for(lambda: not self.tool.is_alive())
        self.assertEqual(self.send(b"command\r")[1], 409)
        self.assertEqual(port.writes, [b"command\r"])
        self.assertTrue(port.closed)
        self.assertEqual(self.tool.stats["consecutiveFailures"], 1)
        self.assertEqual(self.tool.extra()["phase"], "error")

    def test_read_failure_closes_connection_and_requires_manual_reconnect(self):
        port = self.connect()
        port.read_error = OSError("simulated USB unplug")
        port.cancel_read()
        wait_for(lambda: not self.tool.is_alive())
        self.assertIn("USB unplug", self.tool.extra()["error"])
        self.assertTrue(port.closed)
        self.assertIsNone(self.tool.extra()["controller"])
        self.assertEqual(len(self.factory.calls), 1)

    def test_busy_port_reports_error_and_can_be_retried_manually(self):
        self.factory.error = PermissionError("Access denied")
        self.assertTrue(self.tool.start({**self.a, "config": {"port": "COM99"}})[0])
        wait_for(lambda: not self.tool.is_alive())
        self.assertIn("串口被占用", self.tool.extra()["error"])
        self.factory.error = None
        self.connect()
        self.assertEqual(self.tool.stats["consecutiveFailures"], 0)

    def test_byte_and_frame_bounds_report_replay_gaps(self):
        self.connect(saveLog=False)
        sid = self.tool.extra()["sessionId"]
        with patch.object(serial_module, "MAX_BUFFER", 10), patch.object(serial_module, "MAX_FRAMES", 3):
            for _ in range(5):
                self.tool._record(b"1234", sid)
            extra = self.tool.extra()
            self.assertEqual(extra["bufferBytes"], 8)
            self.assertEqual(extra["firstSeq"], 4)
            reply, status = self.call("output", after=0)
            self.assertEqual(status, 200)
            self.assertTrue(reply["gap"])
            self.assertEqual([f["seq"] for f in reply["frames"]], [4, 5])
            self.tool._record(b"", "an-old-session")
            self.assertEqual(self.tool.extra()["lastSeq"], 5)
        self.assertTrue(self.tool.extra()["trimmed"])

    def test_connection_validation_and_config_whitelist(self):
        for bad in ({"port": ""}, {"port": "a\nb"}, {"baudrate": 0},
                    {"baudrate": True}, {"bytesize": 9}, {"bytesize": 8.0}, {"stopbits": True},
                    {"parity": "invalid"}, {"dtr": "yes"}):
            with self.subTest(bad=bad):
                ok, _ = self.tool.start({**self.a, "config": {"port": "TEST", **bad}})
                self.assertFalse(ok)
        self.assertFalse(self.factory.calls)
        self.connect(baudrate=921600, username="root", password="unused-secret")
        saved = json.loads((Path(self.temp.name) / "config/serial_monitor.json").read_text())
        self.assertEqual(saved["baudrate"], 921600)
        self.assertNotIn("password", saved)
        self.assertNotIn("username", saved)
        self.assertNotIn("token", self.tool.start_options)

    def test_input_requires_valid_bounded_bytes_and_request_id(self):
        port = self.connect()
        for body in ({"data": "!bad", "writeId": "x"}, {"data": "", "writeId": "x"},
                     {"data": "eA==", "writeId": ""},
                     {"data": base64.b64encode(b"x" * 16385).decode(), "writeId": "x"}):
            with self.subTest(body=list(body)):
                self.assertEqual(self.call("input", **body)[1], 400)
        self.assertFalse(port.writes)

    def test_logging_reassembles_split_utf8_and_shutdown_closes_device(self):
        port = self.connect()
        encoded = "中文串口\r\n".encode()
        port.feed(encoded[:1])
        wait_for(lambda: self.tool.stats["rxBytes"] == 1)
        port.feed(encoded[1:])
        wait_for(lambda: self.tool.stats["rxBytes"] == len(encoded))
        self.tool.cleanup()
        self.assertTrue(port.closed)
        logged = (Path(self.temp.name) / "logs/serial-monitor.log").read_text(encoding="utf-8")
        self.assertIn("中文串口", logged)
        self.assertNotIn("\ufffd", logged)

    def test_logging_failure_does_not_prevent_terminal_access(self):
        self.tool._log_dir = str(Path(self.temp.name) / "not-a-directory")
        Path(self.tool._log_dir).write_text("occupied")
        port = self.connect()
        self.assertEqual(self.tool.extra()["logPath"], "")
        self.assertEqual(self.send(b"status\r")[1], 200)
        self.assertEqual(port.writes, [b"status\r"])

    def test_expired_observer_rejoins_but_stale_owner_is_not_auto_reassigned(self):
        self.connect()
        with self.tool.lock:
            self.tool._clients[self.a["clientId"]]["seen"] = 0
            self.tool._clients[self.b["clientId"]]["seen"] = 0
        extra = self.tool.extra()
        self.assertEqual(extra["controller"]["clientId"], self.a["clientId"])
        self.assertTrue(extra["controller"]["stale"])
        self.assertEqual(self.call("clients/heartbeat", self.b)[1], 401)
        self.assertEqual(self.tool.extra()["controller"]["clientId"], self.a["clientId"])


if __name__ == "__main__":
    unittest.main()
