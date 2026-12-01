import base64
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tools.serial_monitor import SerialMonitorTool


class SerialHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.tool = SerialMonitorTool(self.temp.name, self.factory, fake_ports,
                                      str(Path(self.temp.name) / "logs"))
        registry = server.Registry(self.temp.name, [])
        registry.tools = {self.tool.id: self.tool}
        registry.order = [self.tool.id]
        self.patch = patch.object(server, "registry", registry)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        connection_patch = patch.multiple(server.connection,
                                          _connection=server.connection.Connection(self.temp.name),
                                          _monitor=None)
        connection_patch.start()
        self.addCleanup(connection_patch.stop)
        self.app = server.AppServer().start()
        self.addCleanup(self.app.stop)
        self.actor = self.request("clients/join", {"name": "HTTP operator"})[1]

    def request(self, action, body=None, method="POST", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=3)
        try:
            connection.request(method, "/api/serial_monitor/" + action,
                               json.dumps(body).encode() if body is not None else None,
                               {"Content-Type": "application/json", **(headers or {})})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def auth(self, **fields):
        return {"clientId": self.actor["clientId"], "token": self.actor["token"],
                "sessionId": self.tool.extra()["sessionId"], **fields}

    def test_session_presets_over_http(self):
        status, reply = self.request("presets/save", self.auth(
            name="HTTP 预设", port="SIMULATED_PORT", baudrate=115200,
            bytesize=8, parity="N", stopbits=1, flow="none", saveLog=True))
        self.assertEqual(status, 200)
        preset_id = reply["preset"]["id"]
        status, reply = self.request("presets/list", self.auth())
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in reply["presets"]], [preset_id])
        status, reply = self.request("presets/delete", self.auth(id=preset_id))
        self.assertEqual(status, 200)
        _, reply = self.request("presets/list", self.auth())
        self.assertEqual(reply["presets"], [])

    def connect(self):
        self.assertEqual(self.request("start", self.auth(config={"port": "SIMULATED_PORT"}))[0], 200)
        wait_for(lambda: self.tool.extra()["connected"])

    def open_sse(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/serial_monitor/events")
        response = connection.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        return response

    def event(self, response, wanted):
        event, data = "", ""
        while True:
            line = response.fp.readline().decode().rstrip("\r\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
            elif not line and event == wanted:
                return json.loads(data)

    def test_generic_routes_cannot_bypass_session_or_writer_guards(self):
        for action in ("start", "stop", "config", "logs/clear", "input"):
            self.assertEqual(self.request(action, {})[0], 401)
        self.connect()
        observer = self.request("clients/join", {"name": "observer"})[1]
        self.assertEqual(self.request("stop", observer)[0], 409)
        self.assertEqual(self.request("config", self.auth(baudrate=9600))[0], 409)
        self.assertTrue(self.tool.extra()["connected"])
        self.assertEqual(self.request("stop", self.auth())[0], 200)
        wait_for(lambda: not self.tool.is_alive())
        self.assertTrue(self.factory.devices[-1].closed)

    def test_cross_origin_and_untrusted_host_are_refused(self):
        for headers in ({"Origin": "http://untrusted.example"}, {"Origin": "null"},
                        {"Host": "untrusted.example"}, {"Host": "[broken"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("clients/join", {}, headers=headers)[0], 403)
                self.assertEqual(self.request("state", method="GET", headers=headers)[0], 403)
        self.assertEqual(self.request("ports", {}, headers={
            "Origin": "http://127.0.0.1:%d" % self.app.port})[0], 200)

    def test_large_json_escaped_script_uses_its_own_body_limit(self):
        content = "# " + '"' * (1150 * 1024) + "\n"
        status, reply = self.request("scripts/save", self.auth(name="large.sh", content=content))
        self.assertEqual(status, 200)
        self.assertEqual(reply["script"]["content"], content)
        # Rejection is based on Content-Length, before reading any body. Sending
        # megabytes while the server closes early races with Windows TCP reset.
        length = len(json.dumps(self.auth(padding=content)).encode())
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=3)
        try:
            connection.putrequest("POST", "/api/serial_monitor/logs/clear")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(length))
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            response.read()
        finally:
            connection.close()
        self.assertFalse(self.factory.calls)

    def test_multiple_sse_observers_and_replay_receive_same_byte_sequence(self):
        self.connect()
        port = self.factory.devices[-1]
        first, second = self.open_sse(), self.open_sse()
        for response in (first, second):
            snap = self.event(response, "snapshot")
            self.assertEqual(snap["extra"]["sessionId"], self.tool.extra()["sessionId"])
            self.assertNotIn(self.actor["token"], json.dumps(snap))
        port.feed(b"board booted\r\n")
        received = [self.event(response, "serial") for response in (first, second)]
        self.assertEqual(received[0], received[1])
        wait_for(lambda: self.tool.stats["rxBytes"] == len(b"board booted\r\n"))
        third = self.open_sse()
        snap = self.event(third, "snapshot")
        self.assertEqual(b"".join(base64.b64decode(frame["data"]) for frame in snap["serialHistory"]),
                         b"board booted\r\n")
        self.assertEqual(len(self.factory.calls), 1)

    def test_static_terminal_assets_and_page_are_served_offline(self):
        for path, expected in (("/serial-monitor", b"serial-monitor.js"),
                               ("/static/vendor/xterm/xterm.js", b"Terminal"),
                               ("/static/vendor/xterm/addon-fit.js", b"FitAddon"),
                               ("/static/vendor/xterm/xterm.css", b"xterm")):
            with self.subTest(path=path):
                connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=3)
                try:
                    connection.request("GET", path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn(expected, response.read())
                finally:
                    connection.close()


if __name__ == "__main__":
    unittest.main()
