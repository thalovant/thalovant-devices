# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""What the satellite is doing, read from the file it keeps for exactly this.

The Thalovant voice satellite knows nothing of the devices on the Pi it runs
on. It keeps one small JSON file current (`voice-state.json`, written
atomically, rewritten on every change and every ten seconds regardless) and
listens on a local control port. A device daemon reads the one and calls the
other; that is the whole contract.

Two rules shape this module:

* **A file that stopped changing is a dead satellite.** The satellite's own
  `updated` stamp cannot say so here: a Mark 1 has no battery-backed clock and
  boots with the wrong date until the network sets it, so a wall clock compared
  with a wall clock can read a healthy satellite as dead for a minute, or a dead
  one as healthy for a day. This reader watches the *file* change, on its own
  monotonic clock.
* **Nothing here raises into the loop that runs the lights.** A missing file, a
  half-written one, a key of the wrong type are all "no information", never an
  exception.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import stat as statmod
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .files import read_regular

log = logging.getLogger("thalovant.devices.state")

FILE_NAME = "voice-state.json"
CONTROL_NAME = "control.json"
#: A file that has not changed for this long was left behind by a dead process
#: (the satellite rewrites it every ten seconds).
FRESH_SECONDS = 45.0
#: What the satellite's `state` can be, and what it is taken to be when it is not there.
STATES = ("starting", "listening", "hearing", "thinking", "speaking", "down")
#: A state file larger than this is not one of the satellite's.
MAX_BYTES = 2 * 1024 * 1024
#: The longest a light is asked to find the speaker or show a wake word test, whatever the file says.
ASKED_SECONDS_MOST = 120.0


def state_dir_for(user_home: Path) -> Path:
    """Where a satellite run as the account whose home is `user_home` keeps its files.

    (Not `$XDG_STATE_HOME`: that is this process's environment, not the satellite's.)
    """
    return Path(user_home) / ".local" / "state" / "thalovant"


#: Where a satellite keeps its files when it is the packaged system service (its unit sets
#: `XDG_STATE_HOME=/var/lib/thalovant/state`), and where it keeps them when it runs as somebody's account.
SYSTEM_STATE_DIR = Path("/var/lib/thalovant/state/thalovant")


def discover(*, system: Path = SYSTEM_STATE_DIR, homes: Path = Path("/home"), root: Path = Path("/root")) -> Optional[Path]:
    """The state directory of the satellite on this machine: the one whose file changed last."""
    candidates = [system] + sorted(Path(homes).glob("*/.local/state/thalovant")) + [state_dir_for(root)]
    found = []
    for directory in candidates:
        try:
            found.append((((directory / FILE_NAME).stat().st_mtime), directory))
        except OSError:
            continue
    return max(found)[1] if found else None


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)                  # an integer of five thousand digits does not fit
    except OverflowError:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


@dataclass(frozen=True)
class Snapshot:
    """One reading of the satellite, already checked. Every field has a safe default."""

    alive: bool = False
    #: One of STATES; "down" whenever the satellite is not alive.
    state: str = "down"
    #: The satellite's own stamp for when the state began (its clock, not this one's).
    since: float = 0.0
    #: Bumped by this reader each time the *state* changes, so a repeat of the
    #: same state is never mistaken for a new turn.
    state_serial: int = 0
    hub_connected: Optional[bool] = None
    hub_name: str = ""
    hub_error: str = ""
    volume_percent: Optional[int] = None
    volume_muted: bool = False
    alarm_ringing: Optional[Dict[str, Any]] = None
    alarm_next: Optional[Dict[str, Any]] = None
    alarm_paused: bool = False
    #: Requests to the hub that failed since the satellite started: a change is one that just did.
    errors: int = 0
    card: Optional[Dict[str, Any]] = None
    unread: int = 0
    #: Notifications newest first, each {"id","kind","title","body","read",...}.
    notifications: Tuple[Dict[str, Any], ...] = ()
    reply: str = ""
    reply_at: float = 0.0
    heard: str = ""
    partial: str = ""
    clock: Optional[str] = None
    languages: Tuple[str, ...] = ()
    now_playing: Optional[Dict[str, Any]] = None
    media: Optional[Dict[str, Any]] = None
    #: {"kind","percent","seq","at"} of the last volume change the device made, or None.
    volume_event: Optional[Dict[str, Any]] = None
    #: The microphone was muted from the dashboard (`mic.remote`, thalovant-voice 0.13.4; False on an older one and
    #: on a satellite that is not running).
    mic_remote: bool = False
    #: Which dashboard mute that is (`mic.id`): a lift names it.
    mic_remote_id: str = ""
    #: "Find my speaker" is running: (which one, for how many seconds at most). thalovant-voice 0.13.5.
    find: Optional[Tuple[str, float]] = None
    #: A wake word test is running: (which one, for how many seconds at most, how many tries would have woken it).
    wake_try: Optional[Tuple[str, float, int]] = None
    #: The microphone was just turned on from the dashboard: (which time, for how many seconds to say so at most).
    #: thalovant-voice 0.13.6.
    mic_opened: Optional[Tuple[str, float]] = None
    #: The chime before such an unmute is playing: a hand at the board now means "no".
    mic_opening: Optional[Tuple[str, float]] = None
    raw: Dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def busy(self) -> bool:
        """In a turn: heard the wake word, thinking or speaking."""
        return self.state in ("hearing", "thinking", "speaking")

    @property
    def sound_off(self) -> bool:
        """Nothing will be heard: the satellite's volume is muted, or at zero.

        A volume the satellite has not told (a dead or stopped one, an old one) is not off. A sounding alarm is
        heard whatever the volume says, so there is nothing to point out while one rings.
        """
        if self.alarm_ringing is not None and not self.alarm_paused:
            return False
        return self.volume_muted or self.volume_percent == 0


