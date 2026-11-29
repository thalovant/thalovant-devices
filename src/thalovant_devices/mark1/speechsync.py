# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The mouth that follows the voice: the satellite's speech timeline, read as a viseme.

When a satellite is started with `THALOVANT_SPEECH_SYNC_FILE=<path>` it keeps, while it speaks, a
small document describing the sound it is playing in 20 ms steps:

    {"schema": 1, "status": "playing" | "ended" | "cancelled", "anchor": <epoch seconds>,
     "updated": <epoch seconds>, "timing": "phoneme" | "acoustic",
     "frames": [{"at": s, "duration": s, "energy": 0..1, "viseme": 0..6 (phoneme timing only)}, ...]}

`anchor` is when the first frame is heard, so the frame to show *now* is the one whose `at` is
`now - anchor`. With phoneme timing each frame names the Mycroft mouth shape (0 to 6, the same
seven shapes the Mark 1 draws). Without it (a remote synthesiser sends none) the
shapes come from the words of the reply and the timing from the loudness: see `visemes`.

The document is private to the satellite's account and this reader only ever looks at it.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..files import read_regular
from . import visemes

log = logging.getLogger("thalovant.devices.mark1.speechsync")

#: A document whose `updated` is older than this is a finished or abandoned one.
FRESH_SECONDS = 2.0
MAX_BYTES = 1_500_000
#: Mouth shapes by loudness, for sound that has no phoneme timing: closed, barely open, open, wide open.
ENERGY_SHAPES = ((0.06, 4), (0.22, 6), (0.48, 2), (2.0, 0))
#: How far ahead of the sound the shape is chosen: the serial line and the LEDs take about this long.
LEAD_SECONDS = 0.06
#: An LED answers at once; this only covers the daemon's own step.
LAMP_LEAD_SECONDS = 0.02


def shape_for_energy(energy: float) -> int:
    for limit, shape in ENERGY_SHAPES:
        if energy < limit:
            return shape
    return 0


