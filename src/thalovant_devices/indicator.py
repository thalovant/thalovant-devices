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
    muted    the microphone is off (the main button was held): a solid light, red on an RGB lamp,
             through everything but a ringing alarm

`listen`, `think` and `speak` are one turn: the lamp is on from the wake word to its end (with
`wakeword_only`, only while the satellite is *listening*). With `pulse: false` all three are
steady and nothing fades. `alarm`, `offline` and `notify` are `extras`; with `extras: false` the
lamp does only what the OVOS plugins did.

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
#: The solid light of a muted microphone.
MUTED_BRIGHTNESS = 1.0
#: An LED given half the power looks much more than half as bright; this undoes it.
GAMMA = 2.2


def mode_for(snap: Snapshot, *, wakeword_only: bool, extras: bool, muted: bool = False) -> str:
    """What the lamp is for, given the satellite's state."""
    if extras and snap.alarm_ringing is not None and not snap.alarm_paused:
        return ALARM
    if muted:
        return MUTED                     # whatever else: the microphone being off is what to know
    if snap.state == "hearing":
        return LISTEN
    if snap.state in ("thinking", "speaking") and not wakeword_only:
        return THINK if snap.state == "thinking" else SPEAK
    if not extras or snap.state == "starting":
        return OFF                       # models are loading: the hub is not connected yet, and that is no outage
    if snap.state == "down" or snap.hub_connected is False:
        return OFFLINE
    if snap.unread > 0:
        return NOTIFY
    return OFF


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
    if mode == ALARM:
        return 1.0 if int(t / ALARM_HALF_PERIOD) % 2 == 0 else 0.0
    if mode == OFFLINE:
        phase = t % OFFLINE_EVERY
        blinking = phase < OFFLINE_BLINK or 0.32 <= phase < 0.32 + OFFLINE_BLINK
        return OFFLINE_BRIGHTNESS if blinking else 0.0
    if mode == NOTIFY:
        return NOTIFY_BRIGHTNESS if int(t / NOTIFY_HALF_PERIOD) % 2 == 0 else 0.0
    if mode == OFF and pulse and 0.0 <= t < FADE_SECONDS:
        return max(0.0, min(1.0, fade_from)) * (1.0 - t / FADE_SECONDS)
    return 0.0


def duty(level: float) -> float:
    """The share of full power that looks `level` bright."""
    return max(0.0, min(1.0, level)) ** GAMMA


#: RGB lamps: the colour of each mode that is not the user's own colour.
THINK_RGB: Tuple[int, int, int] = (0, 70, 255)
SPEAK_RGB: Tuple[int, int, int] = (0, 210, 190)
ALARM_RGB: Tuple[int, int, int] = (255, 13, 13)
OFFLINE_RGB: Tuple[int, int, int] = (255, 128, 15)
NOTIFY_RGB: Tuple[int, int, int] = (255, 199, 31)
MUTED_RGB: Tuple[int, int, int] = (255, 0, 0)