DOWN = Snapshot()


def _asked(value: Any) -> Optional[Tuple[str, float]]:
    """(id, seconds) of something the satellite asks the lights to show, or None."""
    asked = _dict(value)
    ident, seconds = _text(asked.get("id"))[:32], _number(asked.get("seconds"))
    if not ident or seconds is None or seconds <= 0:
        return None
    return ident, min(seconds, ASKED_SECONDS_MOST)


def _wake_try(value: Any) -> Optional[Tuple[str, float, int]]:
    asked = _asked(value)
    if asked is None:
        return None
    hits = _number(_dict(value).get("hits"))
    return asked + (max(0, int(hits)) if hits is not None else 0,)


#: A timer further off than this is not counted down on a face or a lamp.
TIMER_SHOWN_SECONDS = 99 * 60.0


def timer_remaining(snap: "Snapshot", wall: float) -> Optional[float]:
    """Seconds left of the next timer (not an alarm or a reminder), or None when none is running or it is far off."""
    item = snap.alarm_next
    if not snap.alive or not isinstance(item, dict) or item.get("kind") != "timer" or item.get("state") not in (None, "scheduled"):
        return None
    due = _number(item.get("due"))
    if due is None:
        return None
    left = due - wall
    return left if 0.0 < left <= TIMER_SHOWN_SECONDS else None


def parse(document: Any, *, alive: bool = True, serial: int = 0) -> Snapshot:
    """A Snapshot from the satellite's document; anything unreadable is simply absent."""
    doc = _dict(document)
    state = _text(doc.get("state"))
    if state not in STATES:
        state = "down"
    if not alive:
        state = "down"
    if state == "down":
        # A satellite that is stopped, stopping or dead has nothing going on: an alarm it was ringing when
        # it died is not ringing, a card it showed is gone. (The document keeps what it last said.)
        return Snapshot(alive=alive, state="down", since=_number(doc.get("since")) or 0.0, state_serial=serial,
                        hub_name=_text(_dict(doc.get("hub")).get("name")), raw=doc)
    hub = _dict(doc.get("hub"))
    connected = hub.get("connected")
    volume = _dict(doc.get("volume"))
    percent = _number(volume.get("percent"))
    alarms = _dict(doc.get("alarms"))
    ringing = alarms.get("ringing")
    upcoming = alarms.get("next")
    card = _dict(doc.get("display")).get("current")
    notes = _dict(doc.get("notifications"))
    items = notes.get("items")
    clean_items = tuple(item for item in (items if isinstance(items, list) else ()) if isinstance(item, dict))
    reply = _dict(doc.get("last_reply"))
    heard = _dict(doc.get("last_utterance"))
    listening = _dict(doc.get("listening"))
    music = _dict(doc.get("music"))
    langs = doc.get("languages")
    clock = doc.get("clock")
    unread = _number(notes.get("unread"))
    event = music.get("volume_event")
    return Snapshot(
        alive=alive,
        state=state,
        since=_number(doc.get("since")) or 0.0,
        state_serial=serial,
        hub_connected=connected if isinstance(connected, bool) else None,
        hub_name=_text(hub.get("name")),
        hub_error=_text(hub.get("error")),
        volume_percent=None if percent is None else max(0, min(100, int(round(percent)))),
        volume_muted=bool(volume.get("muted")) if isinstance(volume.get("muted"), bool) else False,
        alarm_ringing=ringing if isinstance(ringing, dict) else None,
        alarm_next=upcoming if isinstance(upcoming, dict) else None,
        errors=max(0, int(_number(doc.get("errors")) or 0)),
        alarm_paused=bool(alarms.get("paused")) if isinstance(alarms.get("paused"), bool) else False,
        card=card if isinstance(card, dict) else None,
        unread=max(0, int(unread)) if unread is not None else 0,
        notifications=clean_items,
        reply=_text(reply.get("text")),
        reply_at=_number(reply.get("at")) or 0.0,
        heard=_text(heard.get("text")),
        partial=_text(listening.get("partial")),
        clock=clock if clock in ("full", "half") else None,
        languages=tuple(x for x in (langs if isinstance(langs, list) else ()) if isinstance(x, str)),
        now_playing=_dict(music.get("now_playing")) or None,
        media=_dict(_dict(doc.get("media")).get("playing")) or None,
        volume_event=event if isinstance(event, dict) else None,
        mic_remote=_dict(doc.get("mic")).get("remote") is True,
        mic_remote_id=_text(_dict(doc.get("mic")).get("id"))[:32],
        find=_asked(doc.get("find")),
        wake_try=_wake_try(doc.get("wake_try")),
        mic_opened=_asked(doc.get("mic_opened")),
        mic_opening=_asked(doc.get("mic_opening")),
        raw=doc,
    )


