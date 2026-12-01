# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The microphone's mute: what holding the main button does.

The satellite records from PipeWire, so muting means muting the board's own capture nodes: every program then hears
silence, the wake word included. The daemons run as root and the satellite's PipeWire is its account's, so the tools
run as that account. The choice is kept in a file and enforced for as long as it holds. The satellite is told
(`POST /v1/mic`), for its two-note sound and so that it knows the microphone is silent: when a mute or an unmute is
seen to take, at once or on a later look, and again when the satellite has started anew.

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

**A held button opens a microphone only where the person saw "muted" when they pressed it.** The state can change while
the button is down (a look repairs a mute, a slow first mute takes), so what is shown when the hold fires is not what
was asked about: unless muted has been shown without a break since before the button went down, a hold mutes.

**A mute from the dashboard** is the satellite's own (it hears silence; the board's nodes are not touched) and is said
in its state file (`mic.remote`). It is shown as the board's own mute is, and lifted by the same hold under the same
rule: only where muted was on show, and the dashboard's mute with it, from before the button went down. The satellite
is asked once, there and then; nothing is lifted by a report, at a start, or later. A hold that sees only the board's
own mute lifts that one and leaves the dashboard's.

A node nothing has recorded from since it was made goes on publishing the flags it was made with, whatever it has been
told. One that something is linked to reads as possibly open until it runs. One that nothing is linked to is not being
heard: told all the same, it does not by itself keep "muted" from being shown while another microphone reads muted,
and it is read at the next look after something links to it. While such a warning stays and nothing changes, nothing is written
again for a while and the looks grow further apart.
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
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

log = logging.getLogger("thalovant.devices.mute")

#: How often a mute is looked at again, and pushed again where it does not hold. PipeWire and WirePlumber make the
#: nodes anew when they restart or a card comes back: about as long as a lamp can go on saying muted over a new node.
REASSERT_SECONDS = 2.0
COMMAND_TIMEOUT = 5.0
#: How long one push may take in all: a PipeWire that hangs must not outlast a daemon's watchdog.
PUSH_SECONDS = 8.0
#: A node that does not read as asked just after being told is read once more, this much later.
SETTLE_SECONDS = 0.3
#: A held button opens the microphone only where muted was shown from this long before the button went down.
SEEN_SECONDS = 1.0
#: While nothing but nodes that cannot be read stands in the way, each look comes twice as late as the one before, up
#: to this, and such a node is told again only this often.
IDLE_SECONDS = 8.0
RETELL_SECONDS = 30.0
#: News the satellite has not answered is sent again this much later (longer than a call may wait and take), this many
#: times in all.
TELL_AGAIN_SECONDS = 10.0
TELL_TRIES = 6
#: A reading older than this says nothing any more: a look that takes longer than the rest of this (a PipeWire that
#: hangs, a board too loaded to answer) ends what was said.
STALE_SECONDS = 6.0
#: How long nothing is said of a dashboard mute after a hand asked to lift it: longer than the call may wait (5 s) and
#: then take, tried twice (3 s each). Unanswered by then, it still stands and is shown again.
LIFT_SECONDS = 12.0
#: A hold begun this long after the chime before a dashboard unmute still answers it.
CHIME_REACH = 0.5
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
    #: PipeWire's word for what the node is doing: "suspended", "idle", "running".
    state: str = ""
    #: Whether anything is linked to what it records.
    linked: bool = False
    #: Tells this node from another that is given its number after a restart.
    serial: Tuple[Any, ...] = ()

    def reads(self, muted: bool) -> bool:
        return self.mute is muted and self.soft_mute is muted

    @property
    def settled(self) -> bool:
        """Muted, and its card too."""
        return self.reads(True) and self.route_mute is not False

    @property
    def identity(self) -> Tuple[Any, ...]:
        return (self.id, self.name) + self.serial

    @property
    def flags(self) -> Tuple[Optional[bool], Optional[bool], Optional[bool]]:
        return (self.mute, self.soft_mute, self.route_mute)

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
    nodes, cards, sources, cookie = [], {}, set(), None
    for item in graph if isinstance(graph, list) else []:
        info = item.get("info") if isinstance(item, dict) else None
        if not isinstance(info, dict):
            continue
        kind = str(item.get("type", ""))
        if kind.endswith(":Core"):
            cookie = _number(info.get("cookie"))           # another for every start of PipeWire
        elif kind.endswith(":Link"):
            sources.add(_number(info.get("output-node-id")))
        props = info.get("props")
        if not isinstance(props, dict) or not isinstance(item.get("id"), int):
            continue
        if kind.endswith(":Device"):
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
                         {} if route is None else _levels(own, route), str(info.get("state", "")), ident in sources,
                         (cookie, _number(props.get("object.serial")))))
    return found


