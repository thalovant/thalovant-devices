# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The lamps and the loop that drives them, shared by the AIY Bonnet and the plain GPIO LED."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from . import indicator
from .aiy import ktd202x
from .config import Section
from .control import Actions, ControlClient
from .files import SHOWS_EVERY, remove_shows, write_shows
from .runtime import Stopper, nothing_to_do, run_loop, setup_logging
from .state import Snapshot, StateReader, timer_remaining

log = logging.getLogger("thalovant.devices.lamps")


def in_night(local: datetime, start: str, end: str) -> bool:
    """Is `local` between the two "HH:MM" times, which may span midnight?"""
    def minutes(text: str) -> int:
        hour, minute = str(text).split(":", 1)
        return int(hour) * 60 + int(minute)

    now, first, last = local.hour * 60 + local.minute, minutes(start), minutes(end)
    return first <= now < last if first <= last else now >= first or now < last


class DeviceError(RuntimeError):
    """The device is there (or was said to be) and cannot be driven: a failure, not "nothing to do"."""

Rgb = Tuple[int, int, int]


def _scale(brightness: float, mode: str) -> float:
    """The share of full power the configured brightness leaves `mode`."""
    if mode in (indicator.MUTED, indicator.MUTED_FIND, indicator.MIC_OPEN):
        return max(brightness, indicator.MIC_LEAST)
    return brightness


class PwmLamp:
    """A single LED on a GPIO pin, dimmed by software PWM (gpiozero)."""

    #: Brightness is all it has to tell one thing from another.
    one_colour = True

    def __init__(self, device: Any, *, brightness: float = 1.0) -> None:
        self.device = device
        self.scale = max(0.0, min(1.0, float(brightness)))
        self._value = -1.0

    @classmethod
    def on_pin(cls, pin: int, *, active_high: bool = True, brightness: float = 1.0) -> "PwmLamp":
        from gpiozero import PWMLED  # imported late: tests and a Pi with no LED never need it

        return cls(PWMLED(pin, active_high=active_high, initial_value=0), brightness=brightness)

    def show(self, mode: str, t: float, *, pulse: bool, color: Rgb, fade_from: float = 0.0,
             level: Optional[float] = None, tint: Optional[Rgb] = None, dim: float = 1.0,
             urgent: bool = False, steady: bool = False) -> bool:
        if level is None:
            level = indicator.brightness(mode, t, pulse=pulse, fade_from=fade_from)
        value = round(indicator.duty(level) * _scale(self.scale, mode), 3)
        if mode == indicator.MUTED_FIND:
            value = max(value, 0.001)                     # a muted light never goes dark
        if value != self._value:
            self.device.value = value
            self._value = value
        return True

    def close(self) -> None:
        try:
            self.device.value = 0
            self.device.close()
        except Exception:  # noqa: BLE001
            pass


