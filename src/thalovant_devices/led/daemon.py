# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""A plain LED on a GPIO pin that shows the assistant is listening.

    thalovant-devices run led

Replaces `ovos-phal-plugin-ww-led`. Set `led.gpio` to the pin (BCM numbering) the LED is wired to.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from ..config import Section
from ..lamps import DeviceError, IndicatorService, PwmLamp, main_for
from ..mark1.speechsync import SpeechSync

log = logging.getLogger("thalovant.devices.led")

#: Where this daemon says what its light can show (the unit's RuntimeDirectory).
SHOWS_PATH = "/run/thalovant-led/shows.json"


def build(cfg: Section, state_path: Any, control_path: Any) -> Optional[IndicatorService]:
    if cfg.gpio is None:
        if cfg.enabled == "true":
            log.error("led.gpio is not set: which pin is the LED on?")
        else:
            log.info("led.gpio is not set: no LED to drive")
        return None
    try:
        lamp = PwmLamp.on_pin(cfg.gpio, active_high=cfg.active_high, brightness=cfg.brightness)
    except Exception as error:  # noqa: BLE001 - no gpiozero, no permission, a pin another driver holds
        raise DeviceError("cannot drive an LED on GPIO %s (%s)" % (cfg.gpio, error)) from error
    log.info("wake-word LED on GPIO %d", cfg.gpio)
    def timeline() -> Optional[Path]:
        try:
            return Path(state_path() if callable(state_path) else state_path).parent / "speech-sync.json"
        except (OSError, TypeError):
            return None

    service = IndicatorService(cfg, lamp, state_path, control_path,
                               voice=SpeechSync(timeline) if cfg.follow_audio else None)
    service.shows = Path(SHOWS_PATH)
    return service


def main(config_path: Optional[Path] = None, verbose: bool = False) -> int:
    return main_for("led", build, config_path, verbose)