class SpeechSync:
    """Reads the timeline; `shape(now)` is the viseme to draw right now, or None."""

    def __init__(self, path: Any, *, wall: Callable[[], float] = time.time, lead: float = LEAD_SECONDS) -> None:
        """`path` is a path, or a function that says where the file is now (None: there is none)."""
        self._where = path if callable(path) else (lambda: path)
        self._wall = wall
        self.lead = float(lead)
        self._signature: Optional[tuple] = None
        self._doc: Dict[str, Any] = {}
        self._starts: List[float] = []
        self.rate = visemes.DEFAULT_RATE                     # learnt from the replies that finish
        self._plan: Optional[tuple] = None                   # ((signature, text), words, timeline)
        self._learnt: Optional[str] = None
        self._loud: Optional[tuple] = None

    @property
    def path(self) -> Optional[Path]:
        found = self._where()
        return Path(found) if found else None

    def level(self, lead: float = LAMP_LEAD_SECONDS) -> Optional[float]:
        """How loud the voice is at this instant, 0 to 1 against its own loud parts; 0 before the first sound and in
        the gaps; None when nothing being spoken is described. For a lamp that moves with the voice (`lead` seconds
        ahead of the sound; the mouth asks with its own)."""
        if not self.active():
            return None
        anchor = self._doc.get("anchor")
        if isinstance(anchor, bool) or not isinstance(anchor, (int, float)) or not self._starts:
            return None
        if self._loud is None or self._loud[0] != self._signature:
            energies = sorted(f.get("energy") for f in self._doc["frames"]
                              if isinstance(f.get("energy"), (int, float)) and not isinstance(f.get("energy"), bool))
            self._loud = (self._signature, max(0.05, energies[int(0.95 * (len(energies) - 1))]) if energies else None)
        loud = self._loud[1]
        if loud is None:
            return None
        t = self._wall() - float(anchor) + lead
        if t < self._starts[0]:
            return 0.0
        low, high = 0, len(self._starts) - 1
        while low < high:
            mid = (low + high + 1) // 2
            if self._starts[mid] <= t:
                low = mid
            else:
                high = mid - 1
        frame = self._doc["frames"][low]
        energy, duration = frame.get("energy"), frame.get("duration")
        if isinstance(energy, bool) or not isinstance(energy, (int, float)):
            return None
        if isinstance(duration, (int, float)) and t > self._starts[low] + float(duration) + 0.25:
            return 0.0
        return max(0.0, min(1.0, float(energy) / loud))

    def _load(self) -> None:
        if self.path is None:
            self._doc = {}
            return
        try:
            info = self.path.stat()
        except OSError:
            self._signature, self._doc, self._starts = None, {}, []
            return
        signature = (info.st_mtime_ns, info.st_size, info.st_ino)
        if signature == self._signature:
            return
        self._signature = signature
        if info.st_size <= 0 or info.st_size > MAX_BYTES:
            self._doc, self._starts = {}, []
            return
        try:
            # A number of many digits is read as a float: as an integer it can be too large to compute with.
            doc = json.loads(read_regular(self.path, MAX_BYTES).decode("utf-8"),
                             parse_int=lambda digits: int(digits) if len(digits) < 16 else float(digits))
        except (OSError, ValueError, UnicodeError, RecursionError, MemoryError):
            return                        # half-written: keep the last good one
        frames = doc.get("frames") if isinstance(doc, dict) else None
        if not isinstance(frames, list):
            self._doc, self._starts = {}, []
            return
        starts: List[float] = []
        for frame in frames:
            at = frame.get("at") if isinstance(frame, dict) else None
            if isinstance(at, bool) or not isinstance(at, (int, float)):
                self._doc, self._starts = {}, []
                return
            starts.append(float(at))
        self._doc, self._starts = doc, starts

    def active(self) -> bool:
        """Is the satellite playing speech it is describing right now?"""
        self._load()
        doc = self._doc
        if doc.get("status") != "playing":
            return False
        updated = doc.get("updated")
        if isinstance(updated, bool) or not isinstance(updated, (int, float)):
            return False
        return 0.0 <= self._wall() - float(updated) <= FRESH_SECONDS

    def _timeline(self, text: str) -> Optional[tuple]:
        """The shapes for every frame of the sound described so far, for `text`; remade only when either changes."""
        key = (self._signature, text)
        if self._plan is None or self._plan[0] != key:
            starts, durations, energies = [], [], []
            for at, frame in zip(self._starts, self._doc.get("frames") or []):
                energy, duration = frame.get("energy"), frame.get("duration")
                if isinstance(energy, bool) or not isinstance(energy, (int, float)):
                    return None
                if isinstance(duration, bool) or not isinstance(duration, (int, float)):
                    duration = 0.02
                starts.append(at)
                durations.append(float(duration))
                energies.append(float(energy))
            words = visemes.script(text)
            self._plan = (key, words, visemes.align(starts, durations, energies, words, self.rate))
        return self._plan

    def present(self) -> bool:
        """Does this satellite describe its speech at all? (It has written the file at least once.)"""
        return exists(self.path)

    def finish(self, text: str) -> None:
        """A reply is over: measure how fast the voice went through its words, once per reply."""
        self._load()
        identifier = self._doc.get("id")
        if not text or not identifier or identifier == self._learnt:
            return
        plan = self._timeline(text)
        if plan is not None:
            self._learnt = identifier
            self.rate = visemes.measured_rate(plan[1], plan[2].voiced_seconds, self.rate)

    def shape(self, text: str = "") -> Optional[int]:
        """The mouth shape for this instant (0..6), or None when there is nothing to follow. With the reply's
        `text`, a timeline that has no phoneme times takes its shapes from the words."""
        if not self.active():
            return None
        doc = self._doc
        anchor = doc.get("anchor")
        if isinstance(anchor, bool) or not isinstance(anchor, (int, float)):
            return None
        t = self._wall() - float(anchor)
        starts = self._starts
        if not starts or t < starts[0]:
            return 4                                   # before the first sound: lips closed
        # The last frame that has started (the list is in time order, as the satellite writes it).
        low, high = 0, len(starts) - 1
        while low < high:
            mid = (low + high + 1) // 2
            if starts[mid] <= t:
                low = mid
            else:
                high = mid - 1
        frame = doc["frames"][low]
        duration = frame.get("duration")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and t > starts[low] + float(duration) + 0.25:
            return 4                                   # a gap in the timeline: between sentences
        viseme = frame.get("viseme")
        if isinstance(viseme, int) and not isinstance(viseme, bool) and 0 <= viseme <= 6:
            return viseme
        if text:
            plan = self._timeline(text)
            if plan is not None:
                found = visemes.lookup(starts, plan[2], t + self.lead)
                if found is not None:
                    return found
        energy = frame.get("energy")
        if isinstance(energy, bool) or not isinstance(energy, (int, float)):
            return None
        return shape_for_energy(float(energy))


def default_path(state_dir: Path) -> Path:
    """Where the installer points the satellite's timeline, beside its other files."""
    return Path(state_dir) / "speech-sync.json"


def exists(path: Optional[Path]) -> bool:
    return bool(path) and os.path.exists(str(path))
