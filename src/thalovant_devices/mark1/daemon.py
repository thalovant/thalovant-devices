# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The Mark 1 faceplate daemon: serial link, director, and a small socket for tools.

    thalovant-devices run mark1

reads the satellite's state file, drives the faceplate, and sends the knob and the button to the
satellite's control port. `thalovant-devices mark1 text|time|demo|raw|status` talk to the running
daemon over `/run/thalovant-devices/mark1.sock` (owner only), because the daemon holds the serial
port and a second process must never open it.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import socket
import socketserver
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .. import config as configuration
from ..mute import KEEP_DIR, MicMute, satellite_instance
from ..control import Actions, ControlClient
from ..files import SHOWS, SHOWS_EVERY, remove_shows, write_shows
from ..runtime import Stopper, nothing_to_do, run_loop, setup_logging
from ..state import StateReader
from . import protocol, speechsync
from .director import Director, System
from .link import FaceplateLink, open_serial

log = logging.getLogger("thalovant.devices.mark1")

SOCKET_PATH = "/run/thalovant-devices/mark1.sock"
#: Where this daemon says what the faceplate can show (the unit's second RuntimeDirectory).
SHOWS_PATH = "/run/thalovant-mark1/shows.json"
LEVEL_FILE = "/var/lib/thalovant-devices/mark1.json"
#: At least this long between two hardware resets of the Arduino.
RESET_EVERY = 300.0
TICK_SECONDS = 0.05
#: How long the knob has been held when our firmware reports it (`MUTE_HOLD_TIME` in the firmware).
KNOB_HOLD_SECONDS = 3.0
#: How long an unmute waits for the face that stops saying muted to be on the wire. A faceplate that takes longer, or
#: is not there, does not keep the microphone from being opened.
DRAIN_SECONDS = 1.0
#: While it speaks: the mouth is only as close to the sound as the loop is quick.
SPEAKING_TICK_SECONDS = 0.02


def port_present(url: str) -> bool:
    """A device node must exist; a pyserial URL (socket://, loop://) is taken as present."""
    return "://" in url or os.path.exists(url)


def device_of(port: Any) -> str:
    """The device an open port really is, whatever name it was opened by; "" when it cannot be told."""
    try:
        return os.readlink("/proc/self/fd/%d" % port.fileno())
    except Exception:  # noqa: BLE001 - a URL port without a file number, or one already closed
        return ""


def load_level(path: Path) -> Optional[int]:
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("level")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def save_level(path: Path, level: int) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"level": int(level)}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as error:
        log.warning("could not keep the brightness (%s)", error)


def reset_arduino(gpio: int) -> None:
    """Pull the Arduino's reset line low for a moment (the line avrdude uses to flash it)."""
    from gpiozero import OutputDevice  # imported late: only a configured reset needs it

    line = OutputDevice(gpio, active_high=True, initial_value=True)
    try:
        line.off()
        time.sleep(0.1)
        line.on()
    finally:
        line.close()


def _owner(state_path: Any) -> Optional[int]:
    """The account the satellite runs as: whoever owns its state file."""
    try:
        return os.stat(state_path() if callable(state_path) else state_path).st_uid
    except (OSError, TypeError):
        return None


