import tempfile
import unittest

import runtime
from tools.http_tunnel import HttpTunnelTool


class HttpTunnelConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = HttpTunnelTool(self.tmp.name, app_port=8765)

    def test_target_is_local_http_port(self):
        cfg = self.tool.sanitize_config({"host": "example.com", "user": "root"})
        self.assertEqual(self.tool.active_target(cfg), {
            "remotePort": 18765, "localHost": "127.0.0.1", "localPort": 8765})

    def test_default_remote_port(self):
        self.assertEqual(self.tool.default_config()["remotePort"], 18765)

    def test_command_forwards_http_port(self):
        cfg = self.tool.sanitize_config({
            "host": "example.com", "user": "root", "remotePort": 20000})
        cmd = self.tool.build_ssh_command(cfg)
        self.assertIn("20000:127.0.0.1:8765", cmd)

    def test_gateway_ports_switches_bind_address(self):
        cfg = self.tool.sanitize_config({
            "host": "example.com", "gatewayPorts": True})
        cmd = self.tool.build_ssh_command(cfg)
        self.assertIn("0.0.0.0:18765:127.0.0.1:8765", cmd)

    def test_remote_port_is_clamped(self):
        cfg = self.tool.sanitize_config({"host": "h", "remotePort": 70000})
        self.assertEqual(cfg["remotePort"], 65535)

    def test_uses_runtime_app_port_when_not_injected(self):
        old = runtime.app_port
        runtime.app_port = 54321
        try:
            tool = HttpTunnelTool(self.tmp.name)
            self.assertEqual(tool.resolve_app_port(), 54321)
        finally:
            runtime.app_port = old

    def test_extra_exposes_local_and_remote(self):
        cfg = self.tool.sanitize_config({"host": "h", "user": "u"})
        self.tool.config = cfg
        extra = self.tool.extra()
        self.assertEqual(extra["localSpec"], "127.0.0.1:8765")
        self.assertEqual(extra["remoteSpec"], "h:18765")
        self.assertEqual(extra["appPort"], 8765)
