# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""A faceplate to test against: the Mark 1's firmware, ported (ovos-virtual-mark1), on a clock we move.

`Bench` wires a `Director` to a virtual Arduino. Lines the director sends are executed at once, and
`advance()` moves the director's clock and the firmware's together, so a test can say "after two
seconds of speaking the mouth shows this" and look at the LEDs, not at strings.
"""

from __future__ import annotations

import random
import sys
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    from ovos_virtual_mark1.arduino import VirtualArduino
    from ovos_virtual_mark1.clock import ManualClock
    HAVE_FIRMWARE = True
except ImportError:  # the oracle is a dev dependency
    HAVE_FIRMWARE = False
    VirtualArduino = ManualClock = None  # type: ignore

from thalovant_devices import config, state
from thalovant_devices.mark1 import protocol
from thalovant_devices.mark1.bitmap import Bitmap
from thalovant_devices.mark1.director import Director

needs_firmware = unittest.skipUnless(HAVE_FIRMWARE, "ovos-virtual-mark1 is not installed")


def pack(rgb):
    return (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]


class FakeActions:
    def __init__(self) -> None:
        self.calls: List[tuple] = []

    def press(self): self.calls.append(("press",))
    def listen(self): self.calls.append(("listen",))
    def stop(self): self.calls.append(("stop",))
    def stop_alarm(self): self.calls.append(("stop_alarm",))
    def volume(self, delta): self.calls.append(("volume", delta))


class FakeSystem:
    def __init__(self) -> None:
        self.calls: List[tuple] = []

    def reboot(self): self.calls.append(("reboot",))
    def shutdown(self): self.calls.append(("shutdown",))
    def ssh(self, enable): self.calls.append(("ssh", enable))
    def run(self, command): self.calls.append(("run", command))


class BenchLink:
    """The link, with the wire replaced by the firmware: a line is executed the moment it is sent."""

    connected = True

    def __init__(self, bench: "Bench") -> None:
        self.bench = bench
        self.sent: List[str] = []
        self.writes = 0

    def send(self, line: str, *, key: Optional[str] = None, extra: float = 0.0) -> None:
        assert "\n" not in line and "\r" not in line, "a line is one command: %r" % line
        assert len(line) <= protocol.MAX_LINE, "line too long for the faceplate: %r" % line
        self.sent.append(line)
        self.writes += 1
        self.bench.arduino.handle_line(line)

    fast = False

    def drop_pending(self, prefix: str = "") -> int:
        return 0


def doc(state_name: str = "listening", **extra: Any) -> Dict[str, Any]:
    """A state document as the satellite writes it, with `extra` keys laid over it."""
    document: Dict[str, Any] = {
        "schema": 1, "state": state_name, "since": 1.0, "updated": 2.0,
        "hub": {"connected": True, "host": "hub", "name": "Hub", "changed": None, "error": None},
        "last_utterance": None, "last_reply": None, "listening": None,
        "wake_word": "thalovant", "languages": ["en-US"], "clock": None,
        "alarms": {"ringing": None, "next": None, "paused": False},
        "display": {"current": None}, "media": {"playing": None},
        "music": {"now_playing": None, "volume_event": None},
        "notifications": {"count": 0, "unread": 0, "items": []},
        "volume": {"level": 50, "muted": False, "percent": 50},
    }
    document.update(extra)
    return document


class Bench:
    def __init__(self, *, mark1: Optional[Dict[str, Any]] = None, local: Optional[datetime] = None,
                 sync: Any = None, seed: int = 7) -> None:
        self.t = 1000.0
        self.clock = ManualClock(0)
        self.arduino = VirtualArduino(clock=self.clock)
        self.link = BenchLink(self)
        self.actions = FakeActions()
        self.system = FakeSystem()
        self.local = local or datetime(2026, 11, 22, 14, 30, 0)
        cfg, problems = config.validate({"mark1": mark1 or {}})
        assert not problems, problems
        self.cfg = cfg.mark1
        self.saved: List[int] = []
        self.director = Director(self.cfg, self.link, self.actions, now=lambda: self.t, local_time=lambda: self.local,
                                 rng=random.Random(seed), sync=sync, system=self.system,
                                 save_level=self.saved.append, trusted=lambda: True)
        self.serial = 0
        self.last_snap: Optional[state.Snapshot] = None
        self.director.handle("connect", protocol.Event("connect"), self.t)
        self.director.handle("boot", protocol.Event(protocol.BOOT, "1.4.2"), self.t)

    def snap(self, state_name: str = "listening", *, alive: bool = True, **extra: Any) -> state.Snapshot:
        self.serial += 1
        self.last_snap = state.parse(doc(state_name, **extra), alive=alive, serial=self.serial)
        return self.last_snap

    def advance(self, seconds: float, snap: Optional[state.Snapshot] = None) -> None:
        snap = snap or self.last_snap or self.snap()
        end = self.t + seconds - 1e-9
        while self.t < end:
            self.arduino.outbox.clear()
            self.director.tick(snap, self.t)
            self.clock.advance(50)
            self.arduino.tick()
            self.t += 0.05

    # -- looking at the LEDs ----------------------------------------------------------------------

    def mouth(self) -> List[str]:
        return self.arduino.mouth.matrix.rows()

    def mouth_bitmap(self) -> Bitmap:
        return Bitmap.from_rows(self.mouth(), on="1")

    def eye_colours(self) -> set:
        return set(self.arduino.eyes.pixels)

    def mouth_state(self) -> str:
        return self.arduino.mouth.state.value


def lit(rows: List[str]) -> int:
    return sum(row.count("1") for row in rows)