class RgbLamp:
    """The AIY Bonnet's button LED, using the driver's own patterns so the lamp keeps breathing smoothly with no help from us."""

    def __init__(self, driver: ktd202x.Ktd202x, *, brightness: float = 1.0,
                 thinking_color: Rgb = indicator.THINK_RGB, speaking_color: Rgb = indicator.SPEAK_RGB) -> None:
        self.driver = driver
        self.scale = max(0.0, min(1.0, float(brightness)))
        self.thinking_color = thinking_color
        self.speaking_color = speaking_color
        self._mode: Optional[tuple] = None
        self._dim = 1.0                           # the share of full power night leaves a quiet signal
        self._shown_as = indicator.OFF            # what the write under way is for

    def _scaled(self, rgb: Rgb, factor: float = 1.0) -> Rgb:
        k = _scale(self.scale, self._shown_as) * factor * self._dim
        return (int(rgb[0] * k), int(rgb[1] * k), int(rgb[2] * k))

    def _signal(self, mode: str, urgent: bool) -> Rgb:
        """A blinking signal's colour at the strength this lamp gives it."""
        rgb, strength = {indicator.OFFLINE: (indicator.OFFLINE_RGB, 0.5),
                         indicator.NOTIFY: (indicator.NOTIFY_RGB, indicator.duty(indicator.NOTIFY_BRIGHTNESS)),
                         indicator.TIMER: (indicator.TIMER_RGB, 0.9 if urgent else 0.3),
                         indicator.ERROR: (indicator.ERROR_RGB, 1.0)}[mode]
        return self._scaled(rgb, strength)

    def show(self, mode: str, t: float, *, pulse: bool, color: Rgb, fade_from: float = 0.0,
             level: Optional[float] = None, tint: Optional[Rgb] = None, dim: float = 1.0,
             urgent: bool = False, steady: bool = False) -> bool:
        # The chip makes its own patterns, so `t`, `fade_from` and `tint` say nothing here, and `level` only for the
        # volume. Night (`dim`) and a timer's last seconds (`urgent`) are patterns of their own. `steady`: the caller
        # keeps the signal's rhythm itself (it blinks over the sound-off light, which the chip's patterns cannot), so
        # the colour is simply lit.
        if mode == indicator.MUTED_FIND:                  # the dip is this loop's: the chip only goes dark
            level = indicator.brightness(mode, t, pulse=pulse)
        if mode == indicator.OPENED:                      # two colours in turn are this loop's too
            level = 1.0 if indicator.opened_colour(t) == indicator.OPENED_COLOURS[0] else 0.0
        key = (mode, pulse, color,
               round(level, 2) if mode in (indicator.VOLUME, indicator.MUTED_FIND, indicator.OPENED)
               and level is not None else None,
               round(dim, 3), urgent, steady)
        if key == self._mode:
            return True
        self._dim = indicator.duty(dim)
        self._shown_as = mode
        if steady:
            ok = self.driver.apply(None, self._signal(mode, urgent), ktd202x.ON)
        elif mode in indicator.TURN:
            own = {indicator.THINK: self.thinking_color, indicator.SPEAK: self.speaking_color}.get(mode, color)
            if pulse and mode != indicator.LISTEN:
                period = indicator.THINK_SECONDS if mode == indicator.THINK else indicator.SPEAK_SECONDS
                ok = self.driver.apply(ktd202x.breathe(period * 1000), self._scaled(own), ktd202x.PATTERN)
            else:
                ok = self.driver.apply(None, self._scaled(own), ktd202x.ON)
        elif mode == indicator.ALARM:
            ok = self.driver.apply(ktd202x.blink(500), self._scaled(indicator.ALARM_RGB), ktd202x.PATTERN)
        elif mode == indicator.OFFLINE:
            # One short flash every eight seconds: the driver's longest period cannot do the satellite's double blink.
            ok = self.driver.apply(ktd202x.pattern_command(8000, 0.016), self._signal(mode, urgent), ktd202x.PATTERN)
        elif mode == indicator.MUTED:
            ok = self.driver.apply(None, self._scaled(indicator.MUTED_RGB, indicator.MUTED_BRIGHTNESS), ktd202x.ON)
        elif mode == indicator.MIC_OPEN:
            # The chip makes one flash a period, not two.
            ok = self.driver.apply(ktd202x.pattern_command(indicator.MIC_OPEN_EVERY * 1000, 0.25),
                                   self._scaled(indicator.MIC_OPEN_RGB), ktd202x.PATTERN)
        elif mode == indicator.MUTED_FIND:
            red = self._scaled(indicator.MUTED_RGB, indicator.duty(level if level is not None else 1.0))
            ok = self.driver.apply(None, (max(1, red[0]), red[1], red[2]), ktd202x.ON)
        elif mode == indicator.OPENED:
            ok = self.driver.apply(None, self._scaled(indicator.OPENED_COLOURS[0 if level else 1]), ktd202x.ON)
        elif mode == indicator.FIND:
            ok = self.driver.apply(ktd202x.blink(indicator.FIND_RGB_PERIOD * 1000), self._scaled(indicator.FIND_RGB),
                                   ktd202x.PATTERN)
        elif mode == indicator.TESTING:
            ok = self.driver.apply(ktd202x.breathe(indicator.TEST_SECONDS * 1000),
                                   self._scaled(indicator.TEST_RGB, indicator.duty(indicator.TEST_HIGH)),
                                   ktd202x.PATTERN)
        elif mode == indicator.HIT:
            ok = self.driver.apply(None, self._scaled(indicator.HIT_RGB), ktd202x.ON)
        elif mode == indicator.SOUND_OFF:
            ok = self.driver.apply(None, self._scaled(indicator.SOUND_OFF_RGB,
                                                      indicator.duty(indicator.SOUND_OFF_BRIGHTNESS)), ktd202x.ON)
        elif mode == indicator.STARTING:
            ok = self.driver.apply(ktd202x.breathe(indicator.STARTING_SECONDS * 1000),
                                   self._scaled(indicator.STARTING_RGB, 0.3), ktd202x.PATTERN)
        elif mode == indicator.ERROR:
            ok = self.driver.apply(ktd202x.blink(indicator.ERROR_BLINK * 2000), self._signal(mode, urgent), ktd202x.PATTERN)
        elif mode == indicator.VOLUME:
            ok = self.driver.apply(None, self._scaled(indicator.VOLUME_RGB, indicator.duty(level or 0.0)), ktd202x.ON)
        elif mode == indicator.TIMER:
            period, share = (1.0, 0.12) if urgent else (indicator.TIMER_EVERY, 0.025)
            ok = self.driver.apply(ktd202x.pattern_command(period * 1000, share), self._signal(mode, urgent),
                                   ktd202x.PATTERN)
        elif mode == indicator.NOTIFY:
            ok = self.driver.apply(ktd202x.blink(indicator.NOTIFY_HALF_PERIOD * 2000), self._signal(mode, urgent),
                                   ktd202x.PATTERN)
        else:
            ok = self.driver.off()
        # A write the chip did not take (an I2C hiccup) is tried again on the next pass, not forgotten.
        self._mode = key if ok else None
        return ok

    def close(self) -> None:
        self.driver.reset()


