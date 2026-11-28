# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""What the Mark 1 knows of the household's alarms and timers.

The satellite's state file names only the next thing due, so the whole list is asked of its control port
(`GET /v1/alarms`): when the file says something about it changed, as an answer is said and when it is over, and now
and then (an alarm set from the app arrives without a conversation). Comparing one list with the next says what has just been set,
snoozed or cancelled, which the face confirms with a picture.

A satellite that cannot be asked leaves the file's next item, so a running timer still counts down.

One thing cannot be told apart: a satellite that has lost its own list and hears of one or two old alarms from the hub
shows them as just set.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from ..state import Snapshot

log = logging.getLogger("thalovant.devices.mark1.schedule")

#: Between two looks at the list when nothing says it changed.
REFRESH_SECONDS = 20.0
#: A due that moves by more than this is a different time, not rounding.
SAME_SECONDS = 2.0
#: An item this close to its due that leaves the list has rung or is about to: nobody cancelled it.
ENDING_SECONDS = 5.0
#: The furthest ahead an item is believed.
AHEAD_SECONDS = 400 * 86400.0
#: The hub's own copy of a snooze made on the satellite, under its own id or time, is this close to it (the
#: satellite's `ADOPT_SECONDS`): the same snooze, not news.
ADOPT_SECONDS = 90.0
#: More new items than this in one look is the satellite catching up with the hub, not somebody setting them.
MOST_NEWS = 2
WAITING = (None, "scheduled", "snoozed")


class Item(NamedTuple):
    kind: str                      # "alarm" or "timer"
    id: str
    due: float                     # seconds since the epoch
    state: str                     # "scheduled", "snoozed" or "ringing"
    duration: Optional[float]      # a timer's whole length, when the satellite says it


class News(NamedTuple):
    what: str                      # "set", "snoozed" or "cancelled"
    item: Item


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if -1e12 < number < 1e12 else None


def parse(raw: Any) -> Optional[Item]:
    """One of the satellite's items; None for a reminder, and for anything unreadable."""
    if not isinstance(raw, dict) or raw.get("kind") not in ("alarm", "timer"):
        return None
    due = _number(raw.get("due"))
    state = raw.get("state")
    if due is None or state not in WAITING + ("ringing",):
        return None
    duration = _number(raw.get("duration"))
    return Item(str(raw["kind"]), str(raw.get("id", "")), due, state or "scheduled",
                duration if duration is not None and duration > 0 else None)


def _in_a_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="thalovant-devices-schedule", daemon=True).start()


class Schedule:
    """The list as last heard, refreshed without ever making the face wait."""

    def __init__(self, fetch: Optional[Callable[[], Optional[list]]] = None,
                 *, run: Callable[[Callable[[], None]], None] = _in_a_thread) -> None:
        """`fetch()` returns the satellite's items, or None when it cannot; it may block, so `run` calls it
        elsewhere. None: only the state file is read."""
        self.fetch = fetch
        self._run = run
        self._lock = threading.Lock()
        self._busy = False
        self._again = False
        self._answer: Optional[Tuple[Optional[list]]] = None
        self._items: Optional[Dict[Tuple[str, str], Item]] = None
        self._next = 0.0
        self._signature: Any = None
        self._state = ""

    def tick(self, snap: Snapshot, now: float, wall: float) -> Optional[News]:
        """Look again if it is time, and say what the newest list changed (if anything)."""
        if not snap.alive:
            # A stopped satellite has nothing; what it says when it is back is where things stand, not news.
            self._items, self._signature, self._state = None, None, snap.state
            with self._lock:
                self._answer = None
            return None
        signature = tuple(None if item is None else (item.get("kind"), item.get("id"), item.get("due"), item.get("state"))
                          for item in (snap.alarm_next, snap.alarm_ringing))
        # Once when the answer is being said (what was asked for exists by then), and once when it is over.
        turned = self._state not in ("", snap.state) and snap.state in ("speaking", "listening")
        if signature != self._signature or turned or now >= self._next:
            self._signature = signature
            self._next = now + REFRESH_SECONDS
            self._ask()
        self._state = snap.state
        with self._lock:
            answer, self._answer = self._answer, None
        if answer is None:
            return None
        if answer[0] is None:
            self._items = None
            return None
        items = {(item.kind, item.id): item for item in (parse(raw) for raw in answer[0]) if item is not None}
        before, self._items = self._items, items
        return None if before is None else self._compare(before, items, wall)

    @staticmethod
    def _compare(before: Dict[Tuple[str, str], Item], after: Dict[Tuple[str, str], Item], wall: float) -> Optional[News]:
        news: List[News] = []
        #: Snoozes that left the list: a new item close to one is the same snooze under the hub's name.
        renamed = {key: old for key, old in before.items() if key not in after and old.state == "snoozed"}
        for key, item in after.items():
            old = before.get(key)
            if item.state == "ringing" or item.due <= wall:
                continue
            if old is None:
                twin = next((k for k, o in renamed.items()
                             if o.kind == item.kind and abs(o.due - item.due) <= ADOPT_SECONDS), None)
                if twin is not None:
                    del renamed[twin]
                    continue
                news.append(News("snoozed" if item.state == "snoozed" else "set", item))
            elif old.state == "snoozed" and item.state != "snoozed" and abs(item.due - old.due) <= ADOPT_SECONDS:
                continue                                    # the hub's listing of the snooze, a little off
            elif item.state == "snoozed" and (old.state != "snoozed" or abs(item.due - old.due) > SAME_SECONDS):
                news.append(News("snoozed", item))
            elif abs(item.due - old.due) > SAME_SECONDS and old.state != "ringing" and old.due > wall + ENDING_SECONDS:
                news.append(News("set", item))             # moved; a repeating alarm moving on after its ring is not
        if len(news) > MOST_NEWS:
            return None
        if news:
            return max(news, key=lambda n: (n.what == "snoozed", -n.item.due))
        gone = [old for key, old in before.items()
                if key not in after and old.state != "ringing" and old.due > wall + ENDING_SECONDS
                and (old.state != "snoozed" or key in renamed)]
        return News("cancelled", gone[0]) if 0 < len(gone) <= MOST_NEWS else None

    def waiting(self, snap: Snapshot, wall: float) -> List[Item]:
        """The alarms and timers still to come, soonest first."""
        if not snap.alive:
            return []
        known = dict(self._items or {})
        named = parse(snap.alarm_next)
        if named is not None:
            known[(named.kind, named.id)] = named          # the file may be ahead of the last look
        return sorted((item for item in known.values()
                       if item.state in ("scheduled", "snoozed") and 0.0 < item.due - wall <= AHEAD_SECONDS),
                      key=lambda item: item.due)

    def _ask(self) -> None:
        if self.fetch is None:
            return
        with self._lock:
            if self._busy:
                self._again = True
                return
            self._busy = True
        self._run(self._work)

    def _work(self) -> None:
        while True:
            try:
                answer = self.fetch() if self.fetch else None
            except Exception as error:  # noqa: BLE001 - the next look tries again
                log.warning("could not ask for the alarms: %s", error)
                answer = None
            with self._lock:
                self._answer = (answer if isinstance(answer, list) else None,)
                if not self._again:
                    self._busy = False
                    return
                self._again = False
