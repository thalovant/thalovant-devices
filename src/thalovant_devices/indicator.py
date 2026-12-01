# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""One lamp, one idea: is the assistant paying attention to you?

This is what `ovos-phal-plugin-ww-led` and `ovos-phal-plugin-aiy-v2` did on the OVOS message bus,
done on the Thalovant satellite's state file instead, and shared by both devices.

    off      nothing is happening (after a turn the lamp fades out)
    listen   it is hearing you: steady and bright, at once
    think    it is working on the answer: a quick pulse
    speak    it is answering: a slow, shallow breath that never goes dark
    alarm    an alarm or a timer is ringing: the lamp blinks
    offline  the hub (or the satellite) is out of reach: a short blink every few seconds
    notify   something is waiting (an unread notification): it blinks, yellow on an RGB lamp
    starting the satellite is starting: a slow dim breath
    error    a request just failed: three quick blinks, red on an RGB lamp
    volume   the volume has just changed: as bright as it is loud
    timer    a timer runs: a short dim blink every five seconds, every second at the end (a waiting
             notification keeps the lamp until those last seconds)
    opened   the microphone was just turned on from the dashboard (where the speaker allows that): long flashes,
             a short dark between them (white and red in turn on an RGB lamp), for the five seconds it is said
    find     "Find my speaker" was asked for: four quick flashes and a pause (white blinking on an RGB lamp),
             through everything but a ringing alarm and the microphone's lights
    testing  a wake word test runs: a slow low breath (white on an RGB lamp)
    hit      a try of that test would have woken it: full for a moment (cyan on an RGB lamp)
    muted    the microphone is off (the main button was held, and the microphone was read to be off):
             a solid light, red on an RGB lamp, through everything but a ringing alarm
    micopen  a mute was asked for and is not seen to hold, so the microphone may be open: two quick
             flashes a second (one with Google's Bonnet driver), orange on an RGB lamp, through
             everything but a ringing alarm
    soundoff nothing will be heard (the volume is muted, or at zero): a steady dim light, purple on
             an RGB lamp, for as long as that lasts. It is what a lamp shows instead of being dark,
             and while an answer is "spoken" to nobody. `offline`, `notify`, `timer` and `error`
             keep their colour and rhythm and blink over it: it fills the time between their blinks

A speaker that is found while its microphone is muted keeps the muted light, which only dips to a quarter
and back twice a second: never dark, and still red. `find`, `testing` and `hit` were asked for by somebody,
so `extras: false` and night dimming do not apply to them, and no passing signal draws over them.

`listen`, `think` and `speak` are one turn: the lamp is on from the wake word to its end (with
`wakeword_only`, only while the satellite is *listening*). With `pulse: false` all three are
steady and nothing fades. `alarm`, `offline` and `notify` are `extras`; with `extras: false` the
lamp does only what the OVOS plugins did, and says when the microphone or the sound is off (or
when the microphone may be open though it was to be off).

Every pattern is counted from the moment its mode began, so a pulse always starts at full
brightness instead of wherever the clock happened to be. Brightness here is what the eye sees,
0 to 1; `duty` turns it into what the LED is given.

The OVOS plugins had two faults worth not carrying over. `wakeword_only: true` never turned the
lamp off, and every wake word started another pulsing thread. Here the lamp is a function of the
satellite's state and of the clock, evaluated by one loop, so neither can happen.
"""

from __future__ import annotations

import math
from typing import Tuple

from .state import Snapshot

OFF, LISTEN, THINK, SPEAK = "off", "listen", "think", "speak"
ALARM, OFFLINE, NOTIFY, MUTED = "alarm", "offline", "notify", "muted"
STARTING, ERROR, VOLUME, TIMER = "starting", "error", "volume", "timer"
SOUND_OFF = "soundoff"
MIC_OPEN = "micopen"
FIND, MUTED_FIND, TESTING, HIT = "find", "mutedfind", "testing", "hit"
OPENED = "opened"
#: The modes that say the microphone is muted.
MUTED_MODES = (MUTED, MUTED_FIND)
#: Asked for by somebody: nothing passing draws over them.
ASKED_MODES = (OPENED, FIND, MUTED_FIND, TESTING, HIT)
#: Signals nobody needs bright at night, and how bright (as the eye sees it) night dimming still leaves them: under
#: this a single LED's blink is hardly there.
QUIET_AT_NIGHT = (STARTING, OFFLINE, NOTIFY, TIMER, SOUND_OFF)
NIGHT_FLOOR = 0.25
#: The modes of one turn, from the wake word to the end of the answer.
TURN = (LISTEN, THINK, SPEAK)

#: How long a pulse or a breath takes, and how low it goes (as the eye sees it: it never goes dark).
THINK_SECONDS = 0.9
THINK_LOW = 0.25
SPEAK_SECONDS = 2.4
SPEAK_LOW = 0.5
#: The lamp's way out at the end of a turn.
FADE_SECONDS = 0.4
#: A waiting notification: lit for this long, dark for this long (slower than a ringing alarm).
NOTIFY_HALF_PERIOD = 0.6
NOTIFY_BRIGHTNESS = 0.8
OFFLINE_EVERY = 8.0
OFFLINE_BLINK = 0.14
ALARM_HALF_PERIOD = 0.25
#: What the satellite's process being absent counts as, before it has had time to start.
OFFLINE_BRIGHTNESS = 0.73
#: A lamp that follows the voice: how dim it gets in the gaps, how long it takes to fall from full to that, and how
#: long it waits for the sound before it falls back to the breath.
VOICE_FLOOR = 0.12
VOICE_RELEASE_SECONDS = 0.2
VOICE_WAIT_SECONDS = 8.0
STARTING_SECONDS = 3.0
STARTING_RANGE = (0.05, 0.4)
#: Half of the shortest blink the Bonnet's own pattern generator makes (384 ms), so both kinds of lamp blink thrice.
ERROR_BLINK = 0.192
ERROR_SECONDS = 6 * ERROR_BLINK
#: How long a change of volume is shown, and how bright: from VOLUME_FLOOR (the quietest that is not silence, still
#: plainly lit after the gamma curve) to full; a muted speaker is a faint VOLUME_SILENT.
VOLUME_SECONDS = 1.2
VOLUME_FLOOR = 0.35
VOLUME_SILENT = 0.15
TIMER_EVERY = 5.0
TIMER_BLINK = 0.12
TIMER_LAST_SECONDS = 10.0
TIMER_BRIGHTNESS = 0.45
TIMER_LAST_BRIGHTNESS = 0.8
#: How long one colour and brightness of a turn takes to become the next, and a wake word's white flash to settle.
CROSSFADE_SECONDS = 0.18
WAKE_FLASH_SECONDS = 0.25
#: The solid light of a muted microphone.
MUTED_BRIGHTNESS = 1.0
#: A microphone that may be open though it was to be muted: two flashes of this long, one such pause apart, every
#: second. Never to be taken for the solid light of a muted one, nor for a ringing alarm's even blink.
MIC_OPEN_EVERY = 1.0
#: The least share of the lamp's brightness the two microphone lights get: whatever `brightness` says, a muted
#: microphone is never shown by a dark lamp.
MIC_LEAST = 0.05
MIC_OPEN_FLASH = 0.12
#: The steady light that says the sound is off: plainly lit, and plainly not the muted microphone's full light (as the
#: eye sees it; a single LED is given 13 % of its power).
SOUND_OFF_BRIGHTNESS = 0.4
#: The signals that blink over that light while the sound is off: it shows where they would be dark.
OVER_SOUND_OFF = (OFFLINE, NOTIFY, TIMER, ERROR)
#: On a lamp of one colour a blink over it is at least this many times as bright as the light (as the eye sees it:
#: 4.6 times the power), or a timer's faint tick, and at night every blink, would be lost in it.
SIGNAL_OVER_GLOW = 2.0
#: Finding, on a lamp of one colour: FIND_FLASHES flashes of FIND_FLASH on and as long off, then FIND_PAUSE dark.
FIND_FLASHES = 4
FIND_FLASH = 0.1
FIND_PAUSE = 0.5
#: Finding, on an RGB lamp: a white blink of this period.
FIND_RGB_PERIOD = 0.4
#: A muted microphone's light while its speaker is found: full, and this low, this often.
FIND_MUTED_PERIOD = 0.5
FIND_MUTED_LOW = 0.25
#: The microphone turned on from the dashboard: on this share of each period (one colour), or one colour of two for
#: half of it each (RGB).
OPENED_PERIOD = 1.0
OPENED_LIT = 0.8
#: A wake word test: a breath between these, and a try that would wake it, full for this long.
TEST_SECONDS = 1.2
TEST_LOW, TEST_HIGH = 0.15, 0.5
HIT_SECONDS = 0.6
#: An LED given half the power looks much more than half as bright; this undoes it.
GAMMA = 2.2


class Asked:
    """What the satellite asks the lights to show ("find", a wake word test), timed on this daemon's own clock:
    from the first sight of a new id, for the seconds it says at most, and never after the file stops asking. A
    satellite that dies in the middle leaves nothing running longer than that."""

    def __init__(self, hit_seconds: float = HIT_SECONDS) -> None:
        self.hit_seconds = hit_seconds
        self.finding = self.testing = self.hit = self.opened = False
        self._opened = ""
        self._opened_end = 0.0
        self._find = self._test = ""
        self._find_end = self._test_end = self._hit_end = 0.0
        self._hits = 0

    def look(self, snap: Snapshot, now: float) -> None:
        if snap.mic_opened is not None and snap.mic_opened[0] != self._opened:
            self._opened, self._opened_end = snap.mic_opened[0], now + snap.mic_opened[1]
        self.opened = snap.mic_opened is not None and now < self._opened_end
        if snap.find is not None and snap.find[0] != self._find:
            self._find, self._find_end = snap.find[0], now + snap.find[1]
        self.finding = snap.find is not None and now < self._find_end
        if snap.wake_try is not None:
            ident, seconds, hits = snap.wake_try
            if ident != self._test:
                self._test, self._test_end, self._hits, self._hit_end = ident, now + seconds, hits, 0.0
            elif hits > self._hits:
                self._hits, self._hit_end = hits, now + self.hit_seconds
        self.testing = snap.wake_try is not None and now < self._test_end
        self.hit = self.testing and now < self._hit_end


def find_flashes(t: float) -> float:
    """The one-colour lamp's finding pattern: 1.0 or 0.0."""
    flashing = FIND_FLASHES * 2 * FIND_FLASH
    phase = t % (flashing + FIND_PAUSE)
    return 1.0 if phase < flashing and int(phase / FIND_FLASH + 1e-6) % 2 == 0 else 0.0


def opened_colour(t: float) -> "Tuple[int, int, int]":
    """The RGB lamp's colour `t` seconds into saying that the microphone was turned on."""
    return OPENED_COLOURS[0] if (t % OPENED_PERIOD) < OPENED_PERIOD / 2.0 else OPENED_COLOURS[1]


def find_blink(t: float) -> float:
    """The RGB lamp's finding pattern: 1.0 or 0.0."""
    return 1.0 if (t % FIND_RGB_PERIOD) < FIND_RGB_PERIOD / 2.0 else 0.0


def mode_for(snap: Snapshot, *, wakeword_only: bool, extras: bool, muted: bool = False,
             mic_open: bool = False, asked: "Asked | None" = None) -> str:
    """What the lamp is for, given the satellite's state. `muted`: the microphone was read to be off; `mic_open`: it
    was to be off and was not read so."""
    if extras and snap.alarm_ringing is not None and not snap.alarm_paused:
        return ALARM
    if muted:
        # whatever else: the microphone being off is what to know (found, it only dips)
        return MUTED_FIND if asked is not None and asked.finding else MUTED
    if mic_open:
        return MIC_OPEN                  # and still more that it may not be
    if asked is not None and asked.opened:
        return OPENED                    # somebody elsewhere turned it on: the room is told before all else
    if asked is not None and asked.finding:
        return FIND
    if asked is not None and asked.testing:
        return HIT if asked.hit else TESTING
    if snap.state == "hearing":
        return LISTEN
    if snap.state in ("thinking", "speaking") and not wakeword_only:
        if snap.state == "thinking":
            return THINK
        return SOUND_OFF if snap.sound_off else SPEAK       # an answer nobody hears is not shown as one
    if extras:
        if snap.state == "starting":
            return STARTING              # models are loading: the hub is not connected yet, and that is no outage
        if snap.state == "down" or snap.hub_connected is False:
            return OFFLINE
        if snap.unread > 0:
            return NOTIFY
    # Where the lamp would be dark. (A mute like the microphone's, so it does not depend on `extras`.)
    return SOUND_OFF if snap.sound_off else OFF


def _wave(t: float, period: float, low: float, high: float) -> float:
    """From `high` at t = 0 down to `low` and back, once every `period` seconds."""
    return low + (high - low) * (0.5 + 0.5 * math.cos(2.0 * math.pi * (t % period) / period))


def brightness(mode: str, t: float, *, pulse: bool, fade_from: float = 0.0) -> float:
    """How bright a single lamp looks `t` seconds after `mode` began: 0.0 to 1.0.

    `fade_from` is how bright the lamp was when a turn ended; only `OFF` uses it.
    """
    if mode == LISTEN:
        return 1.0
    if mode == THINK:
        return _wave(t, THINK_SECONDS, THINK_LOW, 1.0) if pulse else 1.0
    if mode == SPEAK:
        return _wave(t, SPEAK_SECONDS, SPEAK_LOW, 1.0) if pulse else 1.0
    if mode == MUTED:
        return MUTED_BRIGHTNESS
    if mode == MUTED_FIND:
        return MUTED_BRIGHTNESS if (t % FIND_MUTED_PERIOD) < FIND_MUTED_PERIOD / 2.0 else FIND_MUTED_LOW
    if mode == FIND:
        return find_flashes(t)
    if mode == OPENED:
        return 1.0 if (t % OPENED_PERIOD) < OPENED_PERIOD * OPENED_LIT else 0.0
    if mode == TESTING:
        return _wave(t, TEST_SECONDS, TEST_LOW, TEST_HIGH)
    if mode == HIT:
        return 1.0
    if mode == MIC_OPEN:
        phase = t % MIC_OPEN_EVERY
        return 1.0 if phase < MIC_OPEN_FLASH or 2 * MIC_OPEN_FLASH <= phase < 3 * MIC_OPEN_FLASH else 0.0
    if mode == SOUND_OFF:
        return SOUND_OFF_BRIGHTNESS
    if mode == ALARM:
        return 1.0 if int(t / ALARM_HALF_PERIOD) % 2 == 0 else 0.0
    if mode == OFFLINE:
        phase = t % OFFLINE_EVERY
        blinking = phase < OFFLINE_BLINK or 0.32 <= phase < 0.32 + OFFLINE_BLINK
        return OFFLINE_BRIGHTNESS if blinking else 0.0
    if mode == NOTIFY:
        return NOTIFY_BRIGHTNESS if int(t / NOTIFY_HALF_PERIOD) % 2 == 0 else 0.0
    if mode == STARTING:
        low, high = STARTING_RANGE
        return _wave(t + STARTING_SECONDS / 2.0, STARTING_SECONDS, low, high)
    if mode == ERROR:
        return 1.0 if t < ERROR_SECONDS and int(t / ERROR_BLINK) % 2 == 0 else 0.0
    if mode == OFF and pulse and 0.0 <= t < FADE_SECONDS:
        return max(0.0, min(1.0, fade_from)) * (1.0 - t / FADE_SECONDS)
    return 0.0


def volume_brightness(percent: float) -> float:
    if percent <= 0:
        return VOLUME_SILENT
    return VOLUME_FLOOR + (1.0 - VOLUME_FLOOR) * min(100.0, percent) / 100.0


def timer_brightness(remaining: float) -> float:
    """A short blink every five seconds, every second in the last ten: counted from the time left, so that the
    blinks of two lamps agree and the last one falls on the end."""
    every, high = ((1.0, TIMER_LAST_BRIGHTNESS) if remaining <= TIMER_LAST_SECONDS
                   else (TIMER_EVERY, TIMER_BRIGHTNESS))
    return high if (every - remaining % every) % every < TIMER_BLINK else 0.0


def night_share(peak: float, night: float) -> float:
    """How much of its brightness a quiet signal keeps at night: `night` of it, but its brightest not under
    NIGHT_FLOOR (and never more than by day). A `night` of 0 means dark."""
    if night <= 0.0:
        return 0.0
    if peak <= 0.0:
        return 1.0
    return min(1.0, max(night, NIGHT_FLOOR / peak))


def peak(mode: str, *, urgent: bool = False) -> float:
    """The brightest a quiet signal gets by day."""
    return {STARTING: STARTING_RANGE[1], OFFLINE: OFFLINE_BRIGHTNESS, NOTIFY: NOTIFY_BRIGHTNESS,
            SOUND_OFF: SOUND_OFF_BRIGHTNESS,
            TIMER: TIMER_LAST_BRIGHTNESS if urgent else TIMER_BRIGHTNESS}.get(mode, 1.0)


def duty(level: float) -> float:
    """The share of full power that looks `level` bright."""
    return max(0.0, min(1.0, level)) ** GAMMA


#: RGB lamps: the colour of each mode that is not the user's own colour.
THINK_RGB: Tuple[int, int, int] = (0, 70, 255)
SPEAK_RGB: Tuple[int, int, int] = (0, 210, 190)
ALARM_RGB: Tuple[int, int, int] = (255, 13, 13)
OFFLINE_RGB: Tuple[int, int, int] = (255, 128, 15)
NOTIFY_RGB: Tuple[int, int, int] = (255, 199, 31)
STARTING_RGB: Tuple[int, int, int] = (60, 90, 255)
ERROR_RGB: Tuple[int, int, int] = (255, 0, 0)
VOLUME_RGB: Tuple[int, int, int] = (255, 255, 255)
TIMER_RGB: Tuple[int, int, int] = (0, 160, 255)
WAKE_RGB: Tuple[int, int, int] = (255, 255, 255)
MUTED_RGB: Tuple[int, int, int] = (255, 0, 0)
#: Asked for from the dashboard.
OPENED_COLOURS: Tuple[Tuple[int, int, int], Tuple[int, int, int]] = ((255, 255, 255), (255, 0, 0))
FIND_RGB: Tuple[int, int, int] = (255, 255, 255)
TEST_RGB: Tuple[int, int, int] = (255, 255, 255)
#: The Mark 1's listening cyan: "it would have woken".
HIT_RGB: Tuple[int, int, int] = (26, 199, 255)
#: Orange: neither the muted microphone's red nor the amber of a hub out of reach.
MIC_OPEN_RGB: Tuple[int, int, int] = (255, 60, 0)
#: Purple, towards magenta: not the microphone's red, and not the violet of the Mark 1's thinking eyes.
SOUND_OFF_RGB: Tuple[int, int, int] = (180, 0, 200)
