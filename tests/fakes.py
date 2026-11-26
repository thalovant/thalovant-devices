import threading
import time


class FakePort:
    """A pyserial-like port we can feed and read: just enough for the link."""

    def __init__(self):
        self._rx = bytearray()
        self._lock = threading.Lock()
        self.written = []
        self.closed = False
        self.fail_read = False
        self.fail_write = False

    def feed(self, data: bytes) -> None:
        with self._lock:
            self._rx += data

    @property
    def in_waiting(self) -> int:
        with self._lock:
            return len(self._rx)

    def read(self, n: int = 1) -> bytes:
        deadline = time.monotonic() + 0.02
        while True:
            if self.fail_read:
                raise OSError("device disappeared")
            if self.closed:
                raise OSError("closed")
            with self._lock:
                if self._rx:
                    out = bytes(self._rx[:n])
                    del self._rx[:n]
                    return out
            if time.monotonic() >= deadline:
                return b""
            time.sleep(0.002)

    def write(self, data: bytes) -> int:
        if self.fail_write or self.closed:
            raise OSError("cannot write")
        self.written.append(data.decode())
        return len(data)

    def close(self) -> None:
        self.closed = True


def wait_for(predicate, timeout=3.0, interval=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
