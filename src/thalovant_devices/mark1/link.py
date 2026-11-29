# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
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

With our firmware (1.5, `firmware/mark1`) the line is faster and nothing is guessed: the faceplate stops
echoing, moves to 19200 baud and answers each command with `ok <characters taken>` when it has done it. A
command with no answer, or the wrong count, is sent again; one given up on has the scene drawn again. A faceplate
that stays silent (it restarted, say) is taken back to 9600, drawn again and moved up once more. The faceplate goes
back to 9600 by itself after 15 quiet seconds, so this program pings it, and puts it back when it stops.

What is sent at a rate the other side is not on arrives as rubbish with no end of line, and sticks to the front of
the next line heard properly. So a question after a change of rate is preceded by an empty line.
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
#: Our firmware's line: how long an answer may take, and how often a quiet line is spoken to (the faceplate gives
#: up on the fast line after 15 seconds).
ACK_TIMEOUT = 0.5
FAST_PING = 4.0
#: How long the faceplate takes to give up on the fast line by itself.
REVERT_SECONDS = 16.0
#: After a move to the fast line failed, the next is not tried before this.
UPGRADE_RETRY = 60.0
#: While the firmware has a fast line and the link is on the slow one, it is tried again this often.
UPGRADE_CHECK = 20.0
#: Two falls from the fast line within this long keep it at the usual rate for as long again.
FLAPPING_SECONDS = 300.0
#: How long a question at the start waits for anything at all.
PROBE_SECONDS = 0.7
#: How long after an empty line the faceplate has dealt with it (and answered whatever rubbish it ended).
CLEAR_SECONDS = 0.15
#: How often `drain` looks whether the queue has been written out.
DRAIN_POLL_SECONDS = 0.01

Opener = Callable[[], Any]


