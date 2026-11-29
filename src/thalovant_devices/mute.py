# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The microphone's mute: what holding the main button does.

The satellite records from PipeWire, so muting means muting the board's own capture nodes: every program then hears
silence, the wake word included. The daemons run as root and the satellite's PipeWire is its account's, so the tools
run as that account. The choice is kept in a file and enforced for as long as it holds. The satellite is told
(`POST /v1/mic`) for its two-note sound.

**What is said of the microphone is read from the node, not from what PipeWire was asked.** A sound card's mute is
held twice: by the card's route (what `wpctl get-volume` shows and WirePlumber saves) and by the node (what lets the
sound through, or not). The card tells the node only when the mute changes, and a start can lose what it is told while
the node is still being made (seen on PipeWire 1.4.2 with WirePlumber 0.5.8): the route muted, the node live. `wpctl`
then shows `[MUTED]`, and `wpctl set-mute` again does nothing, since the card sees no change. So a node that
`wpctl set-mute` left open is told itself (`pw-cli set-param`), and the microphone counts as muted only while
`pw-dump` shows both of the node's mute flags set (`mute` and `softMute`: PipeWire applies one of the two and does not
say which) on every one of them. A wanted mute that is not seen like that is a microphone that may be open, and is
shown as one.

While a mute is wanted nothing but "muted" is ever written: a repair never opens a microphone, not for a moment.

A node nothing has recorded from since it was made goes on publishing the flags it was made with, whatever it has been
told: it reads as possibly open until something records from it.
"""

from __future__ import annotations

import json
import logging
import os
import pwd
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional

log = logging.getLogger("thalovant.devices.mute")

#: How often a mute is looked at again, and pushed again where it does not hold. PipeWire and WirePlumber make the
#: nodes anew when they restart or a card comes back: about as long as a lamp can go on saying muted over a new node.
REASSERT_SECONDS = 2.0
COMMAND_TIMEOUT = 5.0
#: How long one push may take in all: a PipeWire that hangs must not outlast a daemon's watchdog.
PUSH_SECONDS = 8.0
#: A node that does not read as asked just after being told is read once more, this much later.
SETTLE_SECONDS = 0.3
#: A reading older than this says nothing any more: a look that takes longer than the rest of this (a PipeWire that
#: hangs, a board too loaded to answer) ends what was said.
STALE_SECONDS = 6.0
#: Where the daemons keep it (their systemd StateDirectory).
KEEP_DIR = "/var/lib/thalovant-devices"
#: The capture nodes that are the board's microphones: PipeWire names ALSA capture nodes like this, and a source
#: made by hand over a sound card, or a Bluetooth one, says which it is.
NODE_PREFIX = "alsa_input."
DEVICE_APIS = ("alsa", "bluez5")
#: Two of a node's gains further apart than this share are different ones.
GAIN_TOLERANCE = 0.01


class Mic(NamedTuple):
    """One capture node, as one `pw-dump` shows it."""

    id: int
    name: str
    #: The node's own two mute flags; None where it does not say.
    mute: Optional[bool]
    soft_mute: Optional[bool]
    #: The mute of the card's route; None when the node has no route.
    route_mute: Optional[bool]
    #: The route's volumes, where the node applies others: what the card would have told it.
    levels: Dict[str, Any]

    def reads(self, muted: bool) -> bool:
        return self.mute is muted and self.soft_mute is muted

    def params(self, muted: bool) -> str:
        """The node's `Props`, as the card would send them. Telling a node `softMute` makes it apply its soft volumes
        too, so where those are not the route's they go in the same write."""
        return json.dumps(dict(self.levels, mute=muted, softMute=muted))


def _listed(info: Dict[str, Any], name: str) -> List[Dict[str, Any]]:
    params = info.get("params")
    found = params.get(name) if isinstance(params, dict) else None
    return [p for p in found if isinstance(p, dict)] if isinstance(found, list) else []


