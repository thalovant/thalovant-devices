# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The Google AIY Voice Bonnet v2: its button, and the RGB LED inside it.

    thalovant-devices run aiy

Replaces `ovos-phal-plugin-aiy-v2`. The LED lights from the wake word until the turn ends (steady while it
hears you, then pulsing while it thinks and breathing while it speaks; see `indicator`); the button asks the satellite to listen, as the plugin's `button_event` did.
Held for `mute_hold_seconds` (3) it mutes the microphone, held again it unmutes it (`mute.py`). The lamp is solid only
while the microphone is read to be muted; a mute that does not hold flashes. A hold unmutes only where the lamp was
solid before the button went down; otherwise it mutes. A mute from the dashboard is shown the same way and lifted by
the same hold.
A Voice HAT (the first kit) has no RGB driver: the button's lamp is then a plain LED on GPIO 25.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

from ..config import Section
from ..lamps import DeviceError, IndicatorService, MulticolorLamp, PwmLamp, RgbLamp, main_for
from ..mark1.speechsync import SpeechSync
from ..mute import KEEP_DIR, MicMute, satellite_instance
from .ktd202x import Ktd202x

log = logging.getLogger("thalovant.devices.aiy")

BOUNCE_SECONDS = 0.08
#: Where this daemon says what its light can show (the unit's RuntimeDirectory).
SHOWS_PATH = "/run/thalovant-aiy/shows.json"
#: The LED driver is loaded by the kernel a moment after boot; an `auto` daemon that starts first waits this long for it.
DRIVER_WAIT_SECONDS = 60.0


def wait_for_driver(driver: Ktd202x, seconds: float, *, sleep=time.sleep, monotonic=time.monotonic,
                    also: Any = lambda: False) -> bool:
    end = monotonic() + seconds
    while not (driver.installed() or also()):
        if monotonic() >= end:
            return False
        sleep(2.0)
    return True


def _owner(state_path: Any) -> Optional[int]:
    """The account the satellite runs as: whoever owns its state file."""
    try:
        path = state_path() if callable(state_path) else state_path
        return os.stat(path).st_uid
    except (OSError, TypeError):
        return None


def _beside(state_path: Any, name: str) -> Optional[Path]:
    """A file in the satellite's state folder."""
    try:
        return Path(state_path() if callable(state_path) else state_path).parent / name
    except (OSError, TypeError):
        return None


def build(cfg: Section, state_path: Any, control_path: Any) -> Optional[IndicatorService]:
    driver = Ktd202x(cfg.sysfs)
    if cfg.enabled == "auto":
        wait_for_driver(driver, DRIVER_WAIT_SECONDS,   # (read at call time, so a test can shorten it)
                        also=lambda: MulticolorLamp.installed(cfg.multicolor))
    if driver.installed():
        driver.reset()
        lamp: Any = RgbLamp(driver, brightness=cfg.brightness, thinking_color=cfg.thinking_color,
                            speaking_color=cfg.speaking_color)
        log.info("AIY Voice Bonnet: RGB button LED at %s", cfg.sysfs)
    elif MulticolorLamp.installed(cfg.multicolor):
        lamp = MulticolorLamp(cfg.multicolor, brightness=cfg.brightness, thinking_color=cfg.thinking_color,
                              speaking_color=cfg.speaking_color)
        log.info("AIY Voice Bonnet: RGB button LED at %s (Linux multicolor LED)", cfg.multicolor)
    elif cfg.enabled == "true":
        # A Voice HAT (the first kit) has no RGB driver, and nothing here can tell its LED pin from any
        # other: so the pin is only driven when somebody has said that this is the board.
        try:
            lamp = PwmLamp.on_pin(cfg.led_gpio, brightness=cfg.brightness)
        except Exception as error:  # noqa: BLE001 - no gpiozero, no pin factory
            raise DeviceError("cannot drive the button LED on GPIO %s (%s)" % (cfg.led_gpio, error)) from error
        log.info("AIY Voice HAT: single-colour button LED on GPIO %d", cfg.led_gpio)
    else:
        log.info("no AIY Voice Bonnet here (no LED driver at %s); set aiy.enabled: true for a Voice HAT", cfg.sysfs)
        return None
    voice = SpeechSync(lambda: _beside(state_path, "speech-sync.json")) if cfg.follow_audio else None
    service = IndicatorService(cfg, lamp, state_path, control_path, button_action=cfg.button, voice=voice)
    service.shows = Path(SHOWS_PATH)
    if cfg.mute_hold_seconds > 0 and cfg.button != "none":      # "none": the button's pin is not ours
        service.mute = MicMute(lambda: _owner(state_path), Path(KEEP_DIR) / "mute-aiy", tell=service.actions.mic,
                               satellite=lambda: satellite_instance(control_path), lift=service.actions.lift_mic)
        service.mute.drawn(False)                       # there is a lamp, and it has not said muted yet
    if cfg.button != "none":
        try:
            from gpiozero import Button

            button = Button(cfg.button_gpio, pull_up=True, bounce_time=BOUNCE_SECONDS,
                            hold_time=cfg.mute_hold_seconds or 1.0)
            if service.mute is not None:
                button.when_pressed = service.button_down
                button.when_held = service.button_held
                button.when_released = service.button_up
            else:
                button.when_pressed = service.press
            service._button = button            # keep it alive: gpiozero stops watching a pin whose object is collected
        except Exception as error:  # noqa: BLE001
            log.error("cannot watch the button on GPIO %s (%s): the LED will work, the button will not", cfg.button_gpio, error)
    return service


def main(config_path: Optional[Path] = None, verbose: bool = False) -> int:
    return main_for("aiy", build, config_path, verbose)