class FaceplateLink:
    """Owns the serial port. Thread-safe: `send` may be called from anywhere."""

    def __init__(self, opener: Opener, events: "queue.Queue[Tuple[str, protocol.Event]]", *,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 allow_fast: bool = False, base_rate: int = protocol.BAUD,
                 ack_timeout: float = ACK_TIMEOUT, probe_seconds: float = PROBE_SECONDS,
                 revert_seconds: float = REVERT_SECONDS) -> None:
        self._opener = opener
        self.events = events
        self._mono = monotonic
        self._sleep = sleep
        self._port: Any = None
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._pending: List[Tuple[Optional[str], str, float]] = []   # (key, line, extra settle)
        self._writing = False                        # the writer is at work: not everything is on the faceplate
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
        # our firmware's faster line
        self.allow_fast = bool(allow_fast)
        self.base_rate = int(base_rate)
        self.ack_timeout = float(ack_timeout)
        self.probe_seconds = float(probe_seconds)
        self.revert_seconds = float(revert_seconds)
        self.fast = False
        #: Commands sent again because no right answer came, and falls back to 9600.
        self.resends = 0
        self.fallbacks = 0
        #: Goes up whenever lines that were sent may not have reached the faceplate: its picture is to be said again.
        self.lost = 0
        self._acks: "queue.Queue[int]" = queue.Queue()
        self._heard = threading.Event()              # any line at all
        self._want_probe = False
        self._want_fast = False
        self._fast_not_before = 0.0
        self._last_write = 0.0
        self._fell_at: Optional[float] = None
        self._upgrade_tried = 0.0
        self._redraw_when_fast = False             # lines may have been lost: draw again once the link is good
        self._stale_input = threading.Event()      # what the reader holds belongs to another rate

    # -- life -----------------------------------------------------------------------------------

    def start(self) -> None:
        self._reader.start()
        self._writer.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        # The writer first: it puts a faceplate on the fast line back before the port closes.
        if self._writer.is_alive() and self._writer is not threading.current_thread():
            self._writer.join(2.0)
        port, self._port = self._port, None
        self._close(port)
        if self._reader.is_alive() and self._reader is not threading.current_thread():
            self._reader.join(2.0)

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
        """Forget lines not yet sent (all, or those starting with `prefix`; the mouth's brightness and speed are not
        part of a picture and stay)."""
        with self._cv:
            kept = [item for item in self._pending
                    if not item[1].startswith(prefix) or item[1].startswith(("mouth.level=", "mouth.speed="))] if prefix else []
            dropped = len(self._pending) - len(kept)
            self._pending = kept
            return dropped

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def drain(self, timeout: float) -> bool:
        """Wait until every line queued so far has been written, and given its time. False when that took more than
        `timeout` seconds, or there is no faceplate to write to."""
        deadline = time.monotonic() + timeout
        while self._connected.is_set() and self._writer.is_alive():
            with self._lock:
                if not (self._pending or self._writing):
                    return True
            if time.monotonic() >= deadline:
                break
            time.sleep(DRAIN_POLL_SECONDS)
        return False

    # -- the writer -------------------------------------------------------------------------------

    def _write_loop(self) -> None:
        try:
            self._write_forever()
            self._leave_fast_line()
        except Exception:  # noqa: BLE001
            log.exception("the writer failed; the link is stopped")
            self._connected.clear()

    def _write_forever(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                while not (self._pending or self._want_probe or self._want_fast or self._stop.is_set()):
                    self._cv.wait(1.0)
                    self._idle_checks()
                if self._stop.is_set():
                    return
                if not self._connected.is_set():
                    # Nothing can be sent until the reader has the port open; keep the lines.
                    self._cv.wait(0.2)
                    continue
                probe, upgrade = self._want_probe, self._want_fast
                self._want_probe = False
                if not probe:
                    self._want_fast = False
                item = None if probe or upgrade else self._pending.pop(0)
                self._writing = True                    # a probe or a change of speed holds the queue up too
            port = self._port
            if port is None:
                self._writing = False
                continue
            try:
                if probe:
                    self._probe(port)
                elif upgrade:
                    self._go_fast(port)
                elif self.fast:
                    self._write_answered(port, item[1])
                else:
                    self._put(port, item[1])
                    self._sleep(protocol.settle_seconds(item[1]) + item[2])
            except Exception as error:  # noqa: BLE001 - serial.SerialException, OSError, a closed socket
                log.warning("write failed (%s): %s", type(error).__name__, error)
                self._drop_port(port)
            finally:
                self._writing = False

    def _put(self, port: Any, line: str) -> None:
        port.write((line + "\n").encode("ascii", errors="replace"))
        self.writes += 1
        self.sent.append(line)
        log.debug("sent %s", line)
        del self.sent[:-200]
        self._last_write = self._mono()

    # -- our firmware's faster line (all from the writer's thread) --------------------------------

    def _answered(self, port: Any, line: str, timeout: Optional[float] = None) -> bool:
        """Send `line` and wait for the faceplate to say it took all of it."""
        while not self._acks.empty():
            self._acks.get_nowait()
        self._put(port, line)
        end = time.monotonic() + (self.ack_timeout if timeout is None else timeout)
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return False
            try:
                if self._acks.get(timeout=left) == len(line):
                    return True
            except queue.Empty:
                return False

    def _clear_line(self, port: Any) -> None:
        """End whatever rubbish waits in the faceplate's line, and let its answer to that go by."""
        port.write(b"\n")
        self._stop.wait(CLEAR_SECONDS)

    def _set_rate(self, port: Any, rate: int) -> None:
        port.baudrate = rate
        self._stale_input.set()
        getattr(port, "reset_input_buffer", lambda: None)()

    def _heard_after(self, port: Any, line: str) -> bool:
        """Send `line` and wait for any line back."""
        self._clear_line(port)
        self._heard.clear()
        self._put(port, line)
        return self._heard.wait(self.probe_seconds)

    def _probe(self, port: Any) -> None:
        """A port just opened. A faceplate left on the fast line (this program was killed, say) is found there."""
        if not self.allow_fast or self._heard_after(port, "system.version"):
            return                                       # it answers at the usual rate, or there is nothing to try
        self._set_rate(port, protocol.FAST_BAUD)
        self._clear_line(port)                           # the question at the usual rate is rubbish to it
        if self._answered(port, "system.ping"):
            self.fast = True
            self._answered(port, "system.version")        # the owner hears which firmware this is
            log.info("the faceplate was still on the fast line")
        else:
            self._set_rate(port, self.base_rate)

    def _go_fast(self, port: Any) -> None:
        if self.fast or not self.allow_fast:
            return
        self._upgrade_tried = self._mono()
        if self._answered(port, "system.echo=0"):
            if self._answered(port, "system.baud=%d" % protocol.FAST_BAUD):
                self._set_rate(port, protocol.FAST_BAUD)
                if self._answered(port, "system.ping"):
                    self.fast = True
                    log.info("the faceplate is on the fast line (%d baud)", protocol.FAST_BAUD)
                    if self._redraw_when_fast:
                        self._redraw_when_fast = False
                        self._say_again()
                    return
            # It may have moved without us hearing: find it again.
            self._fast_not_before = self._mono() + UPGRADE_RETRY
            self._fall_back(port)
            return
        log.warning("the faceplate did not take the fast line; staying at %d baud", self.base_rate)
        self._fast_not_before = self._mono() + UPGRADE_RETRY
        self._redraw_when_fast = True

    def _say_again(self) -> None:
        self.lost += 1
        self.events.put(("redraw", protocol.Event("redraw")))

    def _write_answered(self, port: Any, line: str) -> None:
        if self._answered(port, line):
            return
        self.resends += 1
        if self._answered(port, line):
            # The first try's answer may still be on its way: it must not be taken for the next command's.
            self._stop.wait(CLEAR_SECONDS)
        elif self._answered(port, "system.ping"):
            self._say_again()                                            # that command is lost
        else:
            self._fall_back(port)

    def _fall_back(self, port: Any) -> None:
        """The fast line has gone quiet: back to the usual rate, and draw everything again."""
        self.fallbacks += 1
        self.lost += 1
        now = self._mono()
        if self._fell_at is not None and now - self._fell_at < FLAPPING_SECONDS:
            self._fast_not_before = now + FLAPPING_SECONDS        # twice in a short while: leave it be for a time
        self._fell_at = now
        self.fast = False
        self._redraw_when_fast = False                   # `connect` below draws everything
        self._set_rate(port, self.base_rate)
        self.drop_pending()
        log.warning("the faceplate stopped answering on the fast line; going back to %d baud", self.base_rate)
        if not self._heard_after(port, "system.version"):
            # Still on the fast line and deaf to us, or gone: it gives the line up by itself.
            if self._stop.wait(self.revert_seconds):
                return
        self.drop_pending()
        self.events.put(("connect", protocol.Event("connect")))        # the owner draws everything again

    def _leave_fast_line(self) -> None:
        port = self._port
        if not self.fast or port is None:
            return
        try:
            self._put(port, "system.baud=%d" % self.base_rate)
            getattr(port, "flush", lambda: None)()
            self._sleep(0.1)
            port.baudrate = self.base_rate
            self._clear_line(port) if not self._stop.is_set() else port.write(b"\n")
            self._sleep(0.1)
            self._put(port, "system.echo=1")
            getattr(port, "flush", lambda: None)()
        except Exception as error:  # noqa: BLE001 - it gives the line up by itself soon
            log.debug("could not put the faceplate back on the usual line: %s", error)
        self.fast = False

    def _idle_checks(self) -> None:
        """Called with the lock held while the writer has nothing to do: is the faceplate still there?"""
        if not self._connected.is_set():
            return
        now = self._mono()
        if self.fast:
            if now - self._last_write >= FAST_PING:
                self._pending.append((None, "system.ping", 0.0))
            return
        if (self.allow_fast and protocol.has_fast_link(self.firmware) and now >= self._fast_not_before
                and now - self._upgrade_tried >= UPGRADE_CHECK):
            self._want_fast = True                       # the faceplate went back by itself: up again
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
                self.fast = False
                self._want_probe, self._want_fast = True, False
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
            if self._stale_input.is_set():
                self._stale_input.clear()
                buffer = b""
            lines, buffer = protocol.split_lines(buffer + data)
            if len(buffer) > 1024:
                buffer = b""          # garbage with no end: the Arduino was mid-boot, or the baud rate is wrong
            for text in lines:
                event = self._parser.parse(text)
                if event.kind != protocol.OTHER:
                    self._heard.set()
                if event.kind == protocol.ACK:
                    self._acks.put(int(event.value))
                    continue
                if event.kind in (protocol.BOOT, protocol.VERSION):
                    self.firmware = event.value
                    if event.kind == protocol.BOOT and self.fast:
                        self.fast = False                      # it has restarted: at the usual rate again
                        self._set_rate(port, self.base_rate)
                    if (self.allow_fast and not self.fast and protocol.has_fast_link(event.value)
                            and self._mono() >= self._fast_not_before):
                        with self._cv:
                            self._want_fast = True
                            self._cv.notify_all()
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