class StateReader:
    """Reads the satellite's state file; `poll()` is cheap enough to call fifty times a second.

    `path` is a path, or a function that says where the file is now (a satellite that is installed or
    moved after this daemon started is then found).
    """

    def __init__(self, path: Any, *, fresh_seconds: float = FRESH_SECONDS,
                 monotonic: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._where = path if callable(path) else (lambda: Path(path))
        self.fresh_seconds = float(fresh_seconds)
        self._mono = monotonic
        self._wall = wall
        self._signature: Optional[Tuple[Any, ...]] = None
        self._document: Dict[str, Any] = {}
        self._changed_at: Optional[float] = None
        self._serial = 0
        self._last_state = "down"
        self._cached: Snapshot = DOWN
        self._cached_key: Optional[Tuple[int, bool, int]] = None

    @property
    def path(self) -> Path:
        return Path(self._where())

    def poll(self) -> Snapshot:
        path = self.path
        try:
            info = path.stat()
        except OSError:
            self._signature = None
            self._changed_at = None
            return self._publish({}, alive=False)
        signature = (str(path), info.st_mtime_ns, info.st_size, info.st_ino)
        now = self._mono()
        if signature != self._signature:
            self._signature = signature          # also when unreadable: it is not read again until it changes
            document = self._read(path, info)
            if document is None:
                # Half-written or damaged: keep what we had, and keep the clock running.
                return self._publish(self._document, alive=self._is_alive(now))
            if self._changed_at is None:
                # First sight of a file: how old is it? A Pi with no battery clock boots with a wrong date, so
                # a file "from the future" says nothing and counts as fresh; any other age is believed.
                age = self._wall() - info.st_mtime
                age = age if age >= 0.0 else 0.0
                self._changed_at = now - age
            else:
                self._changed_at = now
            self._document = document
        return self._publish(self._document, alive=self._is_alive(now))

    def _is_alive(self, now: float) -> bool:
        return self._changed_at is not None and (now - self._changed_at) <= self.fresh_seconds

    @staticmethod
    def _read(path: Path, info: os.stat_result) -> Optional[Dict[str, Any]]:
        if not statmod.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > MAX_BYTES:
            return None
        try:
            data = json.loads(read_regular(path, MAX_BYTES).decode("utf-8"))     # looked at again, as it is opened
        except (OSError, ValueError, UnicodeError, RecursionError, MemoryError):
            return None
        return data if isinstance(data, dict) else None

    def _publish(self, document: Dict[str, Any], *, alive: bool) -> Snapshot:
        key = (id(document), alive, self._serial)
        if key == self._cached_key:
            return self._cached
        try:
            probe = parse(document, alive=alive, serial=self._serial)
        except Exception:  # noqa: BLE001 - a document of a shape nobody foresaw is no information, never a stopped lamp
            log.warning("the satellite's state file could not be understood", exc_info=True)
            probe = dataclasses.replace(DOWN, state_serial=self._serial)
        if probe.state != self._last_state:
            self._serial += 1
            self._last_state = probe.state
            probe = dataclasses.replace(probe, state_serial=self._serial)
        self._cached = probe
        self._cached_key = (id(document), alive, self._serial)
        return probe