def satellite_instance(control: Any) -> Optional[Tuple[int, int]]:
    """What tells one run of the satellite from the next: it writes its control file anew each time it starts. None
    while there is no such file. `control` is the path, or a function that says where it is now."""
    try:
        info = os.stat(control() if callable(control) else control)
    except (OSError, TypeError, ValueError):
        return None
    return info.st_ino, info.st_mtime_ns


class _Covered(Exception):
    """An alarm took the lamp or the face before a held button's unmute was done."""


class MicMute:
    def __init__(self, owner: Callable[[], Optional[int]], keep: Path, *,
                 tell: Optional[Callable[[bool, Callable[[], None]], None]] = None,
                 satellite: Optional[Callable[[], Any]] = None, run: Callable[..., Any] = subprocess.run,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 lift: Optional[Callable[..., None]] = None) -> None:
        """`owner` says which account's PipeWire it is (a uid, or None when that is not known yet). `tell` takes the
        news to the satellite and calls its second argument once the satellite has answered. `satellite` says which run
        of the satellite there is to tell (`satellite_instance`), or None when there is none. `lift` asks the satellite to
        turn on a microphone muted from the dashboard (`Actions.lift_mic`)."""
        self.owner = owner
        self.keep_file = Path(keep)
        self.tell = tell
        self.satellite = satellite
        self.lift = lift
        #: The dashboard muted the microphone (`remote`), since when this daemon has seen it so without a break, and
        #: until when nothing is said of it because it is being lifted.
        self.remote_muted = False
        #: The chime before a dashboard unmute: playing now, since when, and when last seen.
        self._chiming = False
        self._chime_from: Optional[float] = None
        self._chime_to = float("-inf")
        #: (since when, which mute): one value, since another thread reads both.
        self._standing: Optional[Tuple[float, str]] = None
        self._lifting_until = float("-inf")
        #: How many lifts have been asked: only the latest one's answer counts.
        self._lifts = 0
        #: A push that opens the board's own microphone is under way.
        self._opening_now = False
        #: Called when an unmute begins, before anything that could let sound through: a display that is only drawn
        #: between two calls (the faceplate's) takes its "muted" down here.
        self.opening: Optional[Callable[[], None]] = None
        self._run = run
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        #: What the person wants.
        self.muted = self.keep_file.exists()
        #: When every microphone was last read muted (None: not at the last reading), and since when that has been so
        #: without a break.
        self._silent_at: Optional[float] = None
        self._silent_since: Optional[float] = None
        #: What a lamp or a face says it has on show (`drawn`): whether any has spoken, and since when it has shown
        #: "muted" without a break (None while it shows something else).
        self._displayed = False
        self._visible_since: Optional[float] = None
        #: How often an alarm has said it is taking the lamp (`alarm`), and the count a hold's unmute was judged at
        #: while no microphone has opened for it.
        self._alarms = 0
        self._guard: Optional[int] = None
        self._opened = False
        self._was_open: set = set()
        #: Nodes that were told and did not change while not running: identity -> (what they read, when told).
        self._unread: Dict[Tuple[Any, ...], Tuple[Tuple[Optional[bool], ...], float]] = {}
        #: Seconds from one look to the next, and whether the last push had nothing it could usefully write.
        self._interval = REASSERT_SECONDS
        self._idle = False
        #: What the satellite was last sent, and which run of it: (muted, instance).
        self._told: Optional[Tuple[bool, Any]] = None
        #: News not answered yet: (the same, tries left, when to send it again).
        self._unheard: Optional[Tuple[Tuple[bool, Any], int, float]] = None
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
        """Every microphone that can be heard was just read muted: the only time a lamp may say muted."""
        at = self._silent_at
        return at is not None and self._clock() - at < STALE_SECONDS

    @property
    def unsure(self) -> bool:
        """A mute is wanted and not seen: the microphone may be open, and that is what to show."""
        return self.shown()[1]

    def shown(self) -> Tuple[bool, bool]:
        """(muted, `unsure`) from one look: never both, whatever another thread finds in between. Muted is `off`, or a
        mute from the dashboard; a board mute that is wanted and not seen is warned of whatever the dashboard did."""
        off = self.off
        unsure = self.muted and not self._fresh and not off
        if unsure:
            return False, True
        return off or (self.remote_muted and not self._opening_now and self._clock() >= self._lifting_until), False

    def remote(self, muted: bool, ident: str = "") -> None:
        """Whether the satellite says the dashboard muted it, and which mute that is: said at every frame, before
        anything that judges a hold. Another mute is a new one, seen from now."""
        if not muted:
            self._standing = None
            self._lifting_until = float("-inf")
        elif self._standing is None or self._standing[1] != ident:
            self._standing = (self._clock(), ident)
            self._lifting_until = float("-inf")
        self.remote_muted = bool(muted)

    def chiming(self, playing: bool) -> None:
        """Whether the state file says the chime before a dashboard unmute plays: said at
        every frame, before anything that judges a hold."""
        now = self._clock()
        if playing:
            if not self._chiming:
                self._chime_from = now
            self._chime_to = now
        elif self._chiming:
            self._chime_to = now
        self._chiming = bool(playing)

    def _met_chime(self, pressed: Optional[float]) -> bool:
        """Whether a hold that began at `pressed` was going on, or began, while it chimed."""
        if self._chime_from is None:
            return False
        began = self._clock() if pressed is None else pressed
        end = self._clock() if self._chiming else self._chime_to
        return began <= end + CHIME_REACH and self._clock() >= self._chime_from

    @property
    def lifting(self) -> bool:
        """A dashboard mute has just been asked to be lifted, and nothing has been heard of it."""
        return self._clock() < self._lifting_until

    def drawn(self, muted: bool) -> None:
        """What the lamp or the face shows, said at every frame: False before it draws something else (a ringing alarm
        over the mute too), True once it has drawn "muted". A hold goes by what could be seen."""
        if not muted:
            self._visible_since = None
        elif self._visible_since is None:
            self._visible_since = self._clock()
        self._displayed = True

    def alarm(self) -> None:
        """A ringing alarm is about to be drawn over the mute: call before drawing it, and before anything in that
        frame that could start an unmute, at every frame it rings. Never waits: an unmute asked by a hold looks at
        this before and after every command that opens a microphone."""
        self._alarms += 1

    # -- what is asked ------------------------------------------------------------------------

    def toggle(self, pressed: Optional[float] = None) -> bool:
        """What a held button or knob does; `pressed` is when the person began it (the button went down), on the same
        clock as this object's, and now if not said. It opens the microphone only where muted has been shown, without a
        break, from `SEEN_SECONDS` before that: what they saw when they pressed. Anything else, a warning that turned
        into "muted" while the button was down and an alarm that covered it too, is muted. So is it where an alarm
        takes the lamp after this and before the microphone is open. Returns as `set`.

        With a mute from the dashboard standing, the same hold turns that on too, where it was on show from before
        the press as well; where the board's own microphone is not muted, that is all it does.

        A hold that meets the chime before a dashboard unmute only ever mutes."""
        latest = (self._clock() if pressed is None else pressed) - SEEN_SECONDS
        met = self._met_chime(pressed)
        with self._lock:                    # decided and done in one: nothing is chosen on what was true before a wait
            if met:
                return self._choose(True)   # they heard it and put a hand on the board: no
            alarms = self._alarms           # before looking: one that comes from here on counts against opening
            visible = True
            if self._displayed:             # read to be muted is not enough: it was to be on show
                visible = self._visible_since is not None and self._visible_since <= latest
            shown, since = self.off, self._silent_since
            seen = visible and shown and since is not None and since <= latest
            if not self.remote_muted:
                return self._choose(not seen, alarms if seen else None)
            since_when, ident = self._standing or (float("inf"), "")   # the mute judged is the mute named
            remote_seen = visible and self.lift is not None and since_when <= latest
            if not (self.muted or (self.off and not self._unmuting)):
                # Only the dashboard's: the board's own is not wanted (it may still be being opened, and is left to
                # that).
                return self._lift(alarms, ident) if remote_seen else self._choose(True)
            if not seen:
                return self._choose(True)
            if not remote_seen:
                return self._choose(False, alarms)           # the board's own; the dashboard's stays
            self._lifting_until = self._clock() + LIFT_SECONDS      # nothing says muted while both are opened
            ok = self._choose(False, alarms)
            if self.muted or not ok:                         # taken back, or PipeWire did not take it
                self._lifting_until = float("-inf")
                return ok
            return self._lift(alarms, ident)

    def set(self, muted: bool) -> bool:
        """Mute, or unmute. Returns whether the microphones read so afterwards; the satellite is told only then.
        Asked for by name (`mark1 mute off`), an unmute lifts a mute from the dashboard too."""
        with self._lock:
            ok = self._choose(bool(muted))
            if ok and not muted and not self.muted and self.remote_muted and self.lift is not None:
                self._lift(None, (self._standing or (0.0, ""))[1])   # by name: no lamp has to have shown it
            return ok

    def _lift(self, alarms: Optional[int], ident: str) -> bool:
        """Turn on a microphone muted from the dashboard: asked of the satellite once, now, never later. For a hold,
        not where an alarm has taken the lamp since it was judged (`alarms`), up to the moment the call is made.
        Returns whether it was asked. The lock is held."""
        def still() -> bool:
            return alarms is None or self._alarms == alarms

        self._lifts += 1
        asked = self._lifts
        self._lifting_until = self._clock() + LIFT_SECONDS
        self._show_opening()                                 # nothing says muted before it can be heard
        if not still():
            log.warning("an alarm began before the dashboard's mute was lifted: it stays")
            self._lifting_until = float("-inf")
            return False
        self.lift(lambda lifted: self._lifted(lifted, asked), ident, still)
        return True

    def _lifted(self, lifted: bool, asked: int) -> None:
        if asked != self._lifts:
            return                  # an earlier request, answered late: the newer one has its own window
        if lifted:
            log.info("the microphone, muted from the dashboard, is on again")
            return
        self._lifting_until = float("-inf")
        log.warning("the dashboard's mute was not lifted: hold again, or run `thalovant-voice config mic on`")

    def _choose(self, muted: bool, guard: Optional[int] = None) -> bool:
        """`set`, with the lock held. `guard`: for a hold's unmute, the alarms counted when it was judged."""
        self._guard = guard
        self._fresh = muted and not self.muted
        try:
            self.muted = muted
            self._unmuting = not muted
            # Asked by a person: everything is told again now (what could not be read stays known as that).
            self._unread = {identity: (flags, float("-inf")) for identity, (flags, _) in self._unread.items()
                            } if muted else {}
            if not muted:
                self._opening_now = True
                self._claim(False)                  # nothing is said of a mute while it is being undone
                self._show_opening()
            self._remember()
            try:
                ok = self._push(muted)
            except _Covered:
                return self._take_back()
            if ok:
                self._unmuting = False
                self._guard = None
            self._held = ok if muted else None
            self._interval = REASSERT_SECONDS
            self._next = self._clock() + REASSERT_SECONDS
            if ok:
                news = self._told = (muted, self._instance())
                log.info("the microphone is %s", "muted" if muted else "on again")
                self._send(news, TELL_TRIES)        # under the lock: news goes out in the order things happened
        finally:
            self._fresh = False
            self._opening_now = False
        if not ok and muted:
            log.error("could not mute the microphone: it may be open")
        elif not ok:
            log.error("could not unmute the microphone: PipeWire did not take it")
        return ok

    def keep(self) -> None:
        """Call often. While muted (or until an unmute has been taken) the microphones are looked at, and told again
        where need be, off the caller's thread, every `REASSERT_SECONDS` (further apart, up to `IDLE_SECONDS`, while
        only nodes that cannot be read stand in the way). News the satellite did not answer is sent again."""
        self._send_again()
        if not (self.muted or self._unmuting) or self._clock() < self._next:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._next = self._clock() + REASSERT_SECONDS
        if self._unmuting:
            # Another try at opening: nothing says muted while it is made. Redrawn here, on the caller's thread.
            self._claim(False)
            if not self.remote_muted:
                # (Muted from the dashboard, the satellite stays deaf whatever PipeWire takes: still said, so that a
                # hold can lift it.)
                self._opening_now = True
                self._show_opening()
        self._worker = threading.Thread(target=self._again, name="thalovant-devices-mute", daemon=True)
        self._worker.start()

    def _again(self) -> None:
        try:
            self._look_again()
        finally:
            self._opening_now = False

    def _look_again(self) -> None:
        news: Optional[Tuple[bool, Any]] = None
        with self._lock:
            if not (self.muted or self._unmuting):
                return
            started = self._clock()
            try:
                ok = self._push(self.muted)
            except _Covered:
                self._take_back()
                return
            self._interval = min(self._interval * 2, IDLE_SECONDS) if self._idle else REASSERT_SECONDS
            self._next = started + self._interval
            if ok and self._unmuting:
                self._unmuting = False
                self._guard = None
                news = self._told = (False, self._instance())
                log.info("the microphone is on again")
            if self.muted and ok != self._held:
                self._held = ok
                if ok:
                    log.info("the microphone is muted")
                else:
                    log.warning("the microphone may be open: the mute is not holding")
            if self.muted and ok:
                # A mute that took only now, one kept from before this start, or a satellite that has started since.
                instance = self._instance()
                if instance is not None and self._told != (True, instance):
                    news = self._told = (True, instance)
            if news is not None:
                self._send(news, TELL_TRIES)

    def _take_back(self) -> bool:
        """An alarm took the lamp before a hold's unmute was done: muted again, and left so. The lock is held."""
        log.warning("an alarm began before the microphone was open: it stays muted")
        self._held = None                       # not a mute that was lost: nothing to warn of
        return self._choose(True)

    def _instance(self) -> Any:
        return True if self.satellite is None else self.satellite()

    def _send(self, news: Tuple[bool, Any], tries: int) -> None:
        if self.tell is None:
            return
        # Held as unanswered until the satellite answers: a call that is dropped or times out says nothing at all.
        self._unheard = (news, tries - 1, self._clock() + TELL_AGAIN_SECONDS) if tries > 1 else None

        def heard() -> None:
            owed = self._unheard
            if owed is not None and owed[0] == news:
                self._unheard = None

        self.tell(news[0], heard)

    def _send_again(self) -> None:
        if self._unheard is None or not self._lock.acquire(blocking=False):
            return                          # nothing owed, or a choice is being carried out: it has news of its own
        try:
            owed = self._unheard
            if owed is None or self._clock() < owed[2]:
                return
            news, tries, _ = owed
            muted, off = news[0], self.off
            if news[1] != self._instance() or (muted and not self.muted) or (not muted and off):
                self._unheard = None            # another run of the satellite, another choice, or a mute holds now
            elif off or not muted:              # "muted" only while seen so; "on again" while no new mute has taken
                self._send(news, tries)
        finally:
            self._lock.release()

    def _show_opening(self) -> None:
        if self.opening is None:
            return
        try:
            self.opening()
        except Exception:  # noqa: BLE001 - a display must not keep a microphone from being opened when asked
            log.exception("could not redraw before opening the microphone")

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

    def _claim(self, silent: bool) -> None:
        """What `off` says from now on."""
        if not silent:
            self._silent_at = self._silent_since = None
            return
        now = self._clock()
        if self._silent_at is None or now - self._silent_at >= STALE_SECONDS:
            self._silent_since = now                    # not said until now: a new stretch begins
        self._silent_at = now

    def _stuck(self, mic: Mic) -> bool:
        """Told, and nothing came of it that can be read, as of a node nothing has recorded from."""
        told = self._unread.get(mic.identity)
        return told is not None and told[0] == mic.flags and mic.state != "running"

    def _silent(self, mics: Optional[List[Mic]]) -> bool:
        """Whether this reading shows the microphones muted. One that cannot be read and that nothing is linked to is
        not being heard and does not count, but it takes one that reads muted to say so."""
        counted = [mic for mic in mics or [] if not (self._stuck(mic) and mic.state == "suspended" and not mic.linked)]
        return bool(counted) and all(mic.reads(True) for mic in counted)

    def _remember_unread(self, mics: List[Mic], written: Any) -> None:
        """Which of the nodes just told still do not read muted without being at work (and forget those gone)."""
        for mic in mics:
            if mic.identity in written:
                if mic.settled or mic.state == "running":
                    self._unread.pop(mic.identity, None)
                else:
                    self._unread[mic.identity] = (mic.flags, self._clock())
        here = {mic.identity for mic in mics}
        self._unread = {identity: told for identity, told in self._unread.items() if identity in here}

    def _write(self, uid: int, command: List[str], deadline: float, opening: bool) -> None:
        """Run a command that changes a microphone. For a hold's unmute, one that opens is not run once an alarm has
        taken the lamp since the hold was judged, and an alarm that came while it ran counts as well: `_Covered`."""
        guarded = opening and self._guard is not None
        if guarded and self._alarms != self._guard:
            raise _Covered
        self._tool(uid, command, deadline)
        if guarded and self._alarms != self._guard:
            raise _Covered

    def _note_open(self, mics: Optional[List[Mic]]) -> Optional[List[Mic]]:
        """A reading taken while unmuting: remembers whether it showed a microphone open that the first reading of
        this push did not (one that nothing records from can read open all along, and shows nothing)."""
        if any(mic.reads(False) and mic.identity not in self._was_open for mic in mics or []):
            self._opened = True
        return mics

    def _push(self, muted: bool) -> bool:
        """Make the microphones muted, or not, and say whether a reading shows them so. What `off` says follows the
        readings; while unmuting only the last one counts."""
        self._idle = False
        self._opened = False
        if not muted:
            self._claim(False)                  # nothing says muted while the microphone is being opened
        deadline = self._clock() + PUSH_SECONDS
        uid = self.owner()
        if uid is None:
            self._claim(False)
            return False
        mics = self._read(uid, deadline)
        self._was_open = {mic.identity for mic in mics or [] if mic.reads(False)}
        if muted:
            silent = self._silent(mics)
            if self._held and mics and not silent:
                log.warning("a microphone is not muted any more (a restart of PipeWire?): muting it again")
            self._claim(silent)                 # a node found open ends what was said before anything else is done
        if not mics:
            self._claim(False)
            return False
        todo = mics
        if muted:
            now = self._clock()
            todo = [mic for mic in mics if not mic.settled
                    and not (self._stuck(mic) and now - self._unread[mic.identity][1] < RETELL_SECONDS)]
            if not todo:
                silent = self._silent(mics)
                self._idle = not silent
                return silent
        # The card first: it keeps the mute for the next start, and tells the node of it.
        for mic in todo:
            self._write(uid, ["wpctl", "set-mute", str(mic.id), "1" if muted else "0"], deadline, not muted)
        again = self._read(uid, deadline)
        if not muted:
            self._note_open(again)
        if muted:
            self._claim(self._silent(again))    # open now, or not to be read: no longer said to be muted
        mics = again or mics
        # Then any node the card did not reach: `set-mute` says nothing to it when the card has not changed.
        written = {mic.identity for mic in todo}
        for mic in mics:
            if mic.identity in written and not (muted and mic.reads(True)):
                log.debug("%s: telling the node itself", mic.name)
                self._write(uid, ["pw-cli", "set-param", str(mic.id), "Props", mic.params(muted)], deadline, not muted)
        after = self._read(uid, deadline)       # `pw-cli` can succeed having changed nothing: only a reading tells
        if not muted:
            self._note_open(after)
        if after and not all(self._as_asked(mic, muted) for mic in after if mic.identity in written):
            if muted:
                self._claim(self._silent(after))    # a node read open ends what was said now, not after the wait
            self._sleep(SETTLE_SECONDS)
            after = self._read(uid, deadline)
        if muted:
            if after is not None:
                self._remember_unread(after, written)
            silent = self._silent(after)
            self._claim(silent)
            return silent
        self._note_open(after)
        if self._opened:
            self._guard = None          # a microphone was open: no alarm from here on has anything to take back
        done = bool(after) and all(self._as_asked(mic, False) for mic in after or [])
        self._claim(bool(after) and all(mic.reads(True) for mic in after or []))
        return done

    @staticmethod
    def _as_asked(mic: Mic, muted: bool) -> bool:
        # An open node whose card still says muted would come back muted at the next start: not done yet.
        return mic.reads(muted) and (muted or mic.route_mute is not True)
