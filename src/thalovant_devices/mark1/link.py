"""The serial line to the faceplate: one reader, one writer, and a way back from every failure.

What makes a Mark 1 faceplate hard to keep working is not the protocol, it is that the Arduino
resets: on a brown-out of the 5 V rail, when somebody picks the unit up, and (on a board whose
DTR is wired to it) when the port is opened. After a reset it knows nothing, not the eye colour, not the brightness, not what the mouth
was showing. So this link tells its owner (`on_connect`) every time the faceplate has just
started, whether the cause was this program or not, and the owner draws the scene again.

It also keeps the writer from doing what a naive one does: send lines faster than the Arduino
can hear them. Each line waits `protocol.settle_seconds` after it. A line sent with a `key`
replaces an earlier line with the same key that has not gone yet, so a flood of mouth shapes or
brightness steps costs the wire only the latest.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import protocol

log = logging.getLogger("thalovant.devices.mark1.link")

#: Pending lines beyond this are dropped oldest-first: a faceplate that has stopped listening must not
#: grow a queue without end.
MAX_PENDING = 64
RECONNECT_DELAYS = (1.0, 2.0, 4.0, 8.0, 15.0)
#: Ask the faceplate for its version when it has been silent this long, to see whether it is there.
PING_AFTER = 30.0
#: Silent this long after a ping: the faceplate has stopped answering.
SILENT_AFTER = 75.0
#: The least time between two reports of a silent faceplate.
SILENT_REPORT_EVERY = 300.0
#: A port that stayed open this long was working, whatever it said.
STABLE_AFTER = 10.0
#: The longest a write may block: a faceplate that has stopped listening must not hold the writer.
WRITE_TIMEOUT = 2.0

Opener = Callable[[], Any]


class FaceplateLink:
    """Owns the serial port. Thread-safe: `send` may be called from anywhere."""

    def __init__(self, opener: Opener, events: "queue.Queue[Tuple[str, protocol.Event]]", *,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._opener = opener
        self.events = events
        self._mono = monotonic
        self._sleep = sleep
        self._port: Any = None
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._pending: List[Tuple[Optional[str], str, float]] = []   # (key, line, extra settle)
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._parser = protocol.LineParser()
        self._reader = threading.Thread(target=self._read_loop, name="mark1-reader", daemon=True)
        self._writer = threading.Thread(target=self._write_loop, name="mark1-writer", daemon=True)
        self.last_rx = monotonic()
        self._last_ping = 0.0
        self._last_silent_report = -SILENT_REPORT_EVERY
        self.firmware: Optional[str] = None
        #: Every line written, newest last (bounded; diagnostics and tests).
        self.sent: List[str] = []
        self.writes = 0
        self.reconnects = 0

    # -- life -----------------------------------------------------------------------------------

    def start(self) -> None:
        self._reader.start()
        self._writer.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        port, self._port = self._port, None
        self._close(port)
        for thread in (self._reader, self._writer):
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(2.0)

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    # -- what the owner says ---------------------------------------------------------------------

    def send(self, line: str, *, key: Optional[str] = None, extra: float = 0.0) -> None:
        """Queue one line. With a `key`, it replaces a line queued earlier under the same key."""
        if "\n" in line or "\r" in line:
            raise ValueError("a line is one command")
        if len(line) > protocol.MAX_LINE:
            raise ValueError("a line of %d characters is more than the faceplate hears whole" % len(line))
        with self._cv:
            if key is not None:
                self._pending = [item for item in self._pending if item[0] != key]
            self._pending.append((key, line, extra))
            del self._pending[:-MAX_PENDING]
            self._cv.notify()

    def drop_pending(self, prefix: str = "") -> int:
        """Forget lines not yet sent (all, or those starting with `prefix`)."""
        with self._cv:
            kept = [item for item in self._pending if not item[1].startswith(prefix)] if prefix else []
            dropped = len(self._pending) - len(kept)
            self._pending = kept
            return dropped

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    # -- the writer -------------------------------------------------------------------------------

    def _write_loop(self) -> None:
        try:
            self._write_forever()
        except Exception:  # noqa: BLE001
            log.exception("the writer failed; the link is stopped")
            self._connected.clear()

    def _write_forever(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                while not self._pending and not self._stop.is_set():
                    self._cv.wait(1.0)
                    self._idle_checks()
                if self._stop.is_set():
                    return
                if not self._connected.is_set():
                    # Nothing can be sent until the reader has the port open; keep the lines.
                    self._cv.wait(0.2)
                    continue
                _key, line, extra = self._pending.pop(0)
            port = self._port
            if port is None:
                continue
            try:
                port.write((line + "\n").encode("ascii", errors="replace"))
                self.writes += 1
                self.sent.append(line)
                log.debug("sent %s", line)
                del self.sent[:-200]
            except Exception as error:  # noqa: BLE001 - serial.SerialException, OSError, a closed socket
                log.warning("write failed (%s): %s", type(error).__name__, error)
                self._drop_port(port)
                continue
            self._sleep(protocol.settle_seconds(line) + extra)

    def _idle_checks(self) -> None:
        """Called with the lock held while the writer has nothing to do: is the faceplate still there?"""
        if not self._connected.is_set():
            return
        now = self._mono()
        quiet = now - self.last_rx
        if quiet > PING_AFTER and now - self._last_ping > PING_AFTER:
            self._last_ping = now
            self._pending.append((None, "system.version", 0.0))
        if quiet > SILENT_AFTER and now - self._last_silent_report >= SILENT_REPORT_EVERY:
            self._last_silent_report = now
            self.events.put(("silent", protocol.Event("silent", "%d" % quiet)))

    # -- the reader -------------------------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            self._read_forever()
        except Exception:  # noqa: BLE001 - a bug must not leave the faceplate silently dead
            log.exception("the reader failed; the link is stopped")
            self._connected.clear()

    def _read_forever(self) -> None:
        # `attempt` counts failures in a row, and goes back to nothing only when the port has *worked*: bytes
        # came in, or it stayed open a while. A port that opens and then fails every read must not be reopened,
        # and the faceplate redrawn, five times a second.
        attempt = 0
        opened_at = 0.0
        buffer = b""
        while not self._stop.is_set():
            if self._port is None:
                if attempt:
                    delay = RECONNECT_DELAYS[min(attempt - 1, len(RECONNECT_DELAYS) - 1)]
                    if self._stop.wait(delay):
                        return
                try:
                    port = self._opener()
                except Exception as error:  # noqa: BLE001
                    if attempt % 10 == 0:
                        log.warning("cannot open the faceplate's serial port (%s); trying again", error)
                    attempt += 1
                    continue
                if self._stop.is_set():
                    self._close(port)
                    return
                opened_at = self._mono()
                buffer = b""
                self._parser = protocol.LineParser()
                self.last_rx = self._mono()
                self._last_ping = self.last_rx
                self._port = port
                self.reconnects += 1
                self.drop_pending()          # whatever was waiting was for a faceplate that has since forgotten it
                self._connected.set()
                log.info("the faceplate's serial port is open")
                self.events.put(("connect", protocol.Event("connect")))
                with self._cv:
                    self._cv.notify_all()
            port = self._port
            try:
                # One byte, waiting up to the port's timeout; then whatever else has arrived. (Asking for
                # 256 would hold every line back until the timeout ran out.)
                data = port.read(1)
                if data:
                    waiting = getattr(port, "in_waiting", 0) or 0
                    if waiting:
                        data += port.read(min(waiting, 1024))
            except Exception as error:  # noqa: BLE001
                if self._stop.is_set():
                    return                    # `stop` closed the port under this read: nothing failed
                log.warning("read failed (%s): %s", type(error).__name__, error)
                if self._mono() - opened_at < STABLE_AFTER:
                    attempt += 1
                else:
                    attempt = 0
                self._drop_port(port)
                continue
            if not data:
                continue
            attempt = 0
            self.last_rx = self._mono()
            lines, buffer = protocol.split_lines(buffer + data)
            if len(buffer) > 1024:
                buffer = b""          # garbage with no end: the Arduino was mid-boot, or the baud rate is wrong
            for text in lines:
                event = self._parser.parse(text)
                if event.kind == protocol.BOOT:
                    self.firmware = event.value
                elif event.kind == protocol.VERSION:
                    self.firmware = event.value
                if event.kind not in (protocol.ECHO, protocol.OTHER):
                    self.events.put((event.kind, event))
                    if event.kind == protocol.BOOT:
                        log.info("the faceplate started (firmware %s)", event.value)

    def _drop_port(self, port: Any) -> None:
        with self._cv:
            if self._port is port:
                self._port = None
                self._connected.clear()
                self.events.put(("disconnect", protocol.Event("disconnect")))
        self._close(port)
        self._stop.wait(0.2)

    @staticmethod
    def _close(port: Any) -> None:
        try:
            if port is not None:
                port.close()
        except Exception:  # noqa: BLE001
            pass


def open_serial(url: str, rate: int, timeout: float = 0.5) -> Any:
    """The faceplate's port: a device node, or any pyserial URL (`socket://127.0.0.1:5555` for the
    virtual faceplate). A short read timeout keeps the reader checking for a stop."""
    import serial  # imported late: a Pi without the faceplate has no use for it

    return serial.serial_for_url(url, baudrate=rate, timeout=timeout, write_timeout=WRITE_TIMEOUT)
