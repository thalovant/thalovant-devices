# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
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


class Faceplate15(FakePort):
    """A port with a faceplate behind it that knows its own rate, as firmware/mark1 does.

    What is sent at another rate is not lost, as on the wire: each side hears rubbish with no end of line, which
    sticks to the front of the next line it hears properly.
    """

    def __init__(self, version="1.5.0"):
        super().__init__()
        self.version = version
        self.new = version >= "1.5.0"
        self.baudrate = 9600            # the Pi's side
        self.rate = 9600                # the faceplate's
        self.echo = True
        self.deaf = False
        self.heard = []                 # the lines it took
        self.lose = []                  # commands to lose, once each
        self.miscount = []              # commands to answer with the wrong count, once each
        self.late = []                  # commands whose answer comes only after the next command
        self._line = b""                # the faceplate's unfinished line
        self._owed = []

    def reset_input_buffer(self):
        with self._lock:
            self._rx.clear()

    def say(self, line):
        self.feed((line + "\n").encode() if self.baudrate == self.rate else b"\xf8~\x80")

    def write(self, data):
        super().write(data)
        if self.deaf:
            return len(data)
        if self.baudrate != self.rate:
            self._line += b"~\x80~"
            return len(data)
        self._line += data
        while b"\n" in self._line:
            whole, self._line = self._line.split(b"\n", 1)
            self._take(whole.decode("utf-8", errors="replace"))
        return len(data)

    def _take(self, line):
        if line in self.lose:
            self.lose.remove(line)
            return
        if line:                        # an empty line is answered like any other, and is no command to keep
            self.heard.append(line)
        if self.echo:
            self.say("Command: " + line)
        rate = None
        if self.new and line.startswith("system.echo="):
            self.echo = line.endswith("1")
        elif self.new and line.startswith("system.baud="):
            rate = int(line.split("=")[1])
        elif line == "system.version":
            self.say("Mycroft Mark 1 v" + self.version)
        if self.new and not self.echo:
            count = len(line)
            if line in self.miscount:
                self.miscount.remove(line)
                count -= 1
            owed, self._owed = self._owed, []
            for answer in owed:
                self.say(answer)
            if line in self.late:
                self.late.remove(line)
                self._owed.append("ok %d" % count)
            else:
                self.say("ok %d" % count)
        if rate:
            self.rate = rate

    def restart(self):
        self.rate, self.echo, self.deaf = 9600, True, False
        self._line = b""
        self.say("Mycroft Mark 1 v%s - Connected" % self.version)


def wait_for(predicate, timeout=3.0, interval=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
