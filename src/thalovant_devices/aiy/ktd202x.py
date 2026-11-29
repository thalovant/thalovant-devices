# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-FileCopyrightText: 2018 Google Inc.
# SPDX-License-Identifier: Apache-2.0
#
# The register conversions (`_tflash_reg`, `_pwm1_reg`, `_trise_tfall_reg`), the pattern's limits and the blink
# and breathe shapes are adapted from src/aiy/leds.py of google/aiyprojects-raspbian, Apache License 2.0.
# Changed by Thalovant, 2026.
"""The RGB LED in the AIY Voice Bonnet's button: a KTD2026 driven through sysfs.

The Bonnet's kernel driver exposes `/sys/class/leds/ktd202x:led1/device/` with a `reset` file and a
`registers` file. A line such as `led1=255;ch1_enable=2;` writes registers: `ledN` is the channel's
brightness (N is 1 red, 2 green, 3 blue), `chN_enable` is 0 off, 1 on, 2 follow the pattern, and
`tflash`, `pwm1`, `trise`, `tfall` define the pattern: the length of a flash, its share of the
time lit, and the fade in and out. That is all `aiy.leds` ever did, and it is all this does, so
the `aiy` package (and the RPi.GPIO it drags in) is not needed.

The OVOS plugin built its colour with `eval("Color.{}".format(name))` from a settings file; here
a colour is a validated `(r, g, b)`.
"""

from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

log = logging.getLogger("thalovant.devices.aiy.ktd202x")

OFF, ON, PATTERN = 0, 1, 2
Rgb = Tuple[int, int, int]


def _tflash_reg(duration_ms: float) -> int:
    if duration_ms <= 128:
        return 0
    if duration_ms <= 384:
        return 1
    return min(int(round(duration_ms / 128)) - 2, 126)


def _pwm1_reg(percent: float) -> int:
    return int(round(256.0 * percent))


def _trise_tfall_reg(duration_ms: float) -> int:
    if duration_ms <= 1.5:
        return 0
    return min(int(round(duration_ms / 96)), 15)


def pattern_command(period_ms: float, on_percent: float, rise_ms: float = 0.0, fall_ms: float = 0.0) -> str:
    """The register line for a blink (rise = fall = 0) or a breath (fades)."""
    if not (0.0 <= on_percent <= 0.996):
        raise ValueError("on_percent is 0 to 0.996")
    return "tflash=%d;pwm1=%d;trise=%d;tfall=%d;" % (
        _tflash_reg(period_ms), _pwm1_reg(on_percent), _trise_tfall_reg(rise_ms), _trise_tfall_reg(fall_ms))


def breathe(period_ms: float) -> str:
    return pattern_command(period_ms, 0.3, period_ms * 0.3, period_ms * 0.3)


def blink(period_ms: float) -> str:
    return pattern_command(period_ms, 0.5)


def channels_command(rgb: Rgb, state: int) -> str:
    out = ""
    for index, value in enumerate(rgb, start=1):
        value = max(0, min(255, int(value)))
        out += "led%d=%d;ch%d_enable=%d;" % (index, value, index, state)
    return out


class Ktd202x:
    """The lamp. Every write is one line to one file, and a failed write is logged, never raised."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._last: Optional[Tuple[str, str]] = None

    def installed(self) -> bool:
        return os.path.isdir(self.device)

    def _write(self, name: str, text: str) -> bool:
        try:
            with open(os.path.join(self.device, name), "w", encoding="ascii") as handle:
                handle.write(text)
            return True
        except OSError as error:
            log.warning("could not write the LED driver (%s): %s", name, error)
            return False

    def reset(self) -> None:
        self._last = None
        self._write("reset", "1")

    def off(self) -> bool:
        return self.apply(None, (0, 0, 0), OFF)

    def apply(self, pattern: Optional[str], rgb: Rgb, state: int) -> bool:
        """Set a pattern (or None) and the three channels. A repeat of what is already set is not written.
        Returns whether the chip took it; a write that failed is not remembered, so it is tried again."""
        key = (pattern or "", channels_command(rgb, state))
        if key == self._last:
            return True
        ok = True
        if pattern:
            ok = self._write("registers", pattern)
        ok = self._write("registers", key[1]) and ok
        self._last = key if ok else None
        return ok