class MulticolorLamp:
    """An RGB LED through the Linux multicolor LED class (`/sys/class/leds/<name>/multi_intensity`).

    What the mainline KTD2026 driver makes of the Voice Bonnet's button LED. It has no breathing pattern of its own
    here, so the loop does the breathing: the brightness follows `indicator.brightness`, in every step the LED has.
    """

    def __init__(self, path: str, *, brightness: float = 1.0,
                 thinking_color: Rgb = indicator.THINK_RGB, speaking_color: Rgb = indicator.SPEAK_RGB) -> None:
        self.path = path
        self.scale = max(0.0, min(1.0, float(brightness)))
        self.thinking_color = thinking_color
        self.speaking_color = speaking_color
        self.order = self._read("multi_index").split()
        self.maximum = int(self._read("max_brightness") or 255)
        self._colour: Optional[Tuple[int, int, int]] = None
        self._level = -1
        if sorted(self.order) != ["blue", "green", "red"]:
            raise DeviceError("the LED at %s is not red, green and blue (it has %r)" % (path, self.order))

    def _read(self, name: str) -> str:
        with open("%s/%s" % (self.path, name), encoding="ascii") as handle:
            return handle.read().strip()

    def _write(self, name: str, text: str) -> bool:
        try:
            with open("%s/%s" % (self.path, name), "w", encoding="ascii") as handle:
                handle.write(text)
            return True
        except OSError as error:
            log.warning("could not write the LED (%s): %s", name, error)
            return False

    @staticmethod
    def installed(path: str) -> bool:
        return os.path.exists(path + "/multi_intensity")

    def colour_of(self, mode: str, color: Rgb) -> Rgb:
        return {indicator.THINK: self.thinking_color, indicator.SPEAK: self.speaking_color,
                indicator.ALARM: indicator.ALARM_RGB, indicator.OFFLINE: indicator.OFFLINE_RGB,
                indicator.NOTIFY: indicator.NOTIFY_RGB, indicator.MUTED: indicator.MUTED_RGB,
                indicator.MIC_OPEN: indicator.MIC_OPEN_RGB,
                indicator.MUTED_FIND: indicator.MUTED_RGB, indicator.FIND: indicator.FIND_RGB,
                indicator.TESTING: indicator.TEST_RGB, indicator.HIT: indicator.HIT_RGB,
                indicator.SOUND_OFF: indicator.SOUND_OFF_RGB,
                indicator.STARTING: indicator.STARTING_RGB, indicator.ERROR: indicator.ERROR_RGB,
                indicator.VOLUME: indicator.VOLUME_RGB, indicator.TIMER: indicator.TIMER_RGB}.get(mode, color)

    def show(self, mode: str, t: float, *, pulse: bool, color: Rgb, fade_from: float = 0.0,
             level: Optional[float] = None, tint: Optional[Rgb] = None, dim: float = 1.0,
             urgent: bool = False, steady: bool = False) -> bool:
        if mode == indicator.OPENED:
            tint, level = indicator.opened_colour(t), 1.0     # lit throughout: the colours take turns
        if level is None and mode == indicator.FIND:
            level = indicator.find_blink(t)               # a colour tells it apart: a plain blink will do
        seen = level if level is not None else indicator.brightness(mode, t, pulse=pulse, fade_from=fade_from)
        level = int(round(indicator.duty(seen) * _scale(self.scale, mode) * self.maximum))
        if mode == indicator.MUTED_FIND:
            level = max(1, level)                         # a muted light never goes dark
        if level <= 0:
            if self._level != 0 and self._write("brightness", "0"):
                self._level = 0
            return self._level == 0
        if mode != indicator.OFF:                 # a fade keeps the colour the turn ended in
            colour = tint if tint is not None else self.colour_of(mode, color)
            if colour != self._colour:
                channel = {"red": colour[0], "green": colour[1], "blue": colour[2]}
                if self._write("multi_intensity", " ".join(str(channel[name]) for name in self.order)):
                    self._colour = colour
                    self._level = -1              # the driver applies a colour with the next brightness
        if level != self._level and self._write("brightness", str(level)):
            self._level = level
        return self._level == level and (mode == indicator.OFF or colour == self._colour)

    def close(self) -> None:
        self._write("brightness", "0")


