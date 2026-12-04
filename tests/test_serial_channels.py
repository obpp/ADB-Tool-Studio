import base64
import http.client
import importlib.util
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import server
from tests.fake_serial import FakeFactory, fake_ports, wait_for
from tools.serial_manager import SerialMonitorManager


class SerialChannelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.factory = FakeFactory()
        self.manager = SerialMonitorManager(self.temp.name, self.factory, fake_ports,
                                            str(Path(self.temp.name) / "logs"))
        registry = server.Registry(self.temp.name, [])
        registry.tools, registry.order = {self.manager.id: self.manager}, [self.manager.id]
        registry_patch = patch.object(server, "registry", registry)
        registry_patch.start()
        self.addCleanup(registry_patch.stop)
        config = server.connection.Connection(self.temp.name)
        config.save({"mode": "serial"})
        config_patch = patch.multiple(server.connection, _connection=config, _monitor=None)
        config_patch.start()
        self.addCleanup(config_patch.stop)
        self.app = server.AppServer().start()
        self.addCleanup(self.app.stop)

    def request(self, action, body=None, channel=None, method="POST"):
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=5)
        try:
            route = "/api/serial_monitor/" + action
            if channel:
                route += "?" + urlencode({"channelId": channel})
            connection.request(method, route, None if body is None else json.dumps(body),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def create(self):
        status, reply = self.request("channels/create", {})
        self.assertEqual(status, 200)
        return reply["channelId"]

    def join(self, channel="default"):
        status, reply = self.request("clients/join", {"name": "tester"}, channel)
        self.assertEqual(status, 200)
        return {"channelId": channel, "clientId": reply["clientId"], "token": reply["token"],
                "sessionId": reply["state"]["extra"]["sessionId"]}

    def connect(self, actor, port):
        status, reply = self.request("start", {**actor, "config": {"port": port}})
        self.assertEqual(status, 200, reply)
        channel = self.manager.resolve_channel(actor["channelId"])
        wait_for(lambda: channel.extra()["connected"])
        actor["sessionId"] = channel.extra()["sessionId"]
        return channel

    def test_two_ports_have_independent_output_input_and_logs(self):
        first, second = self.join(), self.join(self.create())
        a = self.connect(first, "PORT_A")
        b = self.connect(second, "PORT_B")
        self.factory.devices[0].feed(b"only-A\n")
        self.factory.devices[1].feed(b"only-B\n")
        wait_for(lambda: a.extra()["lastSeq"] and b.extra()["lastSeq"])
        for actor, expected, excluded in ((first, b"only-A", b"only-B"), (second, b"only-B", b"only-A")):
            _, reply = self.request("output", {**actor, "after": 0})
            output = b"".join(base64.b64decode(frame["data"]) for frame in reply["frames"])
            self.assertIn(expected, output)
            self.assertNotIn(excluded, output)
        status, _ = self.request("input", {**second, "data": base64.b64encode(b"root\r").decode(), "writeId": "one"})
        self.assertEqual(status, 200)
        self.assertEqual(self.factory.devices[0].writes, [])
        self.assertEqual(self.factory.devices[1].writes, [b"root\r"])
        self.assertNotEqual(a.extra()["logPath"], b.extra()["logPath"])

    def test_same_port_is_not_opened_twice(self):
        a, b = self.join(), self.join(self.create())
        self.connect(a, "SAME_PORT")
        status, reply = self.request("start", {**b, "config": {"port": "SAME_PORT"}})
        self.assertEqual(status, 409)
        self.assertFalse(reply["ok"])
        self.assertEqual(len(self.factory.calls), 1)

    def test_concurrent_starts_of_same_port_open_once(self):
        actors = [self.join(), self.join(self.create())]
        gate, results = threading.Barrier(2), []
        def start(actor):
            gate.wait(3)
            results.append(self.request("start", {**actor, "config": {"port": "RACE_PORT"}})[0])
        callers = [threading.Thread(target=start, args=(actor,)) for actor in actors]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(5)
        self.assertEqual(sorted(results), [200, 409])
        wait_for(lambda: len(self.factory.calls) == 1)

    def test_wrong_channel_credentials_are_refused(self):
        actor, other = self.join(), self.create()
        status, _ = self.request("input", {**actor, "channelId": other,
                                           "data": "cm9vdA0=", "writeId": "wrong"})
        self.assertEqual(status, 401)
        self.assertEqual(self.factory.calls, [])

    def test_expired_legacy_identity_is_asked_to_rejoin(self):
        status, reply = self.request("clients/heartbeat", {"clientId": "expired-client", "token": "x" * 32})
        self.assertEqual(status, 401)
        self.assertTrue(reply["needsJoin"])

    def test_close_one_channel_preserves_other_connection(self):
        a, b = self.join(), self.join(self.create())
        first = self.connect(a, "PORT_A")
        second = self.connect(b, "PORT_B")
        self.assertEqual(self.request("channels/close", a)[0], 409)
        self.assertEqual(self.request("stop", a)[0], 200)
        wait_for(lambda: not first.is_alive())
        self.assertEqual(self.request("channels/close", a)[0], 200)
        self.assertTrue(self.factory.devices[0].closed)
        self.assertFalse(self.factory.devices[1].closed)
        self.assertTrue(second.extra()["connected"])

    def test_get_state_and_sse_are_scoped_to_channel(self):
        other = self.create()
        status, state = self.request("state", channel=other, method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(state["extra"]["channelId"], other)
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=3)
        try:
            connection.request("GET", "/api/serial_monitor/events?" + urlencode({"channelId": other}))
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            while True:
                line = response.fp.readline()
                if line.startswith(b"data: "):
                    self.assertEqual(json.loads(line[6:])["extra"]["channelId"], other)
                    break
            response.close()
        finally:
            connection.close()

    def test_last_closed_tab_is_replaced_with_a_fresh_identity(self):
        actor = self.join()
        status, reply = self.request("channels/close", actor)
        self.assertEqual(status, 200)
        replacement = reply["channels"][0]["channelId"]
        self.assertNotEqual(replacement, "default")
        self.assertEqual(self.request("clients/heartbeat", actor)[0], 404)
        next_actor = self.join(replacement)
        self.assertNotEqual(next_actor["clientId"], actor["clientId"])

    def test_tabs_persist_and_macros_are_shared(self):
        other = self.create()
        a, b = self.manager.resolve_channel(), self.manager.resolve_channel(other)
        self.assertIs(a.macros, b.macros)
        a.macros.api("macros/save", {"name": "root", "content": "root", "ending": "none"})
        self.assertEqual(b.macros.listing()["macros"][0]["content"], "root")
        restored = SerialMonitorManager(self.temp.name, self.factory, fake_ports)
        self.addCleanup(restored.cleanup)
        self.assertEqual([item["channelId"] for item in restored.channels()["channels"]], ["default", other])
        self.assertFalse(restored.is_alive())

    def test_ai_must_select_channel_and_writes_only_to_selected_board(self):
        filename = Path(__file__).parents[1] / "ai-skills/adb-tools-serial/scripts/serial_client.py"
        spec = importlib.util.spec_from_file_location("serial_channel_client", filename)
        skill = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(skill)
        self.connect(self.join(), "PORT_A")
        other = self.create()
        with self.assertRaises(skill.BridgeError):
            skill.Bridge(self.app.url).join("ambiguous")
        client = skill.Bridge(self.app.url, session_file=str(Path(self.temp.name) / "ai.json"), channel_id=other)
        client.join("AI")
        reply = client.post("start", {"config": {"port": "PORT_B"}})
        client.sync(reply["state"])
        wait_for(lambda: self.manager.resolve_channel(other).extra()["connected"])
        client.send(b"uname\r")
        self.assertEqual(self.factory.devices[0].writes, [])
        self.assertEqual(self.factory.devices[1].writes, [b"uname\r"])

    def test_all_stop_closes_every_port(self):
        a, b = self.join(), self.join(self.create())
        self.connect(a, "PORT_A")
        self.connect(b, "PORT_B")
        self.manager.stop()
        wait_for(lambda: not self.manager.is_alive())
        self.assertTrue(all(port.closed for port in self.factory.devices))

    def test_large_uploaded_script_uses_selected_channel_body_limit_and_requires_its_owner(self):
        first, second = self.join(), self.join(self.create())
        self.connect(first, "PORT_A")
        target = self.connect(second, "PORT_B")
        request = {**second, "source": "upload", "name": "large.sh", "requestId": "large-script",
                   "data": base64.b64encode(b"#" * 1700000 + b"\n").decode()}
        status, reply = self.request("files/run", {**request, "channelId": first["channelId"]})
        self.assertEqual(status, 401)
        self.assertEqual(self.factory.devices[0].writes, [])
        status, reply = self.request("files/run", request)
        self.assertEqual(status, 200, reply)
        wait_for(lambda: bool(self.factory.devices[1].writes))
        self.assertEqual(self.factory.devices[0].writes, [])
        self.assertEqual(reply["state"]["extra"]["channelId"], second["channelId"])
        self.assertEqual(self.request("files/cancel", {**second, "jobId": target.transfer.snapshot()["id"]})[0], 200)
        wait_for(lambda: not target.transfer.snapshot()["active"])
