# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""What the idle mouth shows in turn: the time, the date, and the temperature outside.

The temperature comes from the hub's own weather skill. Any weather card the satellite shows (somebody asked) is
remembered; and every `weather_every_minutes`, while the room is quiet and in the day, the daemon asks the weather
question itself, silently. The satellite goes through a turn for that (the faceplate does not show it), keeps it in
its history, and it counts as one of the hub's questions.
"""

from __future__ import annotations

import datetime
import logging
import threading
from typing import Any, Callable, Optional, Tuple

log = logging.getLogger("thalovant.devices.mark1.info")

DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
#: A temperature older than this is no longer shown.
WEATHER_FRESH_SECONDS = 3 * 3600.0
#: How long after its answer the satellite's state may still carry what our own question wrote.
SETTLE_SECONDS = 3.0
#: A question nobody answered within this is over.
ASK_TIMEOUT_SECONDS = 20.0
#: After a failure the next question waits at least this long.
RETRY_SECONDS = 600.0


def date_text(day: datetime.date) -> str:
    """`THU 26`: short enough to stand still on the mouth."""
    return "%s %d" % (DAYS[day.weekday()], day.day)


class Weather:
    """The last temperature heard of, and the quiet question that renews it."""

    def __init__(self, ask: Optional[Callable[[str], bool]], *, question: str, every_minutes: float,
                 monotonic: Callable[[], float]) -> None:
        """`ask(question)` puts it to the satellite without a word being spoken and returns whether it answered; it
        may take seconds, so it is called on a thread of its own. None: never ask."""
        self._ask = ask
        self.question = question
        self.every = max(0.0, float(every_minutes)) * 60.0
        self._mono = monotonic
        self._value: Optional[Tuple[str, str, float]] = None
        self._next = 0.0
        self._asking_until = 0.0
        self._worker: Optional[threading.Thread] = None

    def heard(self, temperature: str, icon: str, now: float) -> None:
        """A weather card was seen: keep it."""
        self._value = (temperature, icon, now)
        self._next = max(self._next, now + self.every)

    def current(self, now: float) -> Optional[Tuple[str, str]]:
        if self._value is None or now - self._value[2] > WEATHER_FRESH_SECONDS:
            return None
        return self._value[0], self._value[1]

    def asking(self, now: float) -> bool:
        """Is what the satellite is doing now (or just wrote) our own question?"""
        return now < self._asking_until

    def maybe_ask(self, now: float, *, quiet: bool) -> bool:
        """Ask, if it is time and the room is quiet. Returns whether a question went out."""
        if self._ask is None or self.every <= 0 or not quiet or now < self._next or self.asking(now):
            return False
        if self._worker is not None and self._worker.is_alive():
            return False
        self._next = now + max(self.every, RETRY_SECONDS)
        self._asking_until = now + ASK_TIMEOUT_SECONDS
        self._worker = threading.Thread(target=self._run, name="thalovant-devices-weather", daemon=True)
        self._worker.start()
        return True

    def _run(self) -> None:
        try:
            answered = bool(self._ask(self.question)) if self._ask else False
        except Exception as error:  # noqa: BLE001 - tried again at the next turn
            log.warning("could not ask for the weather: %s", error)
            answered = False
        if not answered:
            log.info("no weather this time")
        self._asking_until = self._mono() + SETTLE_SECONDS