def _flag(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _number(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return -1


def _gains(props: Dict[str, Any]) -> Dict[str, float]:
    """A `Props`' soft volumes by channel (the node and the route may list the channels in different orders)."""
    values, names = props.get("softVolumes"), props.get("channelMap")
    if not isinstance(values, list) or not all(isinstance(v, (int, float)) for v in values):
        return {}
    if not isinstance(names, list) or len(names) != len(values) or len({str(n) for n in names}) != len(values):
        names = list(range(len(values)))
    return {str(name): float(value) for name, value in zip(names, values)}


def _levels(own: Dict[str, Any], route: Dict[str, Any]) -> Dict[str, Any]:
    applied, wanted = _gains(own), _gains(route)
    if not applied or not wanted or not isinstance(route.get("channelVolumes"), list):
        return {}
    if applied.keys() == wanted.keys() and all(
            abs(applied[c] - wanted[c]) <= GAIN_TOLERANCE * max(wanted[c], GAIN_TOLERANCE) for c in wanted):
        return {}
    return {key: route[key] for key in ("channelVolumes", "channelMap", "softVolumes") if isinstance(route.get(key), list)}


def _route(card: Dict[str, Any], profile_device: int) -> Optional[Dict[str, Any]]:
    """The `Props` of the card's capture route for this node, in the profile the card has now."""
    active = [p.get("index") for p in _listed(card, "Profile")]
    for route in _listed(card, "Route"):
        if (route.get("direction") == "Input" and route.get("device") == profile_device
                and (not active or route.get("profile") in active) and isinstance(route.get("props"), dict)):
            return route["props"]
    return None


def microphones_in(graph: Any) -> List[Mic]:
    """The board's microphones in what `pw-dump` printed."""
    nodes, cards = [], {}
    for item in graph if isinstance(graph, list) else []:
        info = item.get("info") if isinstance(item, dict) else None
        props = info.get("props") if isinstance(info, dict) else None
        if not isinstance(props, dict) or not isinstance(item.get("id"), int):
            continue
        if str(item.get("type", "")).endswith(":Device"):
            cards[item["id"]] = info
        elif props.get("media.class") == "Audio/Source" and (
                str(props.get("node.name", "")).startswith(NODE_PREFIX) or props.get("device.api") in DEVICE_APIS):
            nodes.append((item["id"], props, info))
    found = []
    for ident, props, info in nodes:
        own = next((p for p in _listed(info, "Props") if "mute" in p or "softMute" in p), {})
        card = cards.get(_number(props.get("device.id")))
        route = None if card is None else _route(card, _number(props.get("card.profile.device")))
        found.append(Mic(ident, str(props.get("node.name", ident)), _flag(own.get("mute")), _flag(own.get("softMute")),
                         None if route is None else _flag(route.get("mute")),
                         {} if route is None else _levels(own, route)))
    return found


class MicMute:
    def __init__(self, owner: Callable[[], Optional[int]], keep: Path, *, tell: Optional[Callable[[bool], None]] = None,
                 run: Callable[..., Any] = subprocess.run, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        """`owner` says which account's PipeWire it is (a uid, or None when that is not known yet)."""
        self.owner = owner
        self.keep_file = Path(keep)
        self.tell = tell
        self._run = run
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        #: What the person wants.
        self.muted = self.keep_file.exists()
        #: When every microphone was last read muted; None: not at the last reading.
        self._silent_at: Optional[float] = None
        #: A new mute is being carried out for the first time: nothing to warn of yet.
        self._fresh = False
        #: An unmute that has not been seen to take yet.
        self._unmuting = False
        #: What the log last said of a kept mute: whether it held.
        self._held: Optional[bool] = None
        self._next = 0.0
        self._worker: Optional[threading.Thread] = None

    # -- what may be said -----------------------------------------------------------------------

    @property
    def off(self) -> bool:
        """Every microphone was just read muted: the only time a lamp may say muted."""
        at = self._silent_at
        return at is not None and self._clock() - at < STALE_SECONDS

    @property
    def unsure(self) -> bool:
        """A mute is wanted and not seen: the microphone may be open, and that is what to show."""
        return self.muted and not self._fresh and not self.off

    # -- what is asked ------------------------------------------------------------------------

    def toggle(self) -> bool:
        """The opposite of what is shown: a microphone shown muted is opened; any other, one that may be open too, is
        muted. Returns as `set`."""
        return self.set(not self.off)

    def set(self, muted: bool) -> bool:
        """Mute, or unmute. Returns whether the microphones read so afterwards; the satellite is told only then."""
        muted = bool(muted)
        with self._lock:
            self._fresh = muted and not self.muted
            try:
                self.muted = muted
                self._unmuting = not muted
                if not muted:
                    self._silent_at = None              # nothing is said of a mute while it is being undone
                self._remember()
                ok = self._push(muted)
                if ok:
                    self._unmuting = False
                self._held = ok if muted else None
                self._next = self._clock() + REASSERT_SECONDS
            finally:
                self._fresh = False
        if ok:
            log.info("the microphone is %s", "muted" if muted else "on again")
            if self.tell is not None:
                self.tell(muted)
        elif muted:
            log.error("could not mute the microphone: it may be open")
        else:
            log.error("could not unmute the microphone: PipeWire did not take it")
        return ok

    def keep(self) -> None:
        """Call often. While muted (or until an unmute has been taken) the microphones are looked at, and told again
        where need be, off the caller's thread, every `REASSERT_SECONDS`."""
        if not (self.muted or self._unmuting) or self._clock() < self._next:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._next = self._clock() + REASSERT_SECONDS
        self._worker = threading.Thread(target=self._again, name="thalovant-devices-mute", daemon=True)
        self._worker.start()

    def _again(self) -> None:
        with self._lock:
            if not (self.muted or self._unmuting):
                return
            ok = self._push(self.muted)
            if ok and self._unmuting:
                self._unmuting = False
                log.info("the microphone is on again")
            if self.muted and ok != self._held:
                self._held = ok
                if ok:
                    log.info("the microphone is muted")
                else:
                    log.warning("the microphone may be open: the mute is not holding")

    # -- PipeWire ------------------------------------------------------------------------------

    def _remember(self) -> None:
        try:
            if self.muted:
                self.keep_file.parent.mkdir(parents=True, exist_ok=True)
                self.keep_file.write_text("muted\n", encoding="ascii")
            elif self.keep_file.exists():
                self.keep_file.unlink()
        except OSError as error:
            log.warning("cannot keep the mute in %s: %s", self.keep_file, error)

    def _tool(self, uid: int, command: List[str], deadline: float) -> Optional[str]:
        left = deadline - self._clock()
        if left <= 0:
            return None
        env = {"XDG_RUNTIME_DIR": "/run/user/%d" % uid, "PATH": "/usr/bin:/bin"}
        extra: dict = {}
        try:
            if os.geteuid() == 0 and uid != 0:
                extra = {"user": uid, "group": pwd.getpwuid(uid).pw_gid, "extra_groups": []}
            done = self._run(command, env=env, capture_output=True, text=True, timeout=min(COMMAND_TIMEOUT, left),
                             check=False, **extra)
        except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
            log.debug("%s: %s", command[0], error)
            return None
        return done.stdout if done.returncode == 0 else None

    def _read(self, uid: int, deadline: float) -> Optional[List[Mic]]:
        """The microphones as they are now, or None when PipeWire cannot be read."""
        text = self._tool(uid, ["pw-dump"], deadline)
        if not text:
            return None
        try:
            return microphones_in(json.loads(text))
        except (ValueError, RecursionError):
            return None

    def _note(self, mics: Optional[List[Mic]]) -> None:
        silent = bool(mics) and all(mic.reads(True) for mic in mics or [])
        self._silent_at = self._clock() if silent else None

    def _push(self, muted: bool) -> bool:
        """Make the microphones muted, or not, and say whether a reading shows them so. What `off` says follows the
        readings; while unmuting only the last one counts."""
        deadline = self._clock() + PUSH_SECONDS
        uid = self.owner()
        if uid is None:
            self._silent_at = None
            return False
        mics = self._read(uid, deadline)
        if muted:
            if self._held and mics and not all(mic.reads(True) for mic in mics):
                log.warning("a microphone is not muted any more (a restart of PipeWire?): muting it again")
            self._note(mics)                    # a node found open ends what was said before anything else is done
        if not mics:
            self._silent_at = None
            return False
        if muted and all(mic.reads(True) and mic.route_mute is not False for mic in mics):
            return True
        # The card first: it keeps the mute for the next start, and tells the node of it.
        for mic in mics:
            if not (muted and mic.reads(True) and mic.route_mute is not False):
                self._tool(uid, ["wpctl", "set-mute", str(mic.id), "1" if muted else "0"], deadline)
        again = self._read(uid, deadline)
        if muted:
            self._note(again)                   # open now, or not to be read: no longer said to be muted
        mics = again or mics
        # Then any node the card did not reach: `set-mute` says nothing to it when the card has not changed.
        told = [mic for mic in mics if not (muted and mic.reads(True))]
        for mic in told:
            log.debug("%s: telling the node itself", mic.name)
            self._tool(uid, ["pw-cli", "set-param", str(mic.id), "Props", mic.params(muted)], deadline)
        after = self._read(uid, deadline)       # `pw-cli` can succeed having changed nothing: only a reading tells
        if after and not all(self._as_asked(mic, muted) for mic in after):
            self._sleep(SETTLE_SECONDS)
            after = self._read(uid, deadline)
        self._note(after)
        return bool(after) and all(self._as_asked(mic, muted) for mic in after or [])

    @staticmethod
    def _as_asked(mic: Mic, muted: bool) -> bool:
        # An open node whose card still says muted would come back muted at the next start: not done yet.
        return mic.reads(muted) and (muted or mic.route_mute is not True)