class IndicatorService:
    """Reads the satellite's state and keeps one lamp right; optionally turns a button into a request."""

    #: After a press the lamp lights at once, without waiting for the satellite to say it is listening.
    PRESS_FLASH = 1.0
    #: Seconds between two looks at the satellite: quicker while the lamp is moving, easier on a small Pi when dark.
    LIT_INTERVAL = 0.02
    DARK_INTERVAL = 0.04

    def __init__(self, cfg: Section, lamp: Any, state_path: Any, control_path: Any, *,
                 actions: Optional[Actions] = None, button_action: str = "none", mute: Optional[Any] = None,
                 voice: Optional[Any] = None, wall: Callable[[], float] = time.time,
                 local_time: Callable[[], datetime] = datetime.now) -> None:
        self.cfg = cfg
        self.lamp = lamp
        self.reader = StateReader(state_path)
        self.actions = actions if actions is not None else Actions(ControlClient(control_path))
        self.button_action = button_action
        #: The microphone's mute (`mute.MicMute`), when holding the button may use it.
        self.mute = mute
        #: The dashboard muted the microphone, as the satellite's state file last said.
        self._remote_muted = False
        #: The chime before a dashboard unmute plays, as it last said.
        self._chiming = False
        #: The satellite's speech timeline (`SpeechSync`): while it speaks the lamp moves with the sound.
        self.voice = voice
        self._envelope = 0.0
        self._envelope_at = 0.0
        self._heard = False
        self._shown: Optional[float] = None
        self._wall, self._local = wall, local_time
        self._errors: Optional[int] = None
        self._volume: Optional[int] = None
        self._error_until = 0.0
        self._volume_until = 0.0
        self._volume_percent = 0
        self._rang_at = float("-inf")
        #: Where a crossfade starts from: (brightness, colour), and until when it runs.
        self._blend: Optional[Tuple[float, Rgb]] = None
        self._blend_seconds = 0.0
        self._last: Optional[Tuple[float, Rgb]] = None
        self._held = False
        #: When the button last went down: what a hold does depends on what the lamp showed then.
        self._down_at: Optional[float] = None
        self._flash_until = 0.0
        #: "Find" and a wake word test, as the state file asks for them.
        self.asked = indicator.Asked()
        #: Where to say what this light can show, once it is open (`shows.json`); None: nowhere.
        self.shows: Optional[Path] = None
        #: Whether that file last said the board's mute is wanted, and when it was written.
        self._said_mute = False
        self._said_at: Optional[float] = None
        self.mode = indicator.OFF
        self._since = 0.0
        self._fade_from = 0.0
        self._moving = False
        self._mono: Callable[[], float] = time.monotonic

    # With a mute, a press is told when the button is let go: until then it may become a hold.
    def button_down(self) -> None:
        self._held = False
        self._down_at = self._mono()
        if self._chiming:
            self.actions.stop()        # the satellite takes it as "no" to the unmute it chimes for

    def button_held(self) -> None:
        """The button has been down for the mute's time (called from the button's own thread)."""
        self._held = True
        if self.mute is not None:
            self._flash_until = 0.0
            self.mute.toggle(self._down_at if self._down_at is not None
                             else self._mono() - float(getattr(self.cfg, "mute_hold_seconds", 0.0)))

    def button_up(self) -> None:
        if not self._held:
            self.press()
        self._held = False

    def press(self) -> None:
        """The button was pressed (called from the button's own thread)."""
        if self.button_action == "none":
            return
        muted = self._remote_muted or (self.mute is not None and (self.mute.muted or self.mute.off))
        if muted and self.button_action in ("action", "listen"):
            # Muted, or meant to be: no turn is started. A press still silences what rings or talks.
            (self.actions.press if self.mode == indicator.ALARM else self.actions.stop)()
            return
        {"action": self.actions.press, "listen": self.actions.listen, "stop": self.actions.stop}[self.button_action]()
        # A press that stops a ringing alarm does not start a turn, so it does not light the lamp for one; nor does
        # one that stops a speaker being found.
        if self.button_action != "stop" and self.mode not in (indicator.ALARM, indicator.FIND):
            self._flash_until = self._mono() + self.PRESS_FLASH

    def tick(self, snap: Snapshot, now: float) -> None:
        self.asked.look(snap, now)
        self._remote_muted = snap.mic_remote
        self._chiming = snap.mic_opening is not None
        if self.mute is not None:
            self.mute.remote(snap.mic_remote, snap.mic_remote_id)
            self.mute.chiming(self._chiming)
            if self.cfg.extras and snap.alarm_ringing is not None and not snap.alarm_paused:
                # First: a hold judged from here on finds nothing on show, and a try that `keep` starts counts it.
                self.mute.drawn(False)
                self.mute.alarm()
            self.mute.keep()
        # Without a button that mutes (a plain LED, a hold switched off) a dashboard mute is still shown.
        muted, mic_open = self.mute.shown() if self.mute is not None else (snap.mic_remote, False)
        if self.shows is not None and (self._board_mute() != self._said_mute or self._said_at is None
                                       or now - self._said_at >= SHOWS_EVERY):
            self._say_shows(now)
        mode = indicator.mode_for(snap, wakeword_only=self.cfg.wakeword_only, extras=self.cfg.extras,
                                  muted=muted, mic_open=mic_open, asked=self.asked)
        if (mode in (indicator.OFF, indicator.STARTING, indicator.SOUND_OFF) and now < self._flash_until
                and snap.state in ("listening", "starting", "down")):
            mode = indicator.LISTEN
        elif mode != indicator.OFF:
            self._flash_until = 0.0
        mode = self._signals(snap, mode, now)
        if self.mute is not None and mode not in indicator.MUTED_MODES:
            self.mute.drawn(False)                    # said before something else is drawn
        if mode != self.mode:
            self._blend, self._blend_seconds = None, 0.0
            coloured = hasattr(self.lamp, "colour_of")
            if not (self.cfg.pulse and self.cfg.extras):
                pass                                                  # a steady lamp changes at once
            elif mode in indicator.TURN and self.mode in indicator.TURN and self._last is not None:
                if coloured or mode != indicator.LISTEN:              # hearing is bright at once
                    self._blend, self._blend_seconds = self._last, indicator.CROSSFADE_SECONDS
            elif mode == indicator.LISTEN and coloured:
                self._blend, self._blend_seconds = (1.0, indicator.WAKE_RGB), indicator.WAKE_FLASH_SECONDS
            # Only the end of a turn fades; an alarm or a flash stops where it is.
            self._fade_from = ((self._shown if self._shown is not None else
                                indicator.brightness(self.mode, now - self._since, pulse=self.cfg.pulse))
                               if mode == indicator.OFF and self.mode in indicator.TURN else 0.0)
            self._since = now
            self.mode = mode
            self._envelope, self._envelope_at, self._heard, self._shown = 0.0, now, False, None
        color = tuple(getattr(self.cfg, "color", (255, 255, 255)))
        self._shown = self._voice_level(now) if mode == indicator.SPEAK else None
        level = self._shown
        if mode == indicator.VOLUME:
            level = indicator.volume_brightness(self._volume_percent)
        urgent = False
        if mode == indicator.TIMER:
            left = timer_remaining(snap, self._wall()) or 0.0
            level, urgent = indicator.timer_brightness(left), left <= indicator.TIMER_LAST_SECONDS
        # While the sound is off, the signals that blink do it over the sound-off light: `shown` is what the lamp is
        # told for this instant, the signal while it blinks and the light in between. (`mode` stays the signal.)
        shown, over = mode, False
        if snap.sound_off and mode in indicator.OVER_SOUND_OFF:
            blink = level if level is not None else indicator.brightness(mode, now - self._since, pulse=self.cfg.pulse)
            if blink > 0.0 and self._dim(mode, urgent) > 0.0:        # (0: switched off at night)
                level, over = blink, True
            else:
                shown, level, urgent = indicator.SOUND_OFF, None, False
        # `level` stays None where the lamp can work out its own pattern; what changes it is worked out here.
        quiet = shown in indicator.QUIET_AT_NIGHT and self._night()
        seen = level if level is not None else indicator.brightness(shown, now - self._since, pulse=self.cfg.pulse,
                                                                   fade_from=self._fade_from)
        dim = self._dim(shown, urgent)
        if quiet:
            level = seen = seen * dim
        if over:
            if getattr(self.lamp, "one_colour", False):
                glow = indicator.SOUND_OFF_BRIGHTNESS * self._dim(indicator.SOUND_OFF)
                seen = max(seen, indicator.SIGNAL_OVER_GLOW * glow)
            level = seen
        extra: dict = {}
        if over:
            extra["steady"] = True
        if dim < 1.0:
            extra["dim"] = dim
        if urgent:
            extra["urgent"] = True
        colour_of = getattr(self.lamp, "colour_of", None)
        tint = colour_of(shown, color) if colour_of is not None else None
        if self._blend is not None:
            share = (now - self._since) / self._blend_seconds
            if share >= 1.0:
                self._blend = None
            else:
                from_level, from_colour = self._blend
                level = seen = from_level + (seen - from_level) * share
                if tint is not None:
                    tint = tuple(int(round(a + (b - a) * share)) for a, b in zip(from_colour, tint))
        if tint is not None and shown != indicator.OFF:
            extra["tint"] = tint
            self._last = (seen, tint)
        else:
            self._last = (seen, color)
        wrote = self.lamp.show(shown, now - self._since, pulse=self.cfg.pulse, color=color, fade_from=self._fade_from,
                               level=level, **extra)
        if self.mute is not None and mode in indicator.MUTED_MODES:
            self.mute.drawn(wrote is not False)       # and "muted" only once the lamp has taken it
        # A timer's lamp is dark nearly all the time, and the sound-off light stands still: no need to look at either
        # fifty times a second.
        self._moving = mode not in (indicator.OFF, indicator.TIMER, indicator.SOUND_OFF) or (
            self._fade_from > 0 and now - self._since < indicator.FADE_SECONDS)

    def _board_mute(self) -> bool:
        return self.mute is not None and bool(self.mute.muted)

    def _say_shows(self, now: Optional[float] = None) -> None:
        """`shows.json`: what the lamp can show, and whether the board's own mute is wanted (the satellite then never
        opens the microphone for the dashboard, whether that mute is seen to hold or not). Written again every few
        seconds: the satellite goes by nothing older."""
        wanted = self._board_mute()
        self._said_at = now
        if write_shows(self.shows, mute=wanted):
            self._said_mute = wanted

    def _night(self) -> bool:
        start, end = getattr(self.cfg, "night_start", None), getattr(self.cfg, "night_end", None)
        if start is None or end is None:
            return False
        return in_night(self._local(), start, end)

    def _dim(self, mode: str, urgent: bool = False) -> float:
        """The share of its brightness `mode` keeps at this hour: 1.0 by day, and for what night leaves alone."""
        if mode not in indicator.QUIET_AT_NIGHT or not self._night():
            return 1.0
        night = float(getattr(self.cfg, "night_brightness", 1.0))
        if mode == indicator.SOUND_OFF:
            night = max(night, 0.01)             # dimmed with the others, but never dark: it is a mute
        return indicator.night_share(indicator.peak(mode, urgent=urgent), night)

    def _signals(self, snap: Snapshot, mode: str, now: float) -> str:
        """The passing signals: a request that failed, a volume just changed, a timer running."""
        if snap.alive:
            if self._errors is not None and snap.errors > self._errors:
                self._error_until = now + indicator.ERROR_SECONDS
            self._errors = snap.errors
            if snap.alarm_ringing is not None:
                self._rang_at = now
            volume = 0 if snap.volume_muted else snap.volume_percent
            if volume is not None:
                # A ring may raise the sink to be heard and put it back after: nobody changed the volume.
                if (self._volume is not None and volume != self._volume
                        and now - self._rang_at > indicator.VOLUME_SECONDS):
                    self._volume_until, self._volume_percent = now + indicator.VOLUME_SECONDS, volume
                self._volume = volume
        if mode == indicator.LISTEN:
            self._error_until = 0.0                     # a new request: the old one's failure is over
        if not self.cfg.extras or mode in (indicator.ALARM, indicator.MUTED, indicator.MIC_OPEN) \
                or mode in indicator.ASKED_MODES:
            return mode
        if now < self._error_until:
            return indicator.ERROR
        if now < self._volume_until and mode != indicator.LISTEN:
            return indicator.VOLUME
        # A timer ticks over the sound-off light at rest, but not over an answer that is being "spoken" to nobody.
        silent_answer = snap.state == "speaking" and not self.cfg.wakeword_only
        if mode in (indicator.OFF, indicator.NOTIFY) or (mode == indicator.SOUND_OFF and not silent_answer):
            left = timer_remaining(snap, self._wall())
            # A waiting notification keeps the lamp until the timer's last seconds; a turn's fade is let finish.
            ending = self.mode in indicator.TURN or (
                self.mode == indicator.OFF and self._fade_from > 0 and now - self._since < indicator.FADE_SECONDS)
            if left is not None and (left <= indicator.TIMER_LAST_SECONDS
                                     or (mode in (indicator.OFF, indicator.SOUND_OFF) and not ending)):
                return indicator.TIMER
        return mode

    def _voice_level(self, now: float) -> Optional[float]:
        """The lamp's brightness from the sound being spoken, or None to breathe as without it."""
        if self.voice is None or not getattr(self.cfg, "follow_audio", True):
            return None
        level = self.voice.level()
        if level is not None:
            self._heard = True
        elif self.voice.present() and (self._heard or now - self._since < indicator.VOICE_WAIT_SECONDS):
            level = 0.0                                       # not started yet, or over
        else:
            return None
        # Up at once with the sound, down gently.
        fall = (now - self._envelope_at) / indicator.VOICE_RELEASE_SECONDS
        self._envelope, self._envelope_at = max(level, self._envelope - max(0.0, fall)), now
        return indicator.VOICE_FLOOR + (1.0 - indicator.VOICE_FLOOR) * self._envelope

    def interval(self) -> float:
        return self.LIT_INTERVAL if self._moving else self.DARK_INTERVAL

    def run(self) -> None:
        stopper = Stopper()
        stopper.install()
        if self.shows is not None:
            self._say_shows()                         # the lamp is open: say what it can show
        try:
            run_loop(self.reader, self.tick, interval=self.interval, stopper=stopper)
        finally:
            if self.shows is not None:
                remove_shows(self.shows)
            self.lamp.show(indicator.OFF, 0.0, pulse=False, color=(0, 0, 0))
            self.lamp.close()
            self.actions.close()


def main_for(name: str, build: Callable[[Section, Callable[[], Path], Callable[[], Path]], Optional[IndicatorService]],
             config_path: Optional[Path] = None, verbose: bool = False) -> int:
    from . import config as configuration

    setup_logging(verbose)
    cfg, problems = configuration.load(config_path)
    for problem in problems:
        log.warning("config: %s", problem)
    section = cfg[name]
    if section.enabled == "false":
        return nothing_to_do("%s is switched off in the configuration" % name)
    where = configuration.Locator(cfg)
    try:
        service = build(section, where.state_path, where.control_path)
    except DeviceError as error:
        log.error("%s", error)
        return 1                         # a failure: systemd shows it and tries again
    if service is None:
        # Nothing to drive. Not finding the device is fine when nobody said it is there, and a failure when somebody did.
        return nothing_to_do("no %s device here" % name) if section.enabled == "auto" else 1
    service.run()
    return 0
