"""Small byte-stream device used by backend and browser integration checks."""
import threading
import time


class FakeSerial:
    def __init__(self):
        self.condition = threading.Condition()
        self.received = bytearray()
        self.writes = []
        self.closed = False
        self.read_error = None
        self.write_error = None
        self.partial_write = False
        self.on_write = None

    @property
    def in_waiting(self):
        with self.condition:
            if self.read_error:
                raise self.read_error
            return len(self.received)

    def feed(self, data):
        with self.condition:
            self.received.extend(data)
            self.condition.notify_all()

    def read(self, count):
        with self.condition:
            if not self.received and not self.closed:
                self.condition.wait(0.02)
            if self.read_error:
                raise self.read_error
            out = bytes(self.received[:count])
            del self.received[:count]
            return out

    def write(self, data):
        self.writes.append(bytes(data))
        if self.write_error:
            raise self.write_error
        if self.on_write:
            self.on_write(bytes(data))
        return len(data) - 1 if self.partial_write else len(data)

    def cancel_read(self):
        with self.condition:
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class FakeFactory:
    def __init__(self, device_factory=None):
        self.device_factory = device_factory or FakeSerial
        self.calls = []
        self.devices = []
        self.error = None

    def __call__(self, config):
        self.calls.append(dict(config))
        if self.error:
            raise self.error
        device = self.device_factory()
        self.devices.append(device)
        return device


def wait_for(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Timed out waiting for simulated serial state")


def fake_ports():
    return {"available": True, "message": "", "ports": [
        {"port": "SIMULATED_PORT", "description": "Simulated UART", "hwid": "TEST"}]}
