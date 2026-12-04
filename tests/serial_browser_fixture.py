"""Isolated HTTP fixture for the optional headless browser smoke test.

Only this test entry point exposes /__test__ routes. It never opens a COM port.
"""
import base64
import json
import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

import server
from tests.fake_serial import FakeFactory, fake_ports
from tests.shell_serial import ShellSerial
from tools.serial_manager import SerialMonitorManager


def main():
    finished = threading.Event()
    shell_path = os.environ.get("SERIAL_TEST_SHELL")
    factory = FakeFactory((lambda: ShellSerial(shell_path)) if shell_path else None)
    script_directory = ""

    def open_port(config):
        if config["port"] == "BUSY_PORT":
            raise PermissionError("simulated port busy")
        port = factory(config)
        if not shell_path:
            port.on_write = lambda data: port.feed(data + b"\r\nboard# ")
        port.feed("Simulated board ready\r\n中文终端\r\nboard# ".encode())
        return port

    class FixtureHandler(server.Handler):
        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                pass  # Offline/reload tests deliberately abort HTTP connections.

        def do_POST(self):
            path = urlparse(self.path).path
            if not path.startswith("/__test__/"):
                return super().do_POST()
            raw = self._read_body()
            data = json.loads(raw or b"{}")
            if path == "/__test__/feed":
                tool.resolve_channel(data.get("channelId"))._port.feed(base64.b64decode(data["data"]))
            elif path == "/__test__/unplug":
                port = tool.resolve_channel(data.get("channelId"))._port
                port.read_error = OSError("simulated USB unplug")
                port.cancel_read()
            elif path == "/__test__/shutdown":
                finished.set()
            elif path == "/__test__/state-event":
                tool.resolve_channel(data.get("channelId"))._broadcast("state", data["state"])
            elif path != "/__test__/state":
                return self._send_json({"ok": False}, 404)
            self._send_json({"ok": True, "opens": len(factory.calls), "scriptDirectory": script_directory,
                             "writes": [[base64.b64encode(data).decode() for data in port.writes]
                                        for port in factory.devices],
                             "closed": [port.closed for port in factory.devices]})

    with tempfile.TemporaryDirectory(prefix="ats-serial-browser-") as directory:
        script_directory = Path(directory).as_posix()
        if os.name == "nt":
            script_directory = "/" + script_directory[0].lower() + script_directory[2:]
        tool = SerialMonitorManager(directory, open_port, fake_ports, str(Path(directory) / "logs"))
        registry = server.Registry(directory, [])
        registry.tools, registry.order = {tool.id: tool}, [tool.id]
        server.registry = registry
        server.connection.reload(directory)
        app = server.AppServer()
        app.httpd.RequestHandlerClass = FixtureHandler
        app.start()
        print(json.dumps({"url": app.url}), flush=True)
        try:
            finished.wait()
        finally:
            app.stop()


if __name__ == "__main__":
    main()