class Mark1Service:
    def __init__(self, cfg: Any, state_path: Any, control_path: Any, *,
                 opener: Optional[Callable[[], Any]] = None, system: Optional[System] = None,
                 socket_path: Optional[str] = SOCKET_PATH, level_path: Path = Path(LEVEL_FILE),
                 mute: Optional[MicMute] = None, shows_path: Optional[str] = None) -> None:
        self.cfg = cfg
        self.reader = StateReader(state_path)
        self.actions = Actions(ControlClient(control_path))
        self.events: "queue.Queue" = queue.Queue()
        self.commands: "queue.Queue" = queue.Queue()
        opener = opener or (lambda: open_serial(cfg.port, cfg.rate))
        #: The device the faceplate's port turned out to be, once it is open.
        self._device = ""
        self.link = FaceplateLink(lambda: self._open_port(opener), self.events, base_rate=cfg.rate,
                                  allow_fast=cfg.fast_link and cfg.rate == protocol.BAUD)
        first_state_path = Path(state_path() if callable(state_path) else state_path)
        sync_path = Path(cfg.speech.sync_file) if cfg.speech.sync_file else speechsync.default_path(first_state_path.parent)
        self.director = Director(cfg, self.link, self.actions,
                                 sync=speechsync.SpeechSync(sync_path, lead=cfg.speech.lead_ms / 1000.0), system=system,
                                 load_level=lambda: load_level(level_path),
                                 save_level=lambda level: save_level(level_path, level),
                                 trusted=lambda: configuration.is_local_serial(self._device))
        #: The microphone's mute: asked by `mark1 mute`, or by a firmware that reports a held knob.
        self.mute = mute if mute is not None else MicMute(lambda: _owner(state_path), Path(KEEP_DIR) / "mute-mark1",
                                                          tell=self.actions.mic,
                                                          satellite=lambda: satellite_instance(control_path),
                                                          lift=self.actions.lift_mic)
        self.mute.opening = self._show_opening
        self.mute.drawn(False)                      # there is a face, and it has not said muted yet
        #: What this tick is drawing from.
        self._frame: Optional[tuple] = None
        #: `link.lost` as of the last tick.
        self._lost = 0
        self.director.weather._ask = self.actions.ask_quietly
        self.director.schedule.fetch = self.actions.alarms
        #: Where to say what the face can show, once it has been drawn on; None: nowhere.
        self.shows_path = shows_path
        self._said_at: Optional[float] = None
        self._said: tuple = ()
        #: The face has been drawn on and its port has not gone since.
        self._face = False
        self._socket_path = socket_path
        self._server: Optional[socketserver.BaseServer] = None
        self._last_reset = -RESET_EVERY

    def _open_port(self, opener: Callable[[], Any]) -> Any:
        """The faceplate's menu reboots, shuts down, opens ssh and runs commands only where the port is a serial port of
        this computer: over the network or a pseudo-terminal, whatever answers first is taken for the faceplate."""
        self._device = ""
        port = opener()
        self._device = device_of(port)
        if not configuration.is_local_serial(self._device):
            log.info("the faceplate's port is not a serial port of this computer: its menu's reboot, shutdown, ssh and "
                     "commands are ignored")
        return port

    # -- the loop --------------------------------------------------------------------------------

    def _show_opening(self) -> None:
        """An unmute asked for here (the knob, `mark1 mute`) is carried out within a tick: the face stops saying muted
        before the microphone is opened, not after."""
        if self._frame is None:
            return
        self.director.mic_muted = self.director.mic_open = False
        self.mute.drawn(False)
        deadline = time.monotonic() + DRAIN_SECONDS
        while True:
            lost = self.link.lost
            self.director.tick(*self._frame)
            if not self.director.drew:
                self.director.blank()               # it cannot be drawn on just now, and may still look muted
            left = deadline - time.monotonic()
            if not self.link.drain(max(0.0, left)) or self.link.lost == lost or left <= 0:
                return
            # A line was lost on the way, perhaps the one that ends "muted": drawn again before the microphone opens.
            self.director.handle("redraw", protocol.Event("redraw"), self._frame[1])

    def tick(self, snap: Any, now: float) -> None:
        self._frame = (snap, now)
        # Before anything this tick does: a held knob or a press is judged with it.
        self.mute.remote(snap.mic_remote, snap.mic_remote_id)
        self.mute.chiming(snap.mic_opening is not None)
        self.director.mic_remote = snap.mic_remote
        if self.director.rings(snap):
            # Before anything this tick does: an unmute asked in it may draw this frame, alarm and all.
            self.mute.drawn(False)
            self.mute.alarm()
        if self.link.lost != self._lost:
            # What was on show may not have arrived: "muted" counts again from the redraw.
            self._lost = self.link.lost
            self.mute.drawn(False)
        while True:
            try:
                kind, event = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "silent":
                self._silent(now)
            if kind == protocol.MUTE and self.cfg.buttons.enabled:
                self.mute.toggle(event.at - KNOB_HOLD_SECONDS)
            self.director.handle(kind, event, now)
        while True:
            try:
                command, reply, deadline = self.commands.get_nowait()
            except queue.Empty:
                break
            if now > deadline:
                continue                    # the tool gave up waiting; it is not told "ok" about something done late
            try:
                reply.put(self._command(command, now))
            except Exception as error:  # noqa: BLE001 - a tool's odd request must not cost the faceplate a tick
                reply.put({"ok": False, "error": "%s: %s" % (type(error).__name__, error)})
        self.mute.keep()
        self.director.mic_muted, self.director.mic_open = self.mute.shown()
        self.director.tick(snap, now)
        self.mute.drawn(self.director.shows_mute)
        self._say_shows(now)

    def _say_shows(self, now: float) -> None:
        """The satellite is told what the face can show (nothing while there is none to draw on) and whether the
        board's own mute is wanted, which it must hear whatever becomes of the faceplate. Again every few seconds."""
        if self.shows_path is None:
            return
        if self.director.drew:
            self._face = True
        elif not self.link.connected:
            self._face = False
        said = (self._face, bool(self.mute.muted))
        if said == self._said and self._said_at is not None and now - self._said_at < SHOWS_EVERY:
            return
        self._said_at = now
        if write_shows(self.shows_path, mute=said[1], shows=SHOWS if said[0] else ()):
            self._said = said

    def interval(self) -> float:
        return SPEAKING_TICK_SECONDS if self.director.speaking else TICK_SECONDS

    def run(self) -> None:
        stopper = Stopper()
        stopper.install()
        self.link.start()
        self._serve()
        try:
            run_loop(self.reader, self.tick, interval=self.interval, stopper=stopper)
        finally:
            # An alarm's label, a clock or a flashing eye must not stay on a face nobody is driving.
            self.director.farewell(going_down=self.director.system.going_down())
            time.sleep(0.3)
            self.link.stop()
            self.actions.close()
            self._unserve()
            if self.shows_path is not None:
                remove_shows(self.shows_path)

    def _silent(self, now: float) -> None:
        gpio = self.cfg.reset_gpio
        if gpio is None:
            log.warning("the faceplate has stopped answering (set mark1.reset_gpio to let this daemon reset it)")
            return
        if now - self._last_reset < RESET_EVERY:
            return
        self._last_reset = now
        log.warning("the faceplate has stopped answering: resetting it on GPIO %d", gpio)
        try:
            reset_arduino(int(gpio))
        except Exception as error:  # noqa: BLE001 - no gpiozero, no permission
            log.error("could not reset the faceplate: %s", error)

    # -- what tools may ask ------------------------------------------------------------------------

    def _command(self, command: Dict[str, Any], now: float) -> Dict[str, Any]:
        name = command.get("cmd")
        d = self.director
        if name == "status":
            muted, may_be_open = self.mute.shown()
            return {"ok": True, **d.status(), "muted": muted, "mic_may_be_open": may_be_open,
                    "muted_from_dashboard": self.mute.remote_muted,
                    "writes": self.link.writes, "reconnects": self.link.reconnects,
                    "resends": self.link.resends, "fallbacks": self.link.fallbacks}
        if name == "text":
            ok = d.offer_text(str(command.get("text", "")), source="tool", now=now, repeat=1)
            return {"ok": ok}
        if name == "time":
            seconds = command.get("seconds")
            if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                        or not 0 < seconds <= 3600):
                return {"ok": False, "error": "seconds is a number from 0 to 3600"}
            d.show_time(float(seconds) if seconds is not None else None, now)
            return {"ok": True}
        if name == "demo":
            d.demo(now)
            return {"ok": True}
        if name == "mute":
            wanted = command.get("value", "toggle")
            if wanted not in ("on", "off", "toggle"):
                return {"ok": False, "error": "mute is on, off or toggle"}
            done = self.mute.toggle() if wanted == "toggle" else self.mute.set(wanted == "on")
            if done:
                asked = {"dashboard_mute": "asked"} if self.mute.remote_muted and self.mute.lifting else {}
                return {"ok": True, "muted": self.mute.muted, **asked}
            return {"ok": False, "error": "PipeWire did not take it" + (
                ": the microphone may be open" if self.mute.muted else "")}
        if name == "raw":
            line = command.get("line")
            if not isinstance(line, str) or not line or "\n" in line or "\r" in line or len(line) > protocol.MAX_LINE:
                return {"ok": False, "error": "a raw line is one command of up to %d characters" % protocol.MAX_LINE}
            self.link.send(line)
            return {"ok": True}
        return {"ok": False, "error": "unknown command"}

    def _serve(self) -> None:
        if not self._socket_path:
            return
        service = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = 10.0                  # an idle client does not hold a thread for ever

            def handle(self) -> None:
                try:
                    line = self.rfile.readline(65536)
                    command = json.loads(line) if line else {}
                    if not isinstance(command, dict):
                        raise ValueError("not an object")
                except (ValueError, OSError):
                    self.wfile.write(b'{"ok": false, "error": "not JSON"}\n')
                    return
                reply: "queue.Queue" = queue.Queue(maxsize=1)
                service.commands.put((command, reply, time.monotonic() + 5.0))
                try:
                    answer = reply.get(timeout=5.0)
                except queue.Empty:
                    answer = {"ok": False, "error": "the daemon did not answer"}
                self.wfile.write((json.dumps(answer) + "\n").encode())

        path = self._socket_path
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            if os.path.exists(path):
                os.unlink(path)
            old = os.umask(0o177)
            try:
                self._server = socketserver.ThreadingUnixStreamServer(path, Handler)
            finally:
                os.umask(old)
        except OSError as error:
            log.warning("no control socket (%s)", error)
            return
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="mark1-socket", daemon=True).start()

    def _unserve(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._socket_path:
            try:
                os.unlink(self._socket_path)
            except OSError:
                pass


def ask(command: Dict[str, Any], path: str = SOCKET_PATH, timeout: float = 8.0) -> Dict[str, Any]:
    """What `thalovant-devices mark1 ...` does: one request to the running daemon."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall((json.dumps(command) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data or b"{}")


def main(config_path: Optional[Path] = None, verbose: bool = False) -> int:
    setup_logging(verbose)
    cfg, problems = configuration.load(config_path)
    for problem in problems:
        log.warning("config: %s", problem)
    mark1 = cfg.mark1
    if mark1.enabled == "false":
        return nothing_to_do("the Mark 1 faceplate is switched off in the configuration")
    if mark1.enabled == "auto" and not port_present(mark1.port):
        return nothing_to_do("no faceplate here (%s does not exist): nothing to do" % mark1.port)
    where = configuration.Locator(cfg)
    log.info("faceplate on %s at %d baud; satellite state in %s", mark1.port, mark1.rate, where.directory())
    Mark1Service(mark1, where.state_path, where.control_path, shows_path=SHOWS_PATH).run()
    return 0
