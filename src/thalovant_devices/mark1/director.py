# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""What the Mark 1's eyes and mouth should show, decided from what the satellite is doing.

Each tick the director reads the satellite's state and works out a *plan*: what the eyes look
like and what the mouth shows. A plan is a small value, so "has anything changed?" is a
comparison, and only a change is sent to the faceplate. Time-based things (a text scrolling, a
mouth following the voice, a blink, an alarm's pulse) are animators that run beside the plan and
send what they must.

What each part of the faceplate says:

    eyes    brand blue, open       waiting for the wake word
            cyan, open             heard the wake word, listening
            violet, squinting      thinking
            brand blue, open       speaking
            purple, open           the sound is off (volume muted or zero): at rest, and while "speaking"
            amber or yellow        the same signals with the sound off: yellow blinks with purple between; amber
              with purple            stays steady beside the mouth's speaker, and takes turns with purple without it
            amber                  the hub is out of reach, or the satellite is down
            blinking yellow        something is waiting (an unread notification)
            pulsing amber          an alarm or a timer is ringing
            white and red in turn  the microphone was just turned on from the dashboard (the mouth: MIC ON)
            white, blinking        "Find my speaker" (the mouth: HERE); with the microphone muted the eyes stay
                                   red and blink to a dim red, twice a second, beside the zipped lips
            white, open            a wake word test runs (the mouth: TEST); cyan and a smile: that try would
                                   have woken it
            bars (0 to 11)         the volume, for a moment, when it changes
            spinning               the satellite is starting
            red, amber in turn     the microphone was to be muted and may be open
    mouth   nothing / the time     idle (as configured)
            a wavy line            listening
            a dot going to and fro thinking
            lips                   speaking, following the voice's own timeline when there is one
            a speaker, crossed out the sound is off: instead of the idle mouth, and instead of the lips; beside the
                                   offline mark when the hub is out of reach
            MIC ON?                the microphone was to be muted and may be open
            scrolling text         a notification, a card's title, a short reply, an alarm's label
            the temperature        a weather card, with its icon

The faceplate forgets everything when it resets (it does so on a brown-out, and when its serial
port is opened). The link reports every start, and the director then draws everything again.
"""

from __future__ import annotations

import logging
import math
import random
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Deque, Dict, List, NamedTuple, Optional, Tuple

from .. import indicator
from ..state import Snapshot
from .info import Weather, date_text
from . import glyphs, protocol
from .bitmap import HEIGHT, WIDTH, Bitmap, blank
from .schedule import Item, News, Schedule
from .speechsync import SpeechSync

log = logging.getLogger("thalovant.devices.mark1.director")

Rgb = Tuple[int, int, int]

BRAND: Rgb = (125, 143, 255)
CYAN: Rgb = (26, 199, 255)
VIOLET: Rgb = (133, 71, 242)
AMBER: Rgb = (255, 128, 15)
YELLOW: Rgb = (255, 199, 31)
RED: Rgb = (255, 13, 13)
DARK: Rgb = (0, 0, 0)
GREY: Rgb = (70, 65, 69)            # what Mycroft's own units turn to when they shut down
WHITE: Rgb = (255, 255, 255)        # asked for from the dashboard: finding, and a wake word test

#: The microphone turned on from the dashboard: white and red, each this long.
OPENED_HALF_PERIOD = 0.5
#: Finding: the eyes' half period, and that of a muted microphone's red eyes (down to this, never dark).
FIND_HALF_PERIOD = 0.2
FIND_MUTED_HALF_PERIOD = 0.25
MUTED_DIM_RED: Rgb = (64, 0, 0)
#: A try of a wake word test that would have woken it: cyan eyes and a smile for this long.
HIT_SECONDS = 0.8
#: A waiting notification: the eyes are lit for this long, dark for this long (the same beat as the AIY lamps).
NOTIFY_HALF_PERIOD = indicator.NOTIFY_HALF_PERIOD
#: After the satellite process has not been seen, the eyes spin ("starting") for this long, not "down".
STARTUP_GRACE = 90.0
#: The wait, after the port opens, for the Arduino's own "Connected" banner before drawing anyway.
BOOT_WAIT = 2.5
BOOT_SETTLE = 0.6
#: The mouth's brightness is said again this often: the faceplate's menu changes it without saying so.
MOUTH_LEVEL_EVERY = 30.0
#: The mouth's brightness by day (the faceplate's own at start).
MOUTH_DAY_LEVEL = 16
#: Notifications and cards wait this long for the mouth to be free, then are dropped.
QUEUE_TTL = 90.0
MAX_QUEUE = 4
#: Replies of this many characters or fewer are shown when `messages.replies` is "short".
SHORT_REPLY = 24
#: The eyes of a muted microphone.
MUTED_RED = (255, 0, 0)
#: The eyes of a speaker that is off (the same purple as the AIY lamp's).
PURPLE: Rgb = indicator.SOUND_OFF_RGB
#: The mouth's pictures that say the sound is off.
SOUND_OFF_FACES = ("soundoff", "muted_soundoff", "offline_soundoff")
#: How long the lips stay closed waiting for a satellite that describes its speech, before the generic movement
#: takes over: the answer is still being synthesised, and a mouth that talks before there is sound looks wrong.
SILENT_WAIT = 8.0
CLOSED_LIPS = 4
#: The mouth shapes of a generic talking movement, at FLAP_HZ shapes a second.
FLAP = (2, 0, 3, 4, 2, 6, 0, 5, 4, 3, 2, 4)
FLAP_HZ = 7.0
VISEME_MIN_GAP = 0.06
#: Drawn lips (firmware 1.6): the width and the opening each of the seven shapes asks for.
LIPS = {0: (22, 6), 1: (10, 3), 2: (18, 5), 3: (24, 2), 4: (18, 0), 5: (16, 2), 6: (18, 1)}
#: How often the lips may be redrawn, and how far they go towards what is asked each time (closing is quicker, so
#: that b, p and m snap shut).
LIPS_MIN_GAP = 0.04
LIPS_EASE = 0.6
LIPS_CLOSE_EASE = 0.85
#: Eyes that follow the voice: the share of their brightness in silence, how long they take to fall back, the
#: least time between two changes, and the dimmest setting worth moving (the night's is lower).
GLOW_FLOOR = 0.55
GLOW_FALL_SECONDS = 0.3
GLOW_MIN_GAP = 0.08
GLOW_MIN_BASE = 8
#: A request that failed: how long the frown stays once the assistant is quiet again, and how long the failure
#: waits for that before it is forgotten.
FROWN_SECONDS = 2.5
UPSET_SECONDS = 30.0
#: The eyes turn amber for a timer's last seconds.
TIMER_LAST_SECONDS = 10.0
#: A confirmation (an alarm set, snoozed, cancelled) waits this long for the conversation to end, then is dropped.
CONFIRM_WAIT = 30.0
#: How long after a confirmation began a reply is not scrolled as well: the picture said it.
CONFIRM_SPEAKS_FOR = 10.0
#: Bells, then (an alarm) the time or (a timer) `0:00`, between two readings of a ringing item's label.
RING_SECONDS = 4.0
RING_BELLS_SECONDS = 2.4
RING_FRAME_SECONDS = 0.4
ZERO_FRAME_SECONDS = 0.5
#: A timer's last minute has the mouth to itself: no text or card comes before it.
TIMER_FINAL_SECONDS = 60.0
#: How long a weather card is up before a timer about to end takes the mouth back.
CARD_OVER_TIMER_SECONDS = 10.0
#: At night a long timer shows for this long, between this much of the dark face.
NIGHT_TIMER_PAGE_SECONDS = 5.0
NIGHT_DARK_PAGE_SECONDS = 25.0
#: Seconds each page of the idle mouth stays when an alarm or a long timer takes turns with it.
IDLE_PAGE_SECONDS = 20.0
#: What stands still on the mouth: drawn again now and then, and the eyes may glance about while it is up.
STILL_FACES = ("blank", "clock", "icon", "smile", "weather", "date", "word", "timer", "alarm", "cancelled",
               "alarmdot")
LONG_TIMER_PAGE_SECONDS = 20.0
ALARM_PAGE_SECONDS = 6.0
#: The shortest sleep time sent: this program may be quiet for 30 seconds on the stock line.
SLEEP_LEAST = 45
#: Before 1.6 a change of brightness redraws open eyes over a blink: none while one runs.
GLOW_BLINK_PAUSE = 0.4
#: A smile when a conversation ends, as people close one.
SMILE_SECONDS = 1.2
#: A person at rest blinks fifteen to twenty times a minute, unevenly: mostly every two to five seconds, sometimes
#: after a long stare, now and then twice in a row.
BLINK_MEDIAN = 3.4
BLINK_SPREAD = 0.45                  # of the logarithm: a long tail towards the stare, none towards a flutter
BLINK_LIMITS = (1.6, 9.0)
DOUBLE_BLINK_SHARE = 0.12
DOUBLE_BLINK_GAP = 0.45              # the firmware's blink takes about this long
#: A glance to one side, only while nothing is going on.
GLANCE_RANGE = (25.0, 80.0)
GLANCE_SECONDS = 1.4
PULSE_PERIOD = 1.1
PULSE_EVERY = 0.2
#: The faceplate's own menu blanks the mouth when it closes and does not say so: a picture that is meant to
#: stay is drawn again this often (drawing over itself does not flash).
REASSERT_SECONDS = 45.0
#: A reply that no turn of speech followed within this long is shown anyway (a typed question, a muted speaker).
REPLY_WAIT = 3.0
#: After the menu's reboot or shutdown the face is left alone this long; a system that is still up then is not going down.
GOODBYE_SECONDS = 90.0
#: A brightness the faceplate reports within this many seconds of one we sent is our own echo.
ECHO_WINDOW = 4.0


class EyesPlan(NamedTuple):
    color: Rgb
    level: int
    #: "open", "narrow", "spin", "pulse", "volume" or "notify" (blinking)
    mode: str = "open"
    volume: int = 0
    #: What a blink shows between two flashes of `color`; None: dark. (The faceplate can only blink to dark, so a
    #: blink with a colour between is run from here.)
    gap: Optional[Rgb] = None
    #: A blink's half period; None: a waiting notification's.
    half: Optional[float] = None


class TextItem:
    """Text to scroll across the mouth, in the pieces that fit a line."""

    _serial = 0

    def __init__(self, text: str, *, source: str, repeat: int = 1, loop: bool = False, queued_at: float = 0.0) -> None:
        TextItem._serial += 1
        self.serial = TextItem._serial
        self.text = text
        self.chunks = protocol.chunk_text(text)
        self.source = source
        self.repeat_left = max(1, repeat)
        self.loop = loop
        self.queued_at = queued_at
        self.index = 0
        self.until = 0.0
        self.started = False


#: The menu's choices that act on this computer. They are only as trustworthy as whatever says it is the faceplate.
SYSTEM_CHOICES = ("reboot", "shutdown", "ssh_on", "ssh_off", "wifi", "factory_reset")


class System:
    """What the faceplate's menu may do to this computer. Replaceable, so that tests touch nothing."""

    def going_down(self) -> bool:
        """Is the computer shutting down or restarting?"""
        import subprocess

        try:
            done = subprocess.run(["systemctl", "is-system-running"], capture_output=True, text=True, timeout=3, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return done.stdout.strip() == "stopping"

    def reboot(self) -> None:
        self._run(["systemctl", "reboot"])

    def shutdown(self) -> None:
        self._run(["systemctl", "poweroff"])

    def ssh(self, enable: bool) -> None:
        self._run(["systemctl", "enable" if enable else "disable", "--now", "ssh"])

    def run(self, command: str) -> None:
        import shlex

        # As a transient unit of its own, so that it is not confined by this daemon's read-only filesystem.
        self._run(["systemd-run", "--no-block", "--collect", "--quiet"] + shlex.split(command))

    @staticmethod
    def _run(argv: List[str]) -> None:
        import subprocess

        import threading

        try:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            log.error("could not run %s: %s", argv[0], error)
            return

        def reap() -> None:
            code = child.wait()
            if code:
                log.error("%s exited with status %d", argv[0], code)

        threading.Thread(target=reap, name="menu-command", daemon=True).start()


class Director:
    def __init__(self, cfg: Any, link: Any, actions: Any, *, now: Callable[[], float] = time.monotonic,
                 local_time: Callable[[], datetime] = datetime.now, rng: Optional[random.Random] = None,
                 sync: Optional[SpeechSync] = None, system: Optional[System] = None,
                 load_level: Optional[Callable[[], Optional[int]]] = None,
                 save_level: Optional[Callable[[int], None]] = None,
                 trusted: Optional[Callable[[], bool]] = None) -> None:
        """`trusted` says whether the menu's choices may act on this computer (`SYSTEM_CHOICES`); without it they may not."""
        self._trusted = trusted or (lambda: False)
        self.cfg = cfg
        self.link = link
        self.actions = actions
        self._now = now
        self._local = local_time
        self._rng = rng or random.Random()
        self.sync = sync
        self.system = system or System()
        self._save_level = save_level or (lambda level: None)
        saved = load_level() if load_level else None
        self.user_level: int = saved if isinstance(saved, int) and 1 <= saved <= 30 else int(cfg.eyes.level)
        self.started = now()
        # the link
        self._ready_at: Optional[float] = None
        self._force_redraw = True
        self.firmware: Optional[str] = None
        self._effects = False                    # our firmware: the faceplate flashes, pulses and dims the mouth
        self._expressive = False                 # and, from 1.6, draws lips, fades, scrolls at a speed and can sleep
        self._settings_sent = False
        self._lips = [18.0, 0.0]                 # the lips as they are, and as they were last said
        self._lips_sent: Optional[Tuple[int, int]] = None
        self._glow = 0.0
        self._glow_at = 0.0
        self._errors: Optional[int] = None
        self._upset_at: Optional[float] = None
        self._frown_until = 0.0
        self._glow_tick = 0.0
        self._glow_pause_until = 0.0
        self._glow_level: Optional[int] = None
        self._mouth_level: Optional[int] = None
        self._mouth_level_at = 0.0
        # what is on the faceplate now
        self._eyes: Optional[EyesPlan] = None
        self._mouth: Optional[tuple] = None
        # satellite edges
        self._seeded = False
        self._prev_state = "down"
        self._prev_state_serial = -1
        self._seen_cards: set = set()
        self._seen_notes: set = set()
        self._last_reply_at = 0.0
        self._pending_reply: Optional[Tuple[float, str, float]] = None      # (written at, text, first seen)
        self._saw_speaking = False
        #: "Find" and a wake word test, as the state file asks for them.
        self.asked = indicator.Asked(hit_seconds=HIT_SECONDS)
        self.mic_muted = False                   # the daemon says; the face shows it
        self.mic_open = False                    # to be muted and not seen so: the face warns of it
        self.mic_remote = False                  # muted from the dashboard, as the state file says
        self.shows_mute = False                  # whether the last tick left the face saying muted
        self.drew = False                        # whether the last tick got as far as drawing the face
        self._ringing = False
        self._spoken = ""                        # the reply the mouth is saying
        self._speak_since = 0.0
        self._heard_sync = False
        #: What the idle mouth shows in turn (`mouth.idle: info`); the daemon gives it a way to ask the weather.
        self.weather = Weather(None, question=cfg.info.question, every_minutes=cfg.info.weather_every_minutes,
                               monotonic=now)
        self._info_since = now()
        self._spoke = False
        self._smile_until = 0.0
        self._reply_before_turn = 0.0
        self._mouth_drawn_at = 0.0
        self._last_track = ""
        self._prev_ringing: Optional[str] = None
        #: The household's alarms and timers; the daemon gives it a way to ask for the whole list.
        self.schedule = Schedule()
        self._confirm: Optional[Tuple[News, float]] = None
        self._confirm_since: Optional[float] = None
        self._confirmed_at = float("-inf")
        self._ring_kind = ""
        self._ring_since = 0.0
        # text
        self._text: Optional[TextItem] = None
        self._queue: Deque[TextItem] = deque()
        self._alarm_item: Optional[TextItem] = None
        # transient overrides
        self._clock_until = 0.0
        self._vol_percent: Optional[int] = None
        self._vol_until = 0.0
        self._vol_seen: Optional[int] = None
        self._card_first_seen: Dict[Any, float] = {}
        # animators
        self._next_blink = now() + self._blink_delay()
        self._double_blink = False
        self._next_glance = now() + self._rng.uniform(*GLANCE_RANGE)
        self._unlook: Optional[Tuple[float, str]] = None
        self._shape_sent: Optional[int] = None
        self._shape_at = 0.0
        self._pulse_at = 0.0
        self._notify_since, self._notify_lit = 0.0, True
        self._level_sent: Deque[Tuple[float, int]] = deque(maxlen=64)
        self._script: List[Tuple[float, Callable[[], None]]] = []
        self._suspend_until = 0.0
        self.log: Deque[str] = deque(maxlen=50)

    # ------------------------------------------------------------------------------------------
    # what the faceplate tells us
    # ------------------------------------------------------------------------------------------

    def handle(self, kind: str, event: Any, now: float) -> None:
        if kind == "connect":
            self._ready_at = now + BOOT_WAIT
            self._force_redraw = True
        elif kind == "boot":
            self._set_firmware(event.value)
            self._ready_at = now + BOOT_SETTLE
            self._force_redraw = True
        elif kind == "version":
            self._set_firmware(event.value)
        elif kind == protocol.ASLEEP:
            self._force_redraw = True            # it thought nobody was there: draw the scene again
        elif kind == "redraw":
            self._force_redraw = True            # the link lost something, or has only now become good
        elif kind == "disconnect":
            self._ready_at = None
        elif kind == protocol.BUTTON:
            if self.cfg.buttons.enabled:
                # Muted, or meant to be: a press starts no turn, it only silences what rings or talks.
                if (self.mic_muted or self.mic_open or self.mic_remote) and not self._ringing:
                    self.actions.stop()
                else:
                    self.actions.press()
        elif kind in (protocol.VOLUME_UP, protocol.VOLUME_DOWN):
            if self.cfg.buttons.enabled:
                self._knob(+1 if kind == protocol.VOLUME_UP else -1, now)
        elif kind == protocol.BRIGHTNESS:
            self._brightness_reported(int(event.value), now)
        elif kind == protocol.MENU:
            self._mouth_level = None             # the menu sets the mouth's brightness its own way
            self._menu(event.value, now)

    def _set_firmware(self, version: str) -> None:
        self.firmware = version
        effects, expressive = protocol.has_fast_link(version), protocol.has_expressions(version)
        if effects != self._effects or expressive != self._expressive:
            self._effects, self._expressive = effects, expressive
            self._force_redraw = True            # what moves is now (or no longer) the faceplate's to run

    def _knob(self, direction: int, now: float) -> None:
        step = int(self.cfg.volume.step)
        known = self._vol_percent if self._vol_percent is not None else 50
        self._vol_percent = max(0, min(100, known + direction * step))
        self._vol_until = now + float(self.cfg.volume.show_seconds)
        self.actions.volume(direction * step)

    def _brightness_reported(self, level: int, now: float) -> None:
        # The faceplate prints a brightness whenever it changes, ours included. Only one we did not send
        # is somebody turning the knob in the faceplate's own menu ("ILLUM").
        if any(sent == level and now - at <= ECHO_WINDOW for at, sent in self._level_sent):
            return
        if self._night():
            # The knob in the menu at night moves the dimmed level, not the day's: keeping it would leave the
            # eyes dim all next morning. The plan puts the night level back.
            pass
        elif 1 <= level <= 30 and level != self.user_level:
            self.user_level = level
            self._save_level(level)
            log.info("the brightness was set to %d from the faceplate's menu", level)
        if self._eyes is not None:
            self._eyes = self._eyes._replace(level=level)

    def _menu(self, choice: str, now: float) -> None:
        menu = self.cfg.menu
        log.info("faceplate menu: %s", choice)
        if choice in SYSTEM_CHOICES and not self._trusted():
            log.warning("faceplate menu: %s ignored: the faceplate is not on a serial port of this computer", choice)
            self.offer_text("NOT ALLOWED", source="menu", now=now)
        elif choice in ("reboot", "shutdown"):
            if not (menu.reboot if choice == "reboot" else menu.shutdown):
                self.offer_text("NOT ALLOWED", source="menu", now=now)
                return
            self._goodbye(now)
            (self.system.reboot if choice == "reboot" else self.system.shutdown)()
        elif choice in ("ssh_on", "ssh_off"):
            if not menu.ssh:
                self.offer_text("NOT ALLOWED", source="menu", now=now)
                return
            self.system.ssh(choice == "ssh_on")
            self.offer_text("SSH ON" if choice == "ssh_on" else "SSH OFF", source="menu", now=now)
        elif choice == "wifi":
            if menu.wifi_command:
                self._run_command(menu.wifi_command)
            else:
                self.offer_text("WIFI SETUP IS NOT SET UP", source="menu", now=now)
        elif choice == "factory_reset":
            if menu.factory_reset_command:
                self._run_command(menu.factory_reset_command)
            else:
                self.offer_text("NOT SUPPORTED", source="menu", now=now)
        elif choice == "demo":
            self.demo(now)

    def _run_command(self, command: str) -> None:
        try:
            self.system.run(command)
        except (ValueError, OSError) as error:
            log.error("could not run %r: %s", command, error)

    def _goodbye(self, now: float) -> None:
        """Grey eyes going round and a dark mouth, as Mycroft's own units do on the way down."""
        self.link.drop_pending()
        self.link.send(protocol.eyes_color(GREY))
        self.link.send(protocol.eyes_spin(12000))
        self.link.send("mouth.reset")
        self._suspend_until = now + GOODBYE_SECONDS

    # ------------------------------------------------------------------------------------------
    # asking for something to be shown (the control socket, the menu, the tests)
    # ------------------------------------------------------------------------------------------

    def offer_text(self, text: str, *, source: str, now: Optional[float] = None, repeat: Optional[int] = None) -> bool:
        now = self._now() if now is None else now
        shown = protocol.sanitize_text(protocol.shorten(text, int(self.cfg.messages.max_chars)))
        if not shown or (source == "reply" and now - self._confirmed_at < CONFIRM_SPEAKS_FOR):
            return False
        item = TextItem(shown, source=source, repeat=repeat or int(self.cfg.messages.repeat), queued_at=now)
        self._queue.append(item)
        while len(self._queue) > MAX_QUEUE:
            self._queue.popleft()
        return True

    def show_time(self, seconds: Optional[float] = None, now: Optional[float] = None) -> None:
        now = self._now() if now is None else now
        self._clock_until = now + float(seconds if seconds is not None else self.cfg.clock.show_seconds)

    def demo(self, now: float) -> None:
        """A short show of everything: colours, a squint, the volume bars, a message and the time."""
        steps: List[Tuple[float, Callable[[], None]]] = []
        send = self.link.send
        t = 0.0
        for colour in (RED, AMBER, YELLOW, (0, 255, 0), CYAN, BRAND):
            steps.append((t, lambda c=colour: send(protocol.eyes_color(c))))
            t += 0.5
        steps.append((t, lambda: send(protocol.eyes_anim("blink", "b"))))
        steps.append((t + 0.8, lambda: send(protocol.eyes_anim("narrow", "b"))))
        steps.append((t + 1.8, lambda: send(protocol.eyes_anim("widen", "b"))))
        t += 3.0
        for level in (2, 5, 8, 11):
            steps.append((t, lambda n=level: send(protocol.eyes_volume(n))))
            t += 0.5
        steps.append((t, lambda: send("eyes.reset")))
        steps.append((t + 0.3, lambda: [send(line) for line in protocol.text_lines("HELLO, I AM THALOVANT")]))
        t += 8.0
        steps.append((t, lambda: send("mouth.reset")))
        steps.append((t + 0.2, lambda: [send(line) for line in protocol.icon_lines(
            glyphs.time_face(self._local().hour, self._local().minute, twelve=self._twelve_hour()))]))
        t += 4.0
        steps.append((t, lambda: send("mouth.reset")))
        self._script = [(now + at, fn) for at, fn in steps]
        self._suspend_until = now + t + 0.5

    # ------------------------------------------------------------------------------------------
    # the tick
    # ------------------------------------------------------------------------------------------

    def tick(self, snap: Snapshot, now: float) -> None:
        self.shows_mute = self.drew = False      # until this tick has drawn it
        self.asked.look(snap, now)               # timed from first sight, drawn or not
        self._observe(snap, now)
        self._observe_failures(snap, now)
        news = self.schedule.tick(snap, now, self._local().timestamp())
        if news is not None and (self.cfg.mouth.timers if news.item.kind == "timer" else self.cfg.mouth.alarms):
            self._confirm, self._confirm_since = (news, now), None
        if not self._ready(now):
            return
        if self._script:
            self._run_script(now)
            return
        if now < self._suspend_until:
            return
        if self._suspend_until and now >= self._suspend_until:
            self._suspend_until = 0.0
            self._force_redraw = True
        if self._force_redraw:
            self._eyes = None
            self._mouth = None
            self._mouth_level = None
            self._settings_sent = False
            self._glow_level = None
            self._force_redraw = False
            self.link.send("system.version")
        self._admit_text(snap, now)
        mouth = self._mouth_plan(snap, now)
        self._apply_eyes(self._with_sound_off(self._eyes_plan(snap, now), mouth, snap, now), now)
        self._apply_mouth(mouth, now)
        self._apply_mouth_level(now)
        self._apply_settings()
        self._animate(snap, now)
        self.drew = True
        self.shows_mute = self.mic_muted and not self._ringing         # a ringing alarm's amber eyes come first

    def _observe_failures(self, snap: Snapshot, now: float) -> None:
        """A request that failed shows while the apology is said, and as a frown after it."""
        if not snap.alive:
            return
        if self._errors is not None and snap.errors > self._errors:       # only spoken requests are counted
            self._upset_at, self._frown_until = now, 0.0
        self._errors = snap.errors
        if self._upset_at is None:
            return
        if now - self._upset_at > UPSET_SECONDS:
            self._upset_at = None
        elif now - self._upset_at >= 0.3 and not snap.busy and self._conv_state(snap, now) == "listening":
            self._upset_at, self._frown_until = None, now + FROWN_SECONDS

    def _upset(self, now: float) -> bool:
        return self._upset_at is not None or now < self._frown_until

    def _running(self, snap: Snapshot) -> List[Item]:
        """The timers running, the one that ends first first."""
        return [i for i in self.schedule.waiting(snap, self._local().timestamp()) if i.kind == "timer"]

    def _timers(self, snap: Snapshot) -> List[Item]:
        """The timers the mouth shows."""
        return self._running(snap) if self.cfg.mouth.timers else []

    def _timer_left(self, snap: Snapshot) -> Optional[float]:
        timers = self._running(snap)                      # the eyes warn of the end, whatever the mouth shows
        return timers[0].due - self._local().timestamp() if timers else None

    def _next_alarm(self, snap: Snapshot) -> Optional[Item]:
        """The next alarm (or snooze), when it is near enough to be worth the face."""
        if not self.cfg.mouth.alarms:
            return None
        wall = self._local().timestamp()
        ahead = float(self.cfg.mouth.alarm_ahead_hours) * 3600.0
        return next((i for i in self.schedule.waiting(snap, wall) if i.kind == "alarm" and i.due - wall <= ahead), None)

    def blank(self) -> None:
        """Take "muted" off a face that the last tick could not draw on (its link set up again, a demonstration, the
        menu): the red eyes, which `eyes.reset` would only draw again, and the zipped lips."""
        if self._expressive:
            self.link.send(protocol.eyes_fade(0))          # at once, not faded out of the red
        self.link.send(protocol.eyes_color(tuple(self.cfg.eyes.color)))
        self.link.send("mouth.reset")
        self._force_redraw = True

    def _ready(self, now: float) -> bool:
        return bool(self.link.connected) and self._ready_at is not None and now >= self._ready_at

    def _run_script(self, now: float) -> None:
        due = [item for item in self._script if item[0] <= now]
        self._script = [item for item in self._script if item[0] > now]
        for _at, fn in due:
            fn()
        if not self._script:
            self._force_redraw = True

    # ------------------------------------------------------------------------------------------
    # noticing what changed in the satellite
    # ------------------------------------------------------------------------------------------

    def _twelve_hour(self, snap: Optional[Snapshot] = None) -> bool:
        style = self.cfg.clock.style
        if style != "auto":
            return style == "12h"
        if snap is not None and snap.clock in ("full", "half"):
            return snap.clock == "half"
        return False

    def _conv_state(self, snap: Snapshot, now: float) -> str:
        if snap.state == "thinking" and self.weather.asking(now):
            return "listening"           # our own quiet weather question is not a conversation
        if not snap.alive and now - self.started < STARTUP_GRACE:
            return "starting"            # the satellite takes a minute to come up; that is not an outage
        return snap.state

    def rings(self, snap: Snapshot) -> bool:
        """Whether a tick with this would put a ringing alarm on the face."""
        return self._alarm_active(snap)

    def _alarm_active(self, snap: Snapshot) -> bool:
        return snap.alarm_ringing is not None and not snap.alarm_paused

    def _observe(self, snap: Snapshot, now: float) -> None:
        if not snap.alive:
            self._prev_state = snap.state
            return
        # A turn begins: the reply on file now is the last turn's, not what the mouth will be saying.
        if snap.state != self._prev_state and (snap.state == "hearing" or
                                               (snap.state == "thinking" and self._prev_state != "hearing")):
            self._reply_before_turn = snap.reply_at
            self._upset_at, self._frown_until = None, 0.0           # the last request's failure is not this one's
        if snap.state != self._prev_state:
            if self._prev_state == "speaking":
                self._spoke = True
                self._next_blink = min(self._next_blink, now + 0.15)       # a blink closes what was said
            elif self._prev_state == "listening" and snap.state == "hearing":
                self._next_blink = min(self._next_blink, now + 0.25)       # and one takes in what is asked
            if snap.state == "listening" and self._spoke:
                self._spoke = False
                self._smile_until = now + SMILE_SECONDS
        if not self._seeded:
            # What was already there when this daemon started is history, not news.
            self._seeded = True
            self._seen_notes = {_ident(n.get("id")) for n in snap.notifications}
            if snap.card:
                key = (_ident(snap.card.get("id")), _ident(snap.card.get("shown_at")))
                self._seen_cards.add(key)
                self._card_first_seen[key] = now        # a weather card that was up at start-up is shown as long as any other
            self._last_reply_at = snap.reply_at
            self._vol_seen = snap.volume_percent
            self._vol_percent = snap.volume_percent
            self._last_track = self._track_of(snap)
            self._prev_ringing = None
        else:
            self._observe_news(snap, now)
        self._prev_state = snap.state

    def _track_of(self, snap: Snapshot) -> str:
        playing = snap.now_playing
        if playing and playing.get("state") == "playing":
            return "%s|%s" % (playing.get("id", ""), playing.get("title", ""))
        return ""

    def _observe_news(self, snap: Snapshot, now: float) -> None:
        cfg = self.cfg.messages
        # an alarm starting or ending
        ringing = snap.alarm_ringing
        key = None if ringing is None else str(ringing.get("id", "ring"))
        if key != self._prev_ringing:
            self._alarm_item = None
            if ringing is not None:
                label = str(ringing.get("label") or "").strip()
                kind = str(ringing.get("kind") or "alarm")
                self._ring_kind, self._ring_since = kind, now
                # A reminder is its words. An alarm or a timer is a picture, with its name read between.
                words = label or ("REMINDER" if kind == "reminder" else "")
                text = protocol.sanitize_text(words)
                if text:
                    self._alarm_item = TextItem(text, source="alarm", loop=True)
            if ringing is not None:
                self._pending_reply = None             # what the ring says of itself is on the face already
            self._prev_ringing = key
        # volume changed by somebody else (the app, the hub, a spoken "louder")
        if snap.volume_percent is not None:
            shown = snap.volume_percent            # what is heard: 0 when muted
            if self._vol_seen is not None and shown != self._vol_seen:
                self._vol_percent = shown
                self._vol_until = now + float(self.cfg.volume.show_seconds)
            elif self._vol_until <= now:
                self._vol_percent = shown
            self._vol_seen = shown
        # a new notification
        if cfg.notifications:
            for note in snap.notifications:
                ident = _ident(note.get("id"))
                if ident in self._seen_notes:
                    continue
                self._seen_notes.add(ident)
                if note.get("read"):
                    continue
                title = str(note.get("title") or "")
                body = str(note.get("body") or "")
                self.offer_text("%s: %s" % (title, body) if title and body else (title or body), source="notification", now=now)
        # a new card
        if cfg.cards and snap.card:
            card_key = (_ident(snap.card.get("id")), _ident(snap.card.get("shown_at")))
            if card_key not in self._seen_cards:
                self._seen_cards.add(card_key)
                own = self.weather.asking(now)
                figures = self._card_weather(snap.card)
                if figures is not None:
                    self.weather.heard(figures[0], figures[1], now)
                self._card_first_seen[card_key] = float("-inf") if own else now
                if figures is None and not own:             # our own question never puts words on the mouth
                    text = card_text(snap.card)
                    if text:
                        self.offer_text(text, source="card", now=now)
        # a track started
        track = self._track_of(snap)
        if track and track != self._last_track and snap.now_playing:
            artist = str(snap.now_playing.get("artist") or "")
            title = str(snap.now_playing.get("title") or "")
            self.offer_text(" - ".join(x for x in (artist, title) if x), source="music", now=now, repeat=1)
        self._last_track = track
        # What was said is shown when it has been spoken, if it is short enough to read at a glance. The
        # satellite writes the reply and then (a moment later, in another write) says it is speaking, so a
        # reply is kept until the speech it belongs to is over, and not judged by the state at the instant it
        # is first seen.
        if (self.weather.asking(now) or snap.alarm_ringing is not None) and snap.reply_at > self._last_reply_at:
            self._last_reply_at = snap.reply_at          # not said to anybody: nothing to read
        if snap.reply_at > self._last_reply_at and (self._pending_reply is None or self._pending_reply[0] != snap.reply_at):
            self._pending_reply = (snap.reply_at, snap.reply, now)
            self._saw_speaking = snap.state == "speaking"
        if snap.state == "speaking":
            self._saw_speaking = True
        if self._pending_reply is not None:
            at, text, first_seen = self._pending_reply
            over = self._saw_speaking and snap.state != "speaking"
            never_spoken = not self._saw_speaking and now - first_seen >= REPLY_WAIT and snap.state != "speaking"
            if over or never_spoken:
                self._pending_reply = None
                self._last_reply_at = at
                mode = cfg.replies
                if mode != "off" and text:
                    # Simple Mode scrolls longer answers as well, still
                    # respecting "off", the character cap and alarm priority.
                    if self.cfg.simple_mode or mode == "all" or len(protocol.sanitize_text(text)) <= SHORT_REPLY:
                        self.offer_text(text, source="reply", now=now, repeat=1)

    # ------------------------------------------------------------------------------------------
    # the plan
    # ------------------------------------------------------------------------------------------

    def _night(self) -> bool:
        night = self.cfg.night
        if not night.enabled:
            return False
        local = self._local()
        minutes = local.hour * 60 + local.minute
        start = int(night.start[:2]) * 60 + int(night.start[3:])
        end = int(night.end[:2]) * 60 + int(night.end[3:])
        if start == end:
            return False
        return (start <= minutes < end) if start < end else (minutes >= start or minutes < end)

    def _base_level(self) -> int:
        return min(self.user_level, int(self.cfg.night.eyes_level)) if self._night() else self.user_level

    def _eyes_plan(self, snap: Snapshot, now: float) -> EyesPlan:
        base = self._base_level()
        colour = tuple(self.cfg.eyes.color)
        state = self._conv_state(snap, now)
        self._ringing = self._alarm_active(snap)
        if self._ringing:
            return EyesPlan(AMBER, self.user_level, "pulse")          # as bright as by day: this one is to be seen
        if self.mic_muted:
            if self.asked.finding:
                # Still red, and never dark: only dipping.
                return EyesPlan(MUTED_RED, self.user_level, "notify", gap=MUTED_DIM_RED, half=FIND_MUTED_HALF_PERIOD)
            # Solid red, open and still blinking; the volume knob keeps its bar.
            if now < self._vol_until and self._vol_percent is not None:
                return EyesPlan(MUTED_RED, base, "volume", self._volume_bars())
            return EyesPlan(MUTED_RED, base, "open")
        if self.mic_open:
            # Never the muted microphone's steady red: red and amber in turn (the knob still gets its bar).
            if now < self._vol_until and self._vol_percent is not None:
                return EyesPlan(AMBER, base, "volume", self._volume_bars())
            return EyesPlan(RED, base, "notify", gap=AMBER)
        # Asked for: as bright as by day, and no passing signal over them.
        if self.asked.opened:
            return EyesPlan(WHITE, self.user_level, "notify", gap=MUTED_RED, half=OPENED_HALF_PERIOD)
        if self.asked.finding:
            return EyesPlan(WHITE, self.user_level, "notify", half=FIND_HALF_PERIOD)
        if self.asked.testing:
            return EyesPlan(CYAN if self.asked.hit else WHITE, self.user_level, "open")
        mode = "open"
        if state == "starting":
            colour, mode = colour, "spin"
        elif state == "down":
            colour, base = AMBER, min(base, 6)
        elif state == "hearing":
            colour = CYAN
        elif state == "thinking":
            colour, mode = VIOLET, "narrow"
        elif state == "speaking":
            if snap.sound_off:
                colour = PURPLE
        else:   # listening for the wake word
            if snap.hub_connected is False:
                colour = AMBER
            elif snap.unread > 0 and self.cfg.messages.notifications:
                colour, mode = YELLOW, "notify"
            elif snap.sound_off:
                colour = PURPLE
        if state in ("thinking", "speaking", "listening") and self._upset(now):
            colour, mode = AMBER, "open"
        elif state == "listening" and mode in ("open", "notify"):
            left = self._timer_left(snap)
            if left is not None and left <= TIMER_LAST_SECONDS:
                colour, mode = AMBER, "open"
        if now < self._vol_until and self._vol_percent is not None and mode != "spin":
            return EyesPlan(colour, base, "volume", self._volume_bars())
        return EyesPlan(colour, base, mode)

    def _with_sound_off(self, eyes: EyesPlan, mouth: tuple, snap: Snapshot, now: float) -> EyesPlan:
        """While the sound is off, a signal in the eyes does not hide it. A waiting notification's yellow blinks with
        purple between. Amber (out of reach, a failure, a timer's end) stays as it is while the mouth shows the
        speaker; when the mouth is busy with something else, the eyes take turns, amber and purple."""
        if (not snap.sound_off or eyes.mode not in ("open", "notify") or eyes.color not in (AMBER, YELLOW)
                or self._conv_state(snap, now) not in ("listening", "speaking")):
            return eyes
        if eyes.mode == "open" and mouth[0] == "icon" and mouth[1] in SOUND_OFF_FACES:
            return eyes
        return eyes._replace(mode="notify", gap=PURPLE)

    def _volume_bars(self) -> int:
        return max(0, min(11, int(round((self._vol_percent or 0) * 11 / 100.0))))

    def _admit_text(self, snap: Snapshot, now: float) -> None:
        """Start the next queued text when the mouth is free for it."""
        if self.asked.opened or self.asked.finding or self.asked.testing:
            return
        if self._text is not None:
            if snap.busy or self._alarm_active(snap):
                self._text = None            # a conversation takes the mouth; the text is not worth interrupting it for
            return
        while self._queue and now - self._queue[0].queued_at > QUEUE_TTL:
            self._queue.popleft()
        short = self._short_timer(snap)
        if short is not None and short[1] <= TIMER_FINAL_SECONDS:
            return                                   # what waits to be read, waits until the timer has ended
        if self._queue and not snap.busy and not self._alarm_active(snap) and self._conv_state(snap, now) == "listening":
            self._text = self._queue.popleft()

    def _card_weather(self, card: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """(temperature, icon) of a weather card: the plain kind, or the weather skill's laid-out forecast
        (`kind: layout`, `id: weather`, its figures under `data`)."""
        if card.get("kind") == "weather":
            source, icon = card.get("figures"), card.get("icon")
        elif card.get("kind") == "layout" and card.get("id") == "weather" and isinstance(card.get("data"), dict):
            data = card["data"]
            source = data if data.get("temperature") not in (None, "") else data.get("figures")
            icon = data.get("icon") or card.get("icon")
        else:
            return None
        temperature = protocol.temperature_text(source.get("temperature")) if isinstance(source, dict) else None
        if temperature is None:
            return None
        return temperature, icon if isinstance(icon, str) else ""

    def _mouth_plan(self, snap: Snapshot, now: float) -> tuple:
        state = self._conv_state(snap, now)
        if self._alarm_active(snap) and (self._alarm_item is not None or self._ring_kind != "reminder"):
            return self._ring_plan(snap, now)
        short = self._short_timer(snap)
        final = short if short is not None and short[1] <= TIMER_FINAL_SECONDS else None
        if self.mic_muted and self.asked.finding:
            return ("icon", "muted_soundoff" if snap.sound_off else "muted")        # the zipped lips stay
        if self.mic_muted and (state != "speaking" or snap.sound_off):
            # Zipped lips (beside a crossed-out speaker when the sound is off too), unless there is something to read
            # or a timer about to end.
            if final is not None:
                return final
            if self._text is not None:
                return ("text", self._text.serial)
            return short or ("icon", "muted_soundoff" if snap.sound_off else "muted")
        if self.mic_open and (state != "speaking" or snap.sound_off):
            # Nothing waiting to be read comes before this; a timer in its last minute does.
            return final if final is not None else ("icon", "micopen")
        if self.asked.opened:
            return ("word", "MIC ON")
        if self.asked.finding:
            return ("word", "HERE")
        if self.asked.testing:
            return ("smile",) if self.asked.hit else ("word", "TEST")
        if state == "hearing":
            return ("listen",)
        if state == "thinking":
            return ("think",)
        if state == "speaking":
            return ("icon", "soundoff") if snap.sound_off else ("speak",)       # no lips for words nobody hears
        if now < self._frown_until:
            return ("icon", "frown")
        if state == "listening":
            confirm = self._confirm_plan(snap, now)
            if confirm is not None:
                return confirm
            if final is not None:
                return final
        if self._text is not None:
            return ("text", self._text.serial)
        if now < self._clock_until:
            return ("clock",) + self._clock_key(snap)
        if snap.card and self.cfg.messages.cards:
            weather = self._card_weather(snap.card)
            if weather is not None:
                key = (_ident(snap.card.get("id")), _ident(snap.card.get("shown_at")))
                first = self._card_first_seen.get(key, now)
                if now - first <= (CARD_OVER_TIMER_SECONDS if short is not None else 120.0):
                    return ("weather", weather[0], weather[1])
        if state in ("down",) :
            return ("icon", "warning")
        if state == "starting":
            return ("blank",)
        if state == "listening" and short is not None:
            return short                                    # timers ring without the hub
        if state == "listening" and snap.hub_connected is not False and now < self._smile_until \
                and self.cfg.mouth.smile_after and not snap.sound_off:
            return ("smile",)
        return self._idle_plan(snap, now)

    def _idle_plan(self, snap: Snapshot, now: float) -> tuple:
        """The face with nothing going on, taking turns with a long timer and the next alarm."""
        idle = self.cfg.mouth.idle
        night_quiet = self._night() and not self.cfg.night.clock
        offline = snap.hub_connected is False
        if idle == "info" and not night_quiet and not offline and not snap.sound_off:
            pages = self._info_pages(snap, now)
        else:
            if offline:
                base: tuple = ("icon", "offline")
            elif idle == "clock" and not night_quiet:
                base = ("clock",) + self._clock_key(snap)
            elif snap.now_playing and snap.now_playing.get("state") == "playing":
                base = ("icon", "music")
            elif snap.unread > 0 and self.cfg.messages.notifications:
                base = ("icon", "mail")
            elif idle == "smile" and not night_quiet:
                base = ("smile",)
            else:
                base = ("blank",)
            # The crossed-out speaker takes the idle face's place, by night too, and stands beside the offline mark.
            # The envelope makes way for it (the eyes blink yellow for as long as something waits).
            if snap.sound_off:
                base = ("icon", "offline_soundoff" if offline else "soundoff")
            pages = [(IDLE_PAGE_SECONDS, base)]
        alarm = self._next_alarm(snap)
        timers = self._timers(snap) if snap.state == "listening" else []
        timer = self._timer_plan(timers[0], len(timers) - 1) if timers else None
        if night_quiet:
            # A dark room stays nearly dark: one LED says an alarm is set, a running timer is glimpsed now and then.
            plan = pages[0][1]
            if alarm is not None and plan == ("blank",):
                plan = ("alarmdot",)
            elif alarm is not None and plan == ("icon", "soundoff"):
                plan = ("icon", "soundoff", True)             # with the same LED in the corner
            if timer is None:
                return plan
            pages = [(NIGHT_DARK_PAGE_SECONDS, plan), (NIGHT_TIMER_PAGE_SECONDS, timer)]
        else:
            if timer is not None:
                pages.append((LONG_TIMER_PAGE_SECONDS, timer))
            if alarm is not None:
                pages.append((ALARM_PAGE_SECONDS, self._alarm_plan(snap, alarm)))
        total = sum(seconds for seconds, _ in pages)
        if total <= 0:
            return ("blank",)
        at = (now - self._info_since) % total
        for seconds, plan in pages:
            if at < seconds:
                return plan
            at -= seconds
        return pages[0][1]

    def _info_pages(self, snap: Snapshot, now: float) -> List[Tuple[float, tuple]]:
        """The time, the date and the temperature, one after the other."""
        weather = self.weather.current(now)
        return [(float(self.cfg.info.time_seconds), ("clock",) + self._clock_key(snap)),
                (float(self.cfg.info.date_seconds), ("date", date_text(self._local()))),
                (float(self.cfg.info.weather_seconds) if weather else 0.0,
                 ("weather",) + weather if weather else ("blank",))]

    # -- alarms and timers on the mouth --------------------------------------------------------

    def _timer_plan(self, item: Item, more: int = 0) -> tuple:
        left = max(0, int(math.ceil(item.due - self._local().timestamp())))
        if left >= 100 * 60:
            left = min(99 * 3600 + 59 * 60, int(math.ceil(left / 60.0)) * 60)    # shown in minutes: redrawn each minute
        bar = None
        if item.duration:
            bar = max(1 if left else 0, min(WIDTH, int(math.ceil(WIDTH * left / item.duration))))
        return ("timer", left, bar, more)

    def _short_timer(self, snap: Snapshot) -> Optional[tuple]:
        """The timer about to end, which keeps the mouth until it does."""
        timers = self._timers(snap)
        if not timers or timers[0].due - self._local().timestamp() > float(self.cfg.mouth.timer_focus_minutes) * 60.0:
            return None
        return self._timer_plan(timers[0], len(timers) - 1)

    def _alarm_plan(self, snap: Snapshot, item: Item) -> tuple:
        due = datetime.fromtimestamp(item.due)
        return ("alarm", due.hour, due.minute, self._twelve_hour(snap), item.state == "snoozed")

    def _confirm_pages(self, snap: Snapshot, news: News) -> List[Tuple[float, tuple]]:
        item = news.item
        if news.what == "cancelled":
            return [(3.0, ("cancelled", item.kind))]
        if item.kind == "timer":
            return [(4.0, self._timer_plan(item))]
        pages = [(4.0, self._alarm_plan(snap, item))]
        if item.due - self._local().timestamp() > 24 * 3600:
            pages.insert(0, (1.5, ("date", date_text(datetime.fromtimestamp(item.due)))))    # not today's, nor tomorrow's
        return pages

    def _confirm_plan(self, snap: Snapshot, now: float) -> Optional[tuple]:
        """What was just set, snoozed or cancelled, shown once the conversation about it is over."""
        if self._confirm is None:
            return None
        news, heard = self._confirm
        if self._confirm_since is None:
            if now - heard > CONFIRM_WAIT:
                self._confirm = None
                return None
            self._confirm_since = self._confirmed_at = now
            if self._text is not None and self._text.source == "reply":
                self._text = None
            self._queue = deque(item for item in self._queue if item.source != "reply")
        at = now - self._confirm_since
        for seconds, plan in self._confirm_pages(snap, news):
            if at < seconds:
                return plan
            at -= seconds
        self._confirm = None
        return None

    def _ring_plan(self, snap: Snapshot, now: float) -> tuple:
        """Something rings: its name, if it has one, then bells and the time (a timer: bells and `0:00`)."""
        item = self._alarm_item
        if item is not None and self._ring_kind == "reminder":
            return ("text", item.serial)
        words = sum(protocol.scroll_seconds(chunk, self._scroll_step()) for chunk in item.chunks) if item else 0.0
        at = (now - self._ring_since) % (words + RING_SECONDS)
        if item is not None:
            if at < words:
                return ("text", item.serial)
            item.index, item.started = 0, False             # read from the start next time
        at -= words
        if self._ring_kind == "timer":
            frame = int(at / ZERO_FRAME_SECONDS)
            return ("timer", 0, None, 0) if frame % 2 == 0 else ("ring", frame // 2 % 2)
        if at < RING_BELLS_SECONDS:
            return ("ring", int(at / RING_FRAME_SECONDS) % 2)
        local = self._local()
        return ("clock", local.hour, local.minute, self._twelve_hour(snap))

    def _clock_key(self, snap: Snapshot) -> tuple:
        local = self._local()
        key = (local.hour, local.minute, self._twelve_hour(snap))
        return key + (True,) if self._next_alarm(snap) is not None else key        # a dot: an alarm is set

    # ------------------------------------------------------------------------------------------
    # applying a plan: only what changed
    # ------------------------------------------------------------------------------------------

    def _apply_eyes(self, plan: EyesPlan, now: float) -> None:
        prev = self._eyes
        if prev == plan:
            return
        if prev is not None and plan.mode == "pulse" and prev.mode == "pulse" and prev.color == plan.color:
            if not self._effects or prev.level == plan.level:
                return                              # the pulse animator owns the level while it pulses
        send = self.link.send
        if self._glow_level is not None:
            # As bright as planned before anything new is drawn: setting it afterwards would redraw over it on a 1.5.
            self._send_level(plan.level, now)
            self._glow_level = None
        if self._effects and plan.mode in ("notify", "pulse") and plan.gap is None:
            # Our firmware runs the movement itself: one line starts it, and the colour that follows ends it.
            if prev is None or (prev.mode in ("spin", "volume") and plan.mode != prev.mode):
                send("eyes.reset")
            if prev is None or prev.level != plan.level:
                self._send_level(plan.level, now)
            self._unlook = None                  # ending a glance now would end the movement with it
            if (prev is None or prev.mode != plan.mode or prev.color != plan.color or prev.gap != plan.gap
                    or prev.half != plan.half):
                send(protocol.eyes_flash(plan.color, int((plan.half or NOTIFY_HALF_PERIOD) * 1000))
                     if plan.mode == "notify"
                     else protocol.eyes_pulse(plan.color, int(PULSE_PERIOD * 1000)))
            self._eyes = plan
            return
        if prev is None:
            if plan.mode != "spin":
                send("eyes.reset")            # a faceplate that has just started is spinning its boot animation
        elif prev.mode in ("spin", "volume") and plan.mode != prev.mode:
            send("eyes.reset")
        # Blinking leaves the colour alternating with dark, so going into it and out of it always says the colour.
        blinking = plan.mode == "notify", prev is not None and prev.mode == "notify"
        ending = self._effects and prev is not None and prev.mode in ("notify", "pulse") and prev.gap is None
        if prev is None or prev.color != plan.color or blinking[0] != blinking[1] or ending:
            # The wake word is answered at once, not faded to.
            sudden = self._expressive and plan.color == CYAN and prev is not None and prev.color != CYAN and self.cfg.eyes.fade_ms
            if sudden:
                send(protocol.eyes_fade(0))
            send(protocol.eyes_color(plan.color))
            if sudden:
                send(protocol.eyes_fade(self.cfg.eyes.fade_ms))
        if blinking[0] and not blinking[1]:
            self._notify_since, self._notify_lit = now, True
        if prev is None or prev.level != plan.level:
            self._send_level(plan.level, now)
        before = prev.mode if prev else None
        # A new colour lights every LED, bar or not: the bar is then said again even when its height has not moved
        # (the knob crossing zero changes the colour a moment after the bar is up).
        if plan.mode != before or (plan.mode == "volume" and prev is not None
                                   and (prev.volume != plan.volume or prev.color != plan.color)):
            if plan.mode == "spin":
                send(protocol.eyes_spin())
            elif plan.mode == "narrow":
                send(protocol.eyes_anim("narrow", "b"))
            elif plan.mode == "volume":
                send(protocol.eyes_volume(plan.volume), key="eyes.volume")
            elif plan.mode == "open" and before == "narrow":
                send(protocol.eyes_anim("widen", "b"))
        self._eyes = plan

    def _apply_mouth_level(self, now: float) -> None:
        if not self._effects:
            return
        asked = self.asked.opened or self.asked.finding or self.asked.testing
        wanted = (int(self.cfg.night.mouth_level) if self._night() and not (self._ringing or asked)
                  else MOUTH_DAY_LEVEL)
        if wanted != self._mouth_level or now - self._mouth_level_at >= MOUTH_LEVEL_EVERY:
            self._mouth_level, self._mouth_level_at = wanted, now
            self.link.send(protocol.mouth_level(wanted), key="mouth.level")
            if self._expressive and self._settings_sent:           # lost, too, if it was said while the menu was open
                self.link.send(protocol.mouth_speed(self.cfg.mouth.scroll_ms), key="mouth.speed")

    def _apply_settings(self) -> None:
        """What the faceplate is told once after it is drawn: it forgets all of it when it restarts."""
        if not self._expressive or self._settings_sent:
            return
        self._settings_sent = True
        self.link.send(protocol.eyes_fade(self.cfg.eyes.fade_ms))
        self.link.send(protocol.mouth_speed(self.cfg.mouth.scroll_ms))
        sleep = int(self.cfg.sleep_after)
        self.link.send(protocol.system_watch(max(SLEEP_LEAST, sleep) if sleep else 0))

    def _scroll_step(self) -> float:
        return self.cfg.mouth.scroll_ms / 1000.0 if self._expressive else protocol.SCROLL_STEP_SECONDS

    def _drawn_lips(self) -> bool:
        return self._expressive and bool(self.cfg.mouth.lips)

    def farewell(self, *, going_down: bool = False) -> None:
        """Leave a face that nobody will be driving: a dark mouth, still eyes, their usual brightness. When the whole
        computer is going down, a 1.6 faceplate is asked to fall asleep at once, so that it does not look awake."""
        self._send_level(self._base_level(), self._now())
        self._glow_level = None
        if self._expressive:
            self.link.send(protocol.system_watch(1 if going_down else 0))
            self.link.send(protocol.eyes_fade(0))
            self.link.send(protocol.mouth_speed(int(protocol.SCROLL_STEP_SECONDS * 1000)))
        self.link.send("mouth.reset")
        self.link.send("eyes.reset")
        if self._effects:
            # Left by day's standard, except when the computer goes down at night: the sleeping mouth stays dim.
            dim = going_down and self._night()
            self.link.send(protocol.mouth_level(int(self.cfg.night.mouth_level) if dim else MOUTH_DAY_LEVEL))

    def _send_level(self, level: int, now: float) -> None:
        level = max(1, min(30, int(level)))
        self._level_sent.append((now, level))
        self.link.send(protocol.eyes_level(level), key="eyes.level")

    def _apply_mouth(self, plan: tuple, now: float) -> None:
        if plan == self._mouth:
            return
        send = self.link.send
        self.link.drop_pending("mouth.")
        self.link.drop_pending("weather.")
        kind = plan[0]
        if kind == "blank":
            send("mouth.reset")
        elif kind == "listen":
            send("mouth.listen")
        elif kind == "think":
            send("mouth.think")
        elif kind in ("date", "word"):
            send("mouth.reset")
            send("mouth.text=" + plan[1])
        elif kind in ("timer", "alarm", "ring", "cancelled", "alarmdot"):
            if kind == "timer":
                face = glyphs.countdown_face(plan[1], bar=plan[2], more=plan[3])
            elif kind == "alarm":
                face = glyphs.alarm_face(plan[1], plan[2], twelve=plan[3], snoozed=plan[4])
            elif kind == "ring":
                face = glyphs.ringing_face(plan[1])
            elif kind == "cancelled":
                face = glyphs.cancelled_face(plan[1])
            else:
                face = blank()
                face.set(WIDTH - 1, HEIGHT - 1)
            for line in protocol.icon_lines(face):
                send(line)
        elif kind == "smile":
            for line in protocol.icon_lines(glyphs.centered(glyphs.ICONS["smile"])):
                send(line)
        elif kind == "speak":
            self._speak_since, self._heard_sync = now, False
            if self._following_sync():
                # Closed until the sound starts. `mouth.talk` would move the mouth at once.
                send("mouth.reset")
                if self._drawn_lips():
                    self._lips, self._lips_sent = [float(LIPS[CLOSED_LIPS][0]), 0.0], LIPS[CLOSED_LIPS]
                    send(protocol.mouth_lips(*self._lips_sent))
                else:
                    send(protocol.viseme(CLOSED_LIPS))
                self._shape_sent, self._shape_at = CLOSED_LIPS, 0.0
            else:
                send("mouth.talk")
                self._shape_sent, self._shape_at = None, 0.0
        elif kind == "clock":
            face = glyphs.time_face(plan[1], plan[2], twelve=plan[3])
            if len(plan) > 4:
                face.set(WIDTH - 1, 0)                          # an alarm is set
            for line in protocol.icon_lines(face):
                send(line)
        elif kind == "icon":
            face = glyphs.centered(glyphs.ICONS[plan[1]])
            if len(plan) > 2:
                face.set(WIDTH - 1, HEIGHT - 1)                 # an alarm is set
            for line in protocol.icon_lines(face):
                send(line)
        elif kind == "weather":
            send(protocol.weather_line(plan[1], glyphs.weather_icon(plan[2])))
        elif kind == "text":
            item = self._alarm_item if (self._alarm_item and self._alarm_item.serial == plan[1]) else self._text
            if item is not None:
                self._start_chunk(item, now)
        self._mouth = plan
        self._mouth_drawn_at = now

    # ------------------------------------------------------------------------------------------
    # animators
    # ------------------------------------------------------------------------------------------

    def _start_chunk(self, item: TextItem, now: float) -> None:
        chunk = item.chunks[item.index] if item.chunks else ""
        if not chunk:
            item.until = now
            return
        self.link.send("mouth.text=" + chunk)
        item.started = True
        item.until = now + protocol.scroll_seconds(chunk, self._scroll_step())

    def _animate(self, snap: Snapshot, now: float) -> None:
        self.weather.maybe_ask(now, quiet=(self.cfg.mouth.idle == "info" and not self._night()
                                           and snap.alive and snap.state == "listening" and not snap.busy
                                           and snap.hub_connected is not False
                                           and not (self.mic_muted or self.mic_open)
                                           and snap.find is None and snap.wake_try is None
                                           and snap.mic_opened is None))
        if self._mouth and self._mouth[0] in STILL_FACES and now - self._mouth_drawn_at >= REASSERT_SECONDS:
            self._mouth = None                 # the faceplate's menu may have blanked it; draw it again (no flash)
        self._animate_text(now)
        self._animate_speech(snap, now)
        self._animate_glow(now)
        self._animate_pulse(snap, now)
        self._animate_notify(now)
        self._animate_eyes_idle(snap, now)

    def _animate_text(self, now: float) -> None:
        mouth = self._mouth
        if not mouth or mouth[0] != "text":
            return
        item = self._alarm_item if (self._alarm_item and self._alarm_item.serial == mouth[1]) else self._text
        if item is None or not item.started or now < item.until:
            return
        item.index += 1
        if item.index < len(item.chunks):
            self._start_chunk(item, now)
            return
        item.index = 0
        if item.loop:
            self._start_chunk(item, now)
            return
        item.repeat_left -= 1
        if item.repeat_left > 0:
            self._start_chunk(item, now)
            return
        if self._text is item:
            self._text = None             # the plan falls back to the idle mouth on the next tick

    @property
    def speaking(self) -> bool:
        """Is the mouth following speech right now? (The loop then looks more often.)"""
        return bool(self._mouth) and self._mouth[0] == "speak"

    def _following_sync(self) -> bool:
        """Is the mouth to follow the satellite's own timing?"""
        return (self.cfg.speech.mouth in ("auto", "sync") and self.sync is not None
                and bool(getattr(self.sync, "present", lambda: False)()))

    def _voice_level(self) -> Optional[float]:
        level = getattr(self.sync, "level", None)
        return level(getattr(self.sync, "lead", 0.0)) if callable(level) else None

    def _animate_glow(self, now: float) -> None:
        """Eyes that brighten with the voice while it speaks, and go back after."""
        speaking = bool(self._mouth) and self._mouth[0] == "speak"
        eyes = self._eyes
        energy = None
        if (speaking and eyes is not None and eyes.mode == "open" and self._effects and self.cfg.eyes.speech_glow
                and getattr(self.link, "fast", False) and eyes.level >= GLOW_MIN_BASE and self.sync is not None):
            energy = self._voice_level()
        if energy is None:
            if self._glow_level is not None and eyes is not None:
                self._send_level(eyes.level, now)          # as bright as the plan has them
            self._glow_level, self._glow = None, 0.0
            return
        fall = (now - self._glow_tick) / GLOW_FALL_SECONDS
        self._glow_tick = now
        self._glow = max(energy, self._glow - max(0.0, min(1.0, fall)))
        if now < self._glow_pause_until:
            return
        level = int(round(eyes.level * (GLOW_FLOOR + (1.0 - GLOW_FLOOR) * self._glow)))
        shown = eyes.level if self._glow_level is None else self._glow_level
        if abs(level - shown) >= 2 and now - self._glow_at >= GLOW_MIN_GAP:
            self._glow_level, self._glow_at = level, now
            self._send_level(level, now)

    def _animate_lips(self, shape: int, now: float) -> None:
        """Lips that glide to each shape and open as far as the voice is loud."""
        if now - self._shape_at < LIPS_MIN_GAP:
            return
        width, height = LIPS.get(shape, LIPS[CLOSED_LIPS])
        energy = self._voice_level() if self.sync is not None else None
        if height and energy is not None:
            height = max(1.0, height * (0.45 + 0.55 * min(1.0, energy)))
        ease = LIPS_CLOSE_EASE if not height else LIPS_EASE
        self._lips[0] += (width - self._lips[0]) * ease
        self._lips[1] += (height - self._lips[1]) * ease
        said = (int(round(self._lips[0] / 2.0)) * 2, int(round(self._lips[1])))
        self._shape_at = now
        if said != self._lips_sent:
            self._lips_sent = said
            self.link.send(protocol.mouth_lips(*said), key="viseme")

    def _animate_speech(self, snap: Snapshot, now: float) -> None:
        if not self._mouth or self._mouth[0] != "speak":
            if self._spoken and self.sync is not None:
                self.sync.finish(self._spoken)             # the reply is over: learn the voice's speed from it
                self._spoken = ""
            return
        mode = self.cfg.speech.mouth
        if mode == "static":
            return
        shape: Optional[int] = None
        if mode in ("auto", "sync") and self.sync is not None:
            # The words of this reply, which the satellite writes before it says it is speaking.
            if snap.reply and snap.reply_at != self._reply_before_turn:
                self._spoken = snap.reply
            shape = self.sync.shape(self._spoken)
            if shape is not None:
                self._heard_sync = True
            elif self._following_sync() and (self._heard_sync or now - self._speak_since < SILENT_WAIT):
                shape = CLOSED_LIPS                        # not started yet, or already over
        if shape is None and mode in ("auto", "flap"):
            shape = FLAP[int(now * FLAP_HZ) % len(FLAP)]
        if shape is None:
            return
        if self._drawn_lips():
            self._animate_lips(shape, now)
            return
        if shape == self._shape_sent or now - self._shape_at < VISEME_MIN_GAP:
            return
        self._shape_sent, self._shape_at = shape, now
        self.link.send(protocol.viseme(shape), key="viseme")

    def _animate_pulse(self, snap: Snapshot, now: float) -> None:
        if self._effects or not self._eyes or self._eyes.mode != "pulse" or now - self._pulse_at < PULSE_EVERY:
            return
        self._pulse_at = now
        phase = (now % PULSE_PERIOD) / PULSE_PERIOD
        wave = 1.0 - abs(2.0 * phase - 1.0)             # 0 up to 1 and down again
        low = 2
        high = self.user_level if self._ringing else self._base_level()
        level = int(round(low + (high - low) * wave))
        self._send_level(level, now)
        self._eyes = self._eyes._replace(level=max(1, min(30, level)))

    def _animate_notify(self, now: float) -> None:
        """Eyes that blink their colour: while a notification waits (the stock faceplate cannot do it alone), and any
        blink that shows a colour between two flashes (no faceplate can)."""
        if not self._eyes or self._eyes.mode != "notify" or (self._effects and self._eyes.gap is None):
            return
        lit = int((now - self._notify_since) / (self._eyes.half or NOTIFY_HALF_PERIOD) + 1e-6) % 2 == 0
        if lit == self._notify_lit:
            return
        self._notify_lit = lit
        between = DARK if self._eyes.gap is None else self._eyes.gap
        self.link.send(protocol.eyes_color(self._eyes.color if lit else between), key="eyes.color")

    def _blink_delay(self) -> float:
        low, high = BLINK_LIMITS
        return max(low, min(high, self._rng.lognormvariate(math.log(BLINK_MEDIAN), BLINK_SPREAD)))

    def _animate_eyes_idle(self, snap: Snapshot, now: float) -> None:
        """Blinks while the eyes are open (waiting, hearing, speaking), and a glance now and then while waiting."""
        if self._unlook is not None and now >= self._unlook[0]:
            self.link.send(protocol.eyes_anim("unlook", self._unlook[1]))
            self._unlook = None
        if not self.cfg.eyes.idle_blink:
            return
        eyes, mouth = self._eyes, self._mouth
        state = self._conv_state(snap, now)
        # Not while the eyes show something else (spinning, thinking narrowed, the volume, an alarm).
        awake = (eyes is not None and eyes.mode == "open" and state in ("listening", "hearing", "speaking")
                 and not self._alarm_active(snap) and not self.asked.testing)
        if not awake:
            self._next_blink = max(self._next_blink, now + 0.8)        # and soon after, as people do
            self._double_blink = False
            return
        resting = state == "listening" and mouth is not None and mouth[0] in STILL_FACES
        if not resting:
            self._next_glance = max(self._next_glance, now + 5.0)
        elif now >= self._next_glance and self._unlook is None:
            side = self._rng.choice("lr")
            self.link.send(protocol.eyes_anim("look", side))
            self._unlook = (now + GLANCE_SECONDS, side)
            self._next_glance = now + self._rng.uniform(*GLANCE_RANGE)
            self._next_blink = max(self._next_blink, now + GLANCE_SECONDS + 0.5)    # a blink would end the glance
            return
        if now < self._next_blink or self._unlook is not None:
            return
        self.link.send(protocol.eyes_anim("blink", "b"))
        if not self._expressive:
            self._glow_pause_until = now + GLOW_BLINK_PAUSE
        if not self._double_blink and self._rng.random() < DOUBLE_BLINK_SHARE:
            self._double_blink = True
            self._next_blink = now + DOUBLE_BLINK_GAP
        else:
            self._double_blink = False
            self._next_blink = now + self._blink_delay()

    # ------------------------------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return {
            "connected": bool(self.link.connected),
            "firmware": self.firmware,
            "fast_link": bool(getattr(self.link, "fast", False)),
            "eyes": None if self._eyes is None else dict(self._eyes._asdict()),
            "mouth": None if self._mouth is None else [str(x) for x in self._mouth],
            "level": self.user_level,
            "queued_text": len(self._queue),
        }


def _ident(value: Any) -> str:
    """Identifiers come from the satellite's document; whatever shape one has, it can be kept in a set."""
    return value if isinstance(value, str) else repr(value)


def card_text(card: Dict[str, Any]) -> str:
    """One line for a card that has no picture to draw: its title, then what it says."""
    title = card.get("title") if isinstance(card.get("title"), str) else ""
    said = ""
    for key in ("body", "subtitle"):
        value = card.get(key)
        if isinstance(value, str) and value.strip():
            said = value.strip()
            break
    if not said:
        items = card.get("items")
        if isinstance(items, list):
            names = []
            for item in items[:3]:
                if isinstance(item, dict):
                    for key in ("title", "label", "text"):
                        value = item.get(key)
                        if isinstance(value, str) and value.strip():
                            names.append(value.strip())
                            break
            said = ", ".join(names)
    title = title.strip()
    if title and said and title != said:
        return "%s: %s" % (title, said)
    return title or said
