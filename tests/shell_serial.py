"""A real local POSIX shell behind the fake UART; no physical port is used."""
import os
import subprocess
import threading

from tests.fake_serial import FakeSerial


class ShellSerial(FakeSerial):
    def __init__(self, executable):
        super().__init__()
        environment = dict(os.environ)
        # Test input must not invoke unrelated programs from the user's PATH.
        environment["PATH"] = os.path.dirname(executable)
        environment.pop("BASH_ENV", None)
        environment.pop("ENV", None)
        self.shell = subprocess.Popen([executable, "-s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, env=environment,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.reader = threading.Thread(target=self._collect, daemon=True)
        self.reader.start()

    def _collect(self):
        try:
            while True:
                data = self.shell.stdout.read1(4096)
                if not data:
                    return
                self.feed(data.replace(b"\n", b"\r\n"))  # UART terminals normally map LF to CRLF.
        except (OSError, ValueError):
            pass

    def write(self, data):
        count = super().write(data)
        if data != b"\x03":
            self.feed(data + b"\n")  # Simulate line echo: it must not count as an ACK.
            self.shell.stdin.write(data.replace(b"\r", b"\n"))
            self.shell.stdin.flush()
        return count

    def close(self):
        if self.closed:
            return
        super().close()
        if self.shell.poll() is None:
            self.shell.terminate()
            self.shell.wait(timeout=3)
        self.shell.stdin.close()
        self.reader.join(timeout=2)
        self.shell.stdout.close()
