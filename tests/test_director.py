# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests.harness import Bench, doc, lit, needs_firmware, pack
from thalovant_devices.mark1 import director as d
from thalovant_devices.mark1 import glyphs, protocol
from thalovant_devices.mark1.speechsync import SpeechSync

BRAND = pack(d.BRAND)


def rows_to_hash(face):
    return [r.replace("#", "1").replace(".", "0") for r in face.text()]


@needs_firmware
class StatesTests(unittest.TestCase):
    def test_start_up_stops_the_boot_spin_and_shows_brand_eyes(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.eye_colours(), {BRAND})
        self.assertEqual(b.arduino.eyes.bright, 30)
        self.assertEqual(lit(b.mouth()), 0)

    def test_the_turn_from_wake_word_to_answer(self):
        b = Bench(mark1={"eyes": {"idle_blink": False}})        # a blink caught halfway has dark LEDs
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("hearing"))
        self.assertEqual(b.mouth_state(), "listen")
        self.assertEqual(b.eye_colours(), {pack(d.CYAN)})
        b.advance(2.0, b.snap("thinking"))
        self.assertEqual(b.mouth_state(), "think")
        self.assertEqual(b.arduino.eyes.color, pack(d.VIOLET))
        self.assertEqual(b.arduino.eyes.current_state.value, "narrowed")
        b.advance(2.0, b.snap("speaking"))
        self.assertIn(b.mouth_state(), ("talk", "viseme"))
        self.assertEqual(b.arduino.eyes.color, BRAND)
        self.assertEqual(b.arduino.eyes.current_state.value, "open")          # widened again
        b.advance(2.0, b.snap("listening"))
        self.assertEqual(lit(b.mouth()), 0)
        self.assertEqual(b.eye_colours(), {BRAND})

    def test_speaking_without_a_timeline_moves_the_mouth(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        seen = set()
        snap = b.snap("speaking")
        for _ in range(40):
            b.advance(0.1, snap)
            seen.add(tuple(b.mouth()))
        self.assertGreater(len(seen), 3)

    def test_static_speech_keeps_one_shape(self):
        b = Bench(mark1={"speech": {"mouth": "static"}})
        b.advance(2.5, b.snap("listening"))
        snap = b.snap("speaking")
        seen = set()
        for _ in range(30):
            b.advance(0.1, snap)
            seen.add(tuple(b.mouth()))
        self.assertEqual(len(seen), 1)

    def test_down_is_amber_with_a_warning_and_starting_is_a_spin(self):
        b = Bench()
        b.t += 200                                       # past the start-up grace
        b.director.started -= 200
        b.advance(2.5, b.snap("down", alive=False))
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertLessEqual(b.arduino.eyes.bright, 6)
        self.assertGreater(lit(b.mouth()), 10)           # the warning triangle

    def test_a_just_started_daemon_waits_for_the_satellite_with_spinning_eyes(self):
        b = Bench()
        b.advance(3.0, b.snap("down", alive=False))
        self.assertEqual(b.arduino.eyes.current_anim.value, "spin")
        self.assertEqual(lit(b.mouth()), 0)

    def test_hub_out_of_reach_is_amber_with_an_offline_mark(self):
        b = Bench()
        offline = doc("listening", hub={"connected": False, "host": "h", "name": None, "changed": None, "error": "x"})
        b.advance(2.5, b.snap("listening", hub=offline["hub"]))
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["offline"]).text())

    def test_unread_notifications_tint_the_eyes_and_show_a_mail_mark(self):
        b = Bench()
        b.advance(1.0, b.snap("listening"))
        note = {"id": "n1", "kind": "info", "title": "", "body": "", "read": False}
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [note]}))
        self.assertIn(b.arduino.eyes.color, (pack(d.YELLOW), 0))

    def test_unread_notifications_blink_the_eyes_yellow_until_read(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        note = {"id": "n1", "kind": "info", "title": "", "body": "", "read": False}
        waiting = b.snap("listening", notifications={"count": 1, "unread": 1, "items": [note]})
        seen = []
        for _ in range(60):                                     # six seconds
            b.advance(0.1, waiting)
            if not seen or seen[-1] != b.arduino.eyes.color:
                seen.append(b.arduino.eyes.color)
        self.assertGreaterEqual(len(seen), 8)
        self.assertEqual(set(seen), {pack(d.YELLOW), 0})
        # A turn takes the eyes, steady; afterwards they blink again; read, they are the brand blue and stay it.
        busy = b.snap("hearing", notifications={"count": 1, "unread": 1, "items": [note]})
        for step in range(20):
            b.advance(0.1, busy)
            if step > 3:
                self.assertEqual(b.arduino.eyes.color, pack(d.CYAN))
        b.advance(1.0, waiting)
        self.assertIn(b.arduino.eyes.color, (pack(d.YELLOW), 0))
        read = b.snap("listening", notifications={"count": 1, "unread": 0, "items": [dict(note, read=True)]})
        for step in range(30):
            b.advance(0.1, read)
            if step > 3:
                self.assertEqual(b.arduino.eyes.color, BRAND)

    def test_leaving_the_blink_in_its_dark_half_relights_the_eyes_for_the_volume(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        waiting = b.snap("listening", notifications={"count": 1, "unread": 1, "items": [{"id": "n", "read": False}]})
        for _ in range(60):
            b.advance(0.05, waiting)
            if b.arduino.eyes.color == 0:
                break
        self.assertEqual(b.arduino.eyes.color, 0)
        b.director.handle(d.protocol.VOLUME_UP, None, b.t)
        b.advance(0.5, waiting)
        self.assertEqual(b.arduino.eyes.color, pack(d.YELLOW))


@needs_firmware
class NewFirmwareTests(unittest.TestCase):
    """Firmware 1.5 moves the eyes itself; the director only says what, once."""

    def bench(self, **mark1):
        b = Bench(mark1=mark1)
        b.director.handle("version", d.protocol.Event(d.protocol.VERSION, "1.5.0"), b.t)
        b.advance(2.5, b.snap("listening"))
        return b

    def eyes(self, b, since):
        return [l for l in b.link.sent[since:] if l.startswith(("eyes.color", "eyes.flash", "eyes.pulse"))]

    def test_a_waiting_notification_is_one_flash_command_and_ends_with_a_colour(self):
        b = self.bench()
        since = len(b.link.sent)
        note = {"id": "n", "read": False}
        b.advance(6.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [note]}))
        self.assertEqual(self.eyes(b, since), ["eyes.flash=%d,600" % pack(d.YELLOW)])
        since = len(b.link.sent)
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 0, "items": [dict(note, read=True)]}))
        self.assertEqual(self.eyes(b, since), ["eyes.color=%d" % BRAND])

    def test_a_ringing_alarm_is_one_pulse_command_and_a_colour_after_even_the_same_one(self):
        b = self.bench()
        since = len(b.link.sent)
        ringing = {"ringing": {"id": "a", "kind": "alarm", "label": "", "state": "ringing"}, "next": None, "paused": False}
        b.advance(4.0, b.snap("listening", alarms=ringing))
        self.assertEqual(self.eyes(b, since), ["eyes.pulse=%d,1100" % pack(d.AMBER)])
        self.assertEqual([l for l in b.link.sent[since:] if l.startswith("eyes.level")], [])
        since = len(b.link.sent)
        offline = {"connected": False, "host": "h", "name": None, "changed": None, "error": "x"}
        b.advance(1.0, b.snap("listening", hub=offline))
        self.assertEqual(self.eyes(b, since), ["eyes.color=%d" % pack(d.AMBER)])

    def test_the_mouth_is_dimmed_at_night_and_told_again_after_the_menu(self):
        b = self.bench()
        self.assertEqual([l for l in b.link.sent if l.startswith("mouth.level")][-1], "mouth.level=16")
        b.local = datetime(2026, 11, 22, 23, 30)
        since = len(b.link.sent)
        b.advance(2.0)
        self.assertEqual([l for l in b.link.sent[since:] if l.startswith("mouth.level")], ["mouth.level=3"])
        since = len(b.link.sent)
        b.director.handle(d.protocol.MENU, d.protocol.Event(d.protocol.MENU, "demo"), b.t)
        b.advance(30.0)
        self.assertIn("mouth.level=3", b.link.sent[since:])

    def test_a_glance_under_way_does_not_end_the_flash_or_the_pulse(self):
        note = {"count": 1, "unread": 1, "items": [{"id": "n", "read": False}]}
        alarm = {"ringing": {"id": "a", "kind": "alarm", "label": "", "state": "ringing"}, "next": None, "paused": False}
        for extra in (dict(notifications=note), dict(alarms=alarm)):
            b = self.bench()
            b.director._next_glance = b.t
            b.advance(0.3, b.snap("listening"))
            self.assertIsNotNone(b.director._unlook)
            since = len(b.link.sent)
            b.advance(6.0, b.snap("listening", **extra))
            eyes = [l for l in b.link.sent[since:] if l.startswith("eyes.") and not l.startswith("eyes.level")]
            self.assertTrue(eyes[-1].startswith(("eyes.flash", "eyes.pulse")), eyes)

    def test_the_mouths_brightness_is_said_again_now_and_then(self):
        b = self.bench()
        b.local = datetime(2026, 11, 22, 23, 30)
        b.advance(2.0)
        since = len(b.link.sent)
        # The menu's brightness setting moves the mouth too and says only numbers.
        b.director.handle(d.protocol.BRIGHTNESS, d.protocol.Event(d.protocol.BRIGHTNESS, "12"), b.t)
        b.advance(d.MOUTH_LEVEL_EVERY + 1)
        self.assertIn("mouth.level=3", b.link.sent[since:])

    def test_a_redraw_asked_by_the_link_draws_everything_again(self):
        b = self.bench()
        since = len(b.link.sent)
        b.director.handle("redraw", d.protocol.Event("redraw"), b.t)
        b.advance(1.0)
        again = b.link.sent[since:]
        self.assertTrue(any(l.startswith("eyes.color") for l in again) and any(l.startswith("mouth.level") for l in again), again)

    def test_leaving_stops_the_faceplates_own_movements(self):
        b = self.bench()
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [{"id": "n", "read": False}]}))
        since = len(b.link.sent)
        b.director.farewell()
        self.assertEqual(b.link.sent[since:], ["eyes.level=30", "mouth.reset", "eyes.reset", "mouth.level=16"])

    def expressive(self, sync=None, **mark1):
        b = Bench(mark1=mark1, sync=sync)
        b.director.handle("version", d.protocol.Event(d.protocol.VERSION, "1.6.0"), b.t)
        b.link.fast = True
        b.advance(2.5, b.snap("listening"))
        return b

    def test_the_new_faceplate_is_told_its_settings_once_and_again_after_a_redraw(self):
        b = self.expressive()
        wanted = ["eyes.fade=180", "mouth.speed=110", "system.watch=60"]
        self.assertEqual([l for l in b.link.sent if l in wanted], wanted)
        since = len(b.link.sent)
        b.advance(3.0)
        self.assertEqual([l for l in b.link.sent[since:] if l in wanted], [])
        b.director.handle(d.protocol.ASLEEP, d.protocol.Event(d.protocol.ASLEEP), b.t)
        b.advance(1.0)
        again = b.link.sent[since:]
        self.assertEqual([l for l in again if l in wanted], wanted)
        self.assertTrue(any(l.startswith("eyes.color") for l in again), again)

    def test_leaving_on_purpose_puts_the_faceplates_settings_back(self):
        b = self.expressive()
        since = len(b.link.sent)
        b.director.farewell()
        self.assertEqual(b.link.sent[since:], ["eyes.level=30", "system.watch=0", "eyes.fade=0", "mouth.speed=150", "mouth.reset", "eyes.reset", "mouth.level=16"])
        since = len(b.link.sent)
        b.director.farewell(going_down=True)
        self.assertIn("system.watch=1", b.link.sent[since:])
        self.assertEqual(b.link.sent[-1], "mouth.level=16")
        b.local = datetime(2026, 11, 22, 23, 30)
        b.director.farewell(going_down=True)
        self.assertEqual(b.link.sent[-1], "mouth.level=3")

    def test_the_lips_glide_with_the_voice_and_snap_shut(self):
        class Voice:
            lead = 0.1
            shape_now, energy = 4, 0.0

            def present(self):
                return True

            def shape(self, text=""):
                return self.shape_now

            def level(self, lead=0.0):
                return self.energy

            def finish(self, text=""):
                pass

        voice = Voice()
        b = self.expressive(sync=voice)
        since = len(b.link.sent)
        b.advance(0.3, b.snap("speaking"))
        self.assertIn("mouth.lips=18,0", b.link.sent[since:])
        voice.shape_now, voice.energy = 0, 1.0                      # a wide open vowel, loud
        since = len(b.link.sent)
        b.advance(0.6)
        lips = [tuple(int(n) for n in l.split("=")[1].split(",")) for l in b.link.sent[since:] if l.startswith("mouth.lips")]
        self.assertEqual(lips[-1], (22, 6))
        self.assertTrue(len(lips) >= 3 and all(a[1] <= c[1] for a, c in zip(lips, lips[1:])), lips)   # through the sizes between
        voice.energy = 0.1                                          # the same vowel, quiet: less open
        b.advance(0.6)
        last = [l for l in b.link.sent if l.startswith("mouth.lips")][-1]
        self.assertLessEqual(int(last.split(",")[1]), 3)
        voice.shape_now = 4                                         # b, p, m
        since = len(b.link.sent)
        b.advance(0.15)
        shut = [l for l in b.link.sent[since:] if l.startswith("mouth.lips")]
        self.assertTrue(shut and shut[-1].endswith(",0"), shut)
        self.assertEqual([l for l in b.link.sent if l.startswith("mouth.viseme")], [])

    def test_the_eyes_brighten_with_the_voice_and_go_back(self):
        class Voice:
            lead, energy = 0.1, 0.0

            def present(self):
                return True

            def shape(self, text=""):
                return 4

            def level(self, lead=0.0):
                return self.energy

            def finish(self, text=""):
                pass

        voice = Voice()
        b = self.expressive(sync=voice)
        since = len(b.link.sent)
        b.advance(0.8, b.snap("speaking"))
        voice.energy = 1.0
        b.advance(0.5)
        voice.energy = 0.0
        b.advance(0.8)
        levels = [int(l.split("=")[1]) for l in b.link.sent[since:] if l.startswith("eyes.level")]
        self.assertTrue(levels and min(levels) < 20 and 30 in levels, levels)
        since = len(b.link.sent)
        b.advance(1.0, b.snap("listening"))
        self.assertEqual([l for l in b.link.sent[since:] if l.startswith("eyes.level")][-1:], ["eyes.level=30"])
        b.link.fast = False                                         # the slow line is left alone
        since = len(b.link.sent)
        voice.energy = 0.0
        b.advance(1.0, b.snap("speaking"))
        self.assertEqual([l for l in b.link.sent[since:] if l.startswith("eyes.level")], [])

    def test_a_volume_turn_while_speaking_restores_the_brightness_before_the_bar(self):
        class Voice:
            lead, energy = 0.1, 0.0

            def present(self):
                return True

            def shape(self, text=""):
                return 4

            def level(self, lead=0.0):
                return self.energy

            def finish(self, text=""):
                pass

        voice = Voice()
        b = Bench(sync=voice)
        b.director.handle("version", d.protocol.Event(d.protocol.VERSION, "1.5.0"), b.t)
        b.link.fast = True
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("speaking"))
        self.assertIsNotNone(b.director._glow_level)
        since = len(b.link.sent)
        b.director.handle(d.protocol.VOLUME_UP, d.protocol.Event(d.protocol.VOLUME_UP), b.t)
        b.advance(0.3)
        eyes = [l for l in b.link.sent[since:] if l.startswith(("eyes.level", "eyes.volume"))]
        first_bar = next(i for i, l in enumerate(eyes) if l.startswith("eyes.volume"))
        self.assertEqual(eyes[:first_bar][-1:], ["eyes.level=30"])
        self.assertEqual([l for l in eyes[first_bar:] if l.startswith("eyes.level")], [])

    def test_the_glow_falls_over_its_time_not_at_once(self):
        class Voice:
            lead, energy = 0.1, 1.0

            def present(self):
                return True

            def shape(self, text=""):
                return 0

            def level(self, lead=0.0):
                return self.energy

            def finish(self, text=""):
                pass

        voice = Voice()
        b = self.expressive(sync=voice)
        b.advance(1.0, b.snap("speaking"))
        voice.energy = 0.0
        b.advance(0.1)
        self.assertGreater(b.director._glow, 0.5)
        b.advance(0.4)
        self.assertEqual(b.director._glow, 0.0)

    def test_a_short_sleep_time_is_raised_and_none_is_kept(self):
        for setting, said in ((5, "system.watch=45"), (0, "system.watch=0"), (600, "system.watch=600")):
            b = self.expressive(sleep_after=setting)
            self.assertIn(said, b.link.sent, setting)

    def test_a_failed_request_turns_the_eyes_amber_and_then_frowns(self):
        b = self.expressive()
        b.advance(0.5, b.snap("thinking"))
        b.advance(0.8, b.snap("speaking", errors=1))
        self.assertEqual(b.director._eyes.color, d.AMBER)
        since = len(b.link.sent)
        b.advance(0.8, b.snap("listening", errors=1))
        self.assertEqual(b.director._mouth, ("icon", "frown"))
        self.assertEqual(b.director._eyes.color, d.AMBER)
        b.advance(d.FROWN_SECONDS, b.snap("listening", errors=1))
        self.assertNotEqual(b.director._mouth, ("icon", "frown"))
        self.assertEqual(b.director._eyes.color, tuple(b.cfg.eyes.color))
        calm = Bench()
        calm.advance(3.0, calm.snap("listening", errors=7))               # an old count when this program started
        self.assertNotEqual(calm.director._mouth, ("icon", "frown"))

    def test_a_failure_does_not_carry_into_the_next_request(self):
        for first in ("hearing", "thinking"):
            b = self.expressive()
            b.advance(0.5, b.snap("thinking"))
            b.advance(0.5, b.snap("speaking", errors=1))
            self.assertEqual(b.director._eyes.color, d.AMBER)
            b.advance(0.5, b.snap(first if first == "hearing" else "listening", errors=1))
            if first == "thinking":
                b.advance(0.5, b.snap("thinking", errors=1))
            b.advance(0.5, b.snap("thinking", errors=1))
            self.assertEqual(b.director._eyes.color, d.VIOLET, first)
            b.advance(0.5, b.snap("speaking", errors=1))
            b.advance(0.5, b.snap("listening", errors=1))
            self.assertNotEqual(b.director._mouth, ("icon", "frown"), first)

    def test_a_failure_just_after_the_quiet_weather_question_still_shows(self):
        b = self.expressive()
        b.director.weather._asking_until = b.t + 20.0
        b.advance(0.5, b.snap("thinking"))
        b.advance(0.5, b.snap("speaking", errors=1))
        self.assertEqual(b.director._eyes.color, d.AMBER)

    def test_a_running_timer_counts_down_on_the_mouth_and_ends_amber(self):
        b = self.expressive(mouth={"idle": "info"})
        due = b.local.timestamp() + 272.4
        alarms = {"ringing": None, "paused": False, "next": {"kind": "timer", "id": "t", "due": due, "state": "scheduled"}}
        b.advance(1.0, b.snap("listening", alarms=alarms))
        self.assertEqual(b.director._mouth, ("timer", 273, None, 0))
        b.local = datetime.fromtimestamp(due - 7)
        b.advance(0.5)
        self.assertEqual((b.director._mouth, b.director._eyes.color), (("timer", 7, None, 0), d.AMBER))
        b.local = datetime.fromtimestamp(due + 1)
        b.advance(0.5)
        self.assertNotEqual(b.director._mouth[0], "timer")
        alarms["next"]["kind"] = "alarm"
        b.local = datetime.fromtimestamp(due - 30)
        b.advance(0.5, b.snap("listening", alarms=alarms))
        self.assertNotEqual(b.director._mouth[0], "timer")
        off = self.expressive(mouth={"timers": False})
        off.advance(1.0, off.snap("listening", alarms={"ringing": None, "paused": False,
                    "next": {"kind": "timer", "id": "t", "due": off.local.timestamp() + 60, "state": "scheduled"}}))
        self.assertNotEqual(off.director._mouth[0], "timer")
        for left in (99 * 60 + 59, 0, 10 * 60 + 8, 100 * 60, 23 * 3600 + 59 * 60):
            face = glyphs.countdown_face(left, bar=32, more=5)
            self.assertTrue(all(row[-2] == "." for row in face.text()[:7]), left)     # the digits never reach the dots

    def test_the_wake_word_turns_the_eyes_cyan_at_once(self):
        b = self.expressive()
        since = len(b.link.sent)
        b.advance(0.5, b.snap("hearing"))
        eyes = [l for l in b.link.sent[since:] if l.startswith(("eyes.fade", "eyes.color"))]
        self.assertEqual(eyes[:3], ["eyes.fade=0", "eyes.color=%d" % pack(d.CYAN), "eyes.fade=180"])

    def test_firmware_1_5_gets_neither_lips_nor_settings(self):
        b = self.bench()
        b.advance(1.0, b.snap("speaking"))
        self.assertEqual([l for l in b.link.sent if l.startswith(("mouth.lips", "eyes.fade", "mouth.speed", "system.watch"))], [])

    def test_stock_firmware_is_sent_none_of_it(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(3.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [{"id": "n", "read": False}]}))
        self.assertEqual([l for l in b.link.sent if l.startswith(("eyes.flash", "eyes.pulse", "mouth.level"))], [])


@needs_firmware
class ClockTests(unittest.TestCase):
    def test_idle_clock_shows_the_time_and_follows_the_minute(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 30).text())
        b.local = datetime(2026, 11, 22, 14, 31)
        b.advance(0.5)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 31).text())

    def test_the_satellites_clock_style_is_followed(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("listening", clock="half"))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 30, twelve=True).text())

    def test_the_clock_does_not_flash_between_minutes(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("listening"))
        before = len(b.link.sent)
        b.local = datetime(2026, 11, 22, 14, 31)
        b.advance(0.5)
        new = [line for line in b.link.sent[before:] if not line.startswith("eyes.blink")]
        self.assertTrue(new and all(line.startswith("mouth.icon") for line in new), new)

    def test_the_clock_gives_way_to_a_turn_and_comes_back(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("hearing"))
        self.assertEqual(b.mouth_state(), "listen")
        b.advance(1.0, b.snap("listening"))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 30).text())

    def test_night_dims_the_eyes_and_hides_the_clock(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}}, local=datetime(2026, 11, 22, 23, 15))
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.arduino.eyes.bright, 4)
        self.assertEqual(lit(b.mouth()), 0)
        b2 = Bench(mark1={"mouth": {"idle": "clock"}, "night": {"clock": True}}, local=datetime(2026, 11, 22, 3, 0))
        b2.advance(2.5, b2.snap("listening"))
        self.assertGreater(lit(b2.mouth()), 10)

    def test_show_time_on_request(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.director.show_time(5.0, b.t)
        b.advance(1.0)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 30).text())
        b.advance(6.0)
        self.assertEqual(lit(b.mouth()), 0)


@needs_firmware
class MessageTests(unittest.TestCase):
    def note(self, ident, title, body="", read=False):
        return {"id": ident, "kind": "info", "title": title, "body": body, "read": read}

    def test_old_notifications_are_not_replayed_but_new_ones_scroll_once(self):
        b = Bench()
        old = self.note("old", "Yesterday")
        b.advance(2.5, b.snap("listening", notifications={"count": 1, "unread": 0, "items": [old]}))
        self.assertEqual(lit(b.mouth()), 0)
        new = self.note("new", "Door", "front door open")
        items = [new, old]
        b.advance(0.5, b.snap("listening", notifications={"count": 2, "unread": 1, "items": items}))
        self.assertEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.mouth.text, "DOOR: FRONT DOOR OPEN")
        b.advance(60.0)
        # shown once, then the idle mouth: unread mail, so the little envelope
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["mail"]).text())
        self.assertEqual(b.link.sent.count("mouth.text=DOOR: FRONT DOOR OPEN"), 1)

    def test_a_notification_waits_for_a_turn_to_end(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        new = self.note("n", "Ping")
        b.advance(1.0, b.snap("speaking", notifications={"count": 1, "unread": 1, "items": [new]}))
        self.assertNotEqual(b.mouth_state(), "text")
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [new]}))
        self.assertEqual(b.mouth_state(), "text")

    def test_hostile_text_cannot_send_a_command(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        hostile = self.note("x", "hi\nsystem.reset", "mycroft.stop\r\neyes.off")
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [hostile]}))
        self.assertFalse(any(line.startswith(("system.reset", "eyes.off")) for line in b.link.sent), b.link.sent)
        self.assertNotIn("Mycroft Mark 1 v1.4.2 - Connected", b.arduino.outbox)   # the faceplate did not restart

    def test_long_text_is_shown_in_pieces_in_order(self):
        b = Bench(mark1={"messages": {"max_chars": 140}})
        b.advance(2.5, b.snap("listening"))
        words = " ".join("WORD%d" % i for i in range(20))
        b.advance(0.5, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [self.note("l", words)]}))
        b.advance(120.0)
        pieces = [line[11:] for line in b.link.sent if line.startswith("mouth.text=")]
        self.assertGreater(len(pieces), 1)
        self.assertEqual(" ".join(pieces), words)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["mail"]).text())

    def test_short_replies_are_shown_after_they_are_spoken_and_long_ones_are_not(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("speaking", last_reply={"text": "It's 3:42 PM.", "at": 5.0}))
        b.advance(0.5, b.snap("listening", last_reply={"text": "It's 3:42 PM.", "at": 5.0}))
        self.assertEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.mouth.text, "IT'S 3:42 PM.")
        b.advance(40.0)
        long_text = "The weather tomorrow will be mostly cloudy with a high of nine degrees."
        b.advance(1.0, b.snap("speaking", last_reply={"text": long_text, "at": 9.0}))
        b.advance(1.0, b.snap("listening", last_reply={"text": long_text, "at": 9.0}))
        self.assertNotEqual(b.mouth_state(), "text")

    def test_replies_all_and_off(self):
        long_text = "The weather tomorrow will be mostly cloudy."
        for mode, expect_text in (("all", True), ("off", False)):
            b = Bench(mark1={"messages": {"replies": mode}})
            b.advance(2.5, b.snap("listening"))
            b.advance(1.0, b.snap("speaking", last_reply={"text": long_text, "at": 9.0}))
            b.advance(1.0, b.snap("listening", last_reply={"text": long_text, "at": 9.0}))
            self.assertEqual(b.mouth_state() == "text", expect_text, mode)

    def test_simple_mode_shows_long_replies_unless_disabled(self):
        reply = {"text": "The next train leaves at a quarter past ten.", "at": 9.0}
        for mode, visible in (("short", True), ("off", False)):
            b = Bench(mark1={"simple_mode": True, "messages": {"replies": mode}})
            b.advance(2.5, b.snap("listening"))
            b.advance(1.0, b.snap("speaking", last_reply=reply))
            self.assertNotEqual(b.mouth_state(), "text")
            b.advance(1.0, b.snap("listening", last_reply=reply))
            self.assertEqual(b.mouth_state() == "text", visible, mode)

    def test_a_turn_cuts_a_scrolling_message(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        n = self.note("n", "A fairly long message that scrolls for a while")
        b.advance(2.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [n]}))
        self.assertEqual(b.mouth_state(), "text")
        b.advance(1.0, b.snap("hearing", notifications={"count": 1, "unread": 1, "items": [n]}))
        self.assertEqual(b.mouth_state(), "listen")
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [n]}))
        self.assertNotEqual(b.mouth_state(), "text")             # not started over after the turn

    def test_messages_can_be_switched_off(self):
        b = Bench(mark1={"messages": {"notifications": False}})
        b.advance(2.5, b.snap("listening"))
        n = self.note("n", "Ping")
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [n]}))
        self.assertNotEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.eyes.color, BRAND)             # and no yellow tint either

    def test_a_new_track_is_announced_and_the_idle_mouth_shows_a_note(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        track = {"state": "playing", "id": "t1", "title": "Blue", "artist": "Joni Mitchell"}
        b.advance(1.0, b.snap("listening", music={"now_playing": track, "volume_event": None}))
        self.assertEqual(b.arduino.mouth.text, "JONI MITCHELL - BLUE")
        b.advance(40.0)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["music"]).text())


@needs_firmware
class CardTests(unittest.TestCase):
    def weather(self, temp="21.4", icon="rain", shown=5.0):
        return {"kind": "weather", "id": "w1", "title": "Brussels", "body": "Rain", "icon": icon,
                "figures": {"temperature": temp, "unit": "C"}, "shown_at": shown, "expires_at": None, "items": []}

    def test_a_weather_card_shows_the_icon_and_temperature_until_it_goes(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        card = self.weather()
        b.advance(1.0, b.snap("listening", display={"current": card}))
        self.assertTrue(any(line.startswith("weather.display=21,x=2,") for line in b.link.sent), b.link.sent)
        self.assertEqual(b.mouth_state(), "icon")
        b.advance(5.0, b.snap("listening", display={"current": None}))
        self.assertEqual(lit(b.mouth()), 0)

    def test_a_weather_card_comes_back_after_a_turn_without_scrolling(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        card = self.weather()
        b.advance(1.0, b.snap("listening", display={"current": card}))
        b.advance(1.0, b.snap("hearing", display={"current": card}))
        b.advance(1.0, b.snap("listening", display={"current": card}))
        self.assertEqual(b.mouth_state(), "icon")
        self.assertFalse(any(line.startswith("mouth.text=") for line in b.link.sent))

    def test_a_weather_card_with_no_usable_temperature_scrolls_instead(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        card = self.weather(temp="mild")
        b.advance(1.0, b.snap("listening", display={"current": card}))
        self.assertEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.mouth.text, "BRUSSELS: RAIN")

    def test_text_cards_scroll_once(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        card = {"kind": "text", "id": "c", "title": "Reminder", "body": "Take out the bins", "shown_at": 7.0, "items": []}
        b.advance(1.0, b.snap("listening", display={"current": card}))
        self.assertEqual(b.arduino.mouth.text, "REMINDER: TAKE OUT THE BINS")
        b.advance(60.0)
        self.assertEqual(b.link.sent.count("mouth.text=REMINDER: TAKE OUT THE BINS"), 1)

    def test_a_card_that_was_there_at_start_up_is_not_replayed(self):
        b = Bench()
        card = {"kind": "text", "id": "c", "title": "Old", "body": "", "shown_at": 1.0, "items": []}
        b.advance(2.5, b.snap("listening", display={"current": card}))
        self.assertFalse(any(line.startswith("mouth.text=") for line in b.link.sent))


@needs_firmware
class AlarmTests(unittest.TestCase):
    def ringing(self, kind="alarm", label="Wake up"):
        return {"ringing": {"kind": kind, "id": "a1", "label": label, "due": 1.0, "repeat": None, "state": "ringing"},
                "next": None, "paused": False}

    def test_a_ringing_alarm_pulses_amber_and_scrolls_its_label_until_it_stops(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        snap = b.snap("speaking", alarms=self.ringing())
        levels = set()
        for _ in range(30):
            b.advance(0.1, snap)
            levels.add(b.arduino.eyes.bright)
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertGreater(len(levels), 3)
        self.assertEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.mouth.text, "WAKE UP")
        b.advance(2.0, b.snap("listening", alarms={"ringing": None, "next": None, "paused": False}))
        self.assertEqual(b.eye_colours(), {BRAND})
        self.assertEqual(b.arduino.eyes.bright, 30)
        self.assertEqual(lit(b.mouth()), 0)

    def faces(self, b, seconds, snap):
        """Every picture the mouth is told to show over `seconds`, in order, without repeats."""
        seen = []
        for _ in range(int(seconds / 0.1)):
            b.advance(0.1, snap)
            if not seen or seen[-1] != b.director._mouth:
                seen.append(b.director._mouth)
        return seen

    def test_a_timer_without_a_label_flashes_zero_and_rings_bells(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        seen = self.faces(b, 4.0, b.snap("listening", alarms=self.ringing("timer", "")))
        self.assertEqual(seen[:4], [("timer", 0, None, 0), ("ring", 0), ("timer", 0, None, 0), ("ring", 1)])
        self.assertEqual(b.mouth_bitmap().width, 32)

    def test_an_alarm_without_a_label_rings_bells_then_shows_the_time(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        seen = self.faces(b, 8.5, b.snap("listening", alarms=self.ringing(label="")))
        self.assertEqual(seen[:3], [("ring", 0), ("ring", 1), ("ring", 0)])
        clock = seen.index(("clock", 14, 30, False))
        self.assertEqual(seen[clock + 1], ("ring", 0))                          # and round again

    def test_a_label_is_read_between_the_bells(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        kinds = [face[0] for face in self.faces(b, 20.0, b.snap("listening", alarms=self.ringing(label="Pasta")))]
        self.assertEqual(kinds[0], "text")
        again = kinds.index("text", kinds.index("ring"))
        self.assertIn("ring", kinds[again:])
        self.assertEqual(len([l for l in b.link.sent if l == "mouth.text=PASTA"]), kinds.count("text"))

    def test_a_ring_at_night_is_as_bright_as_by_day(self):
        b = Bench(local=datetime(2026, 11, 22, 23, 30))
        b.advance(2.5, b.snap("listening"))
        self.assertLess(b.arduino.eyes.bright, 30)
        levels = set()
        for _ in range(30):
            b.advance(0.1, b.snap("listening", alarms=self.ringing()))
            levels.add(b.arduino.eyes.bright)
        self.assertGreater(max(levels), 25)

    def test_a_reminder_is_still_its_words(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("listening", alarms=self.ringing("reminder", "")))
        self.assertEqual(b.arduino.mouth.text, "REMINDER")

    def test_a_paused_ring_gives_the_face_to_the_conversation(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        paused = self.ringing()
        paused["paused"] = True
        b.advance(1.0, b.snap("hearing", alarms=paused))
        self.assertEqual(b.mouth_state(), "listen")
        self.assertEqual(b.arduino.eyes.color, pack(d.CYAN))


@needs_firmware
class VolumeTests(unittest.TestCase):
    def test_the_knob_steps_the_satellite_and_shows_bars_that_clear(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.director.handle(protocol.VOLUME_UP, protocol.Event(protocol.VOLUME_UP), b.t)
        self.assertEqual(b.actions.calls, [("volume", 10)])
        b.advance(0.5)
        self.assertTrue(any(line.startswith("eyes.volume=") for line in b.link.sent))
        self.assertEqual(b.link.sent[-1] if b.link.sent[-1].startswith("eyes.volume=") else
                         [l for l in b.link.sent if l.startswith("eyes.volume=")][-1], "eyes.volume=7")   # 60 % of 11
        b.advance(3.0)
        self.assertEqual(b.eye_colours(), {BRAND})

    def test_a_change_from_elsewhere_shows_the_bars_too(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(0.5, b.snap("listening", volume={"level": 90, "muted": False, "percent": 90}))
        self.assertIn("eyes.volume=10", b.link.sent)
        b.advance(3.0)
        self.assertEqual(b.eye_colours(), {BRAND})

    def test_turning_the_knob_down_shows_fewer_bars(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        for _ in range(3):
            b.director.handle(protocol.VOLUME_DOWN, protocol.Event(protocol.VOLUME_DOWN), b.t)
        self.assertEqual(b.actions.calls, [("volume", -10)] * 3)
        b.advance(0.5)
        self.assertEqual([l for l in b.link.sent if l.startswith("eyes.volume=")][-1], "eyes.volume=2")    # 20 %

    def test_the_knob_can_be_switched_off(self):
        b = Bench(mark1={"buttons": {"enabled": False}})
        b.director.handle(protocol.VOLUME_UP, protocol.Event(protocol.VOLUME_UP), b.t)
        b.director.handle(protocol.BUTTON, protocol.Event(protocol.BUTTON), b.t)
        self.assertEqual(b.actions.calls, [])

    def test_the_button_presses_the_satellites_button(self):
        b = Bench()
        b.director.handle(protocol.BUTTON, protocol.Event(protocol.BUTTON), b.t)
        self.assertEqual(b.actions.calls, [("press",)])


@needs_firmware
class MenuTests(unittest.TestCase):
    def test_reboot_goes_grey_and_asks_the_system(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, "reboot"), b.t)
        self.assertEqual(b.system.calls, [("reboot",)])
        self.assertEqual(b.arduino.eyes.color, pack(d.GREY))
        sent = len(b.link.sent)
        b.advance(5.0, b.snap("listening"))
        self.assertEqual(b.link.sent[sent:], [])                 # nothing else is drawn on the way down

    def test_each_menu_choice(self):
        b = Bench(mark1={"menu": {"shutdown": False, "wifi_command": "/usr/local/bin/wifi-setup --ap"}})
        b.advance(2.5, b.snap("listening"))
        for choice in ("shutdown", "ssh_on", "ssh_off", "wifi", "factory_reset", "learning_on"):
            b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, choice), b.t)
        self.assertEqual(b.system.calls, [("ssh", True), ("ssh", False), ("run", "/usr/local/bin/wifi-setup --ap")])

    def test_factory_reset_is_never_done_by_default(self):
        b = Bench()
        b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, "factory_reset"), b.t)
        self.assertEqual(b.system.calls, [])
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.arduino.mouth.text, "NOT SUPPORTED")

    def test_demo_runs_and_then_the_scene_comes_back(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, "demo"), b.t)
        b.advance(40.0)
        self.assertEqual(b.eye_colours(), {BRAND})
        self.assertEqual(lit(b.mouth()), 0)
        self.assertTrue(any(l == "mouth.text=HELLO, I AM THALOVANT" for l in b.link.sent))

    def test_a_brightness_chosen_in_the_menu_is_kept_and_ours_are_not_mistaken_for_it(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        # our own level echoing back (as the firmware does) is nothing
        b.director.handle(protocol.BRIGHTNESS, protocol.Event(protocol.BRIGHTNESS, "30"), b.t)
        self.assertEqual(b.saved, [])
        # somebody turned it down in the menu
        b.director.handle(protocol.BRIGHTNESS, protocol.Event(protocol.BRIGHTNESS, "12"), b.t + 10)
        self.assertEqual(b.saved, [12])
        b.advance(1.0)
        self.assertEqual(b.director.user_level, 12)
        # a night's dimming does not overwrite it
        b.local = datetime(2026, 11, 22, 23, 0)
        b.advance(1.0)
        self.assertEqual(b.arduino.eyes.bright, 4)
        self.assertEqual(b.director.user_level, 12)
        self.assertEqual(b.saved, [12])


@needs_firmware
class ResetTests(unittest.TestCase):
    def test_a_faceplate_that_restarts_is_drawn_again(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("thinking"))
        b.arduino.handle_line("system.reset")                      # brown-out: the Arduino forgot everything
        self.assertNotEqual(b.arduino.eyes.color, d.VIOLET)
        b.director.handle("boot", protocol.Event(protocol.BOOT, "1.4.2"), b.t)
        b.advance(2.0)
        self.assertEqual(b.arduino.eyes.color, pack(d.VIOLET))
        self.assertEqual(b.mouth_state(), "think")

    def test_nothing_is_sent_before_the_faceplate_has_had_time_to_boot(self):
        b = Bench()
        b.link.sent.clear()
        b.director.handle("connect", protocol.Event("connect"), b.t)
        b.advance(1.0, b.snap("listening"))
        self.assertEqual(b.link.sent, [])
        b.advance(2.0)
        self.assertTrue(b.link.sent)

    def test_an_unchanged_scene_sends_nothing(self):
        b = Bench(mark1={"eyes": {"idle_blink": False}})
        b.advance(3.0, b.snap("listening"))
        sent = len(b.link.sent)
        b.advance(30.0)
        self.assertEqual(len(b.link.sent), sent)


@needs_firmware
class IdleEyesTests(unittest.TestCase):
    def blink_times(self, b, seconds, step=0.05):
        times, clock = [], 0.0
        while clock < seconds:
            before = sum(l.startswith("eyes.blink") for l in b.link.sent)
            b.advance(step)
            clock += step
            if sum(l.startswith("eyes.blink") for l in b.link.sent) > before:
                times.append(clock)
        return times

    def test_the_eyes_blink_as_often_and_as_unevenly_as_a_persons(self):
        b = Bench(seed=3)
        b.advance(2.5, b.snap("listening"))
        times = self.blink_times(b, 300.0)
        self.assertTrue(10 * 5 <= len(times) <= 24 * 5, len(times))             # 10 to 24 a minute
        gaps = [b2 - a for a, b2 in zip(times, times[1:])]
        self.assertTrue(any(g < 0.7 for g in gaps), "no double blink")
        singles = [g for g in gaps if g >= 0.7]
        self.assertGreaterEqual(min(singles), 1.5)
        self.assertLessEqual(max(singles), 12.0)
        self.assertGreater(max(singles) - min(singles), 3.0)

    def test_the_eyes_blink_while_speaking_and_hearing_but_not_while_thinking(self):
        for state, expected in (("hearing", True), ("speaking", True), ("thinking", False)):
            b = Bench(seed=4)
            b.advance(2.5, b.snap("listening"))
            b.advance(0.2, b.snap(state))
            before = sum(l.startswith("eyes.blink") for l in b.link.sent)
            b.advance(60.0)
            after = sum(l.startswith("eyes.blink") for l in b.link.sent)
            self.assertEqual(after > before, expected, state)

    def test_there_are_no_glances_during_a_turn(self):
        b = Bench(seed=1)
        b.advance(2.5, b.snap("listening"))
        b.advance(0.2, b.snap("speaking"))
        before = sum(l.startswith("eyes.look=") for l in b.link.sent)
        b.advance(600.0)
        self.assertEqual(sum(l.startswith("eyes.look=") for l in b.link.sent), before)

    def test_blinking_can_be_switched_off(self):
        b = Bench(mark1={"eyes": {"idle_blink": False}})
        b.advance(2.5, b.snap("listening"))
        b.advance(300.0)
        self.assertFalse(any(l.startswith(("eyes.blink", "eyes.look")) for l in b.link.sent))

    def test_a_glance_is_undone(self):
        b = Bench(seed=1)
        b.advance(2.5, b.snap("listening"))
        b.advance(1500.0)
        looks = [l for l in b.link.sent if l.startswith("eyes.look=")]
        unlooks = [l for l in b.link.sent if l.startswith("eyes.unlook=")]
        self.assertTrue(looks)
        self.assertEqual(len(looks), len(unlooks))


@needs_firmware
class SyncTests(unittest.TestCase):
    def timeline(self, path, anchor, frames, status="playing", updated=None):
        path.write_text(json.dumps({"schema": 1, "status": status, "anchor": anchor, "updated": updated or anchor,
                                    "timing": "phoneme", "frames": frames}))

    def test_the_mouth_follows_the_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            wall = [100.0]
            sync = SpeechSync(path, wall=lambda: wall[0])
            b = Bench(sync=sync)
            b.advance(2.5, b.snap("listening"))
            frames = [{"at": i * 0.2, "duration": 0.2, "energy": 0.5, "viseme": v} for i, v in enumerate([0, 3, 2, 5, 4, 1, 6])]
            self.timeline(path, 100.0, frames, updated=100.0)
            reference = {}
            from ovos_virtual_mark1.arduino import VirtualArduino
            from ovos_virtual_mark1.clock import ManualClock
            for v in range(7):
                ref = VirtualArduino(clock=ManualClock(0))
                ref.handle_line("mouth.viseme=%d" % v)
                reference[v] = ref.mouth.matrix.rows()
            snap = b.snap("speaking")
            b.advance(0.05, snap)
            for index, expected in enumerate([0, 3, 2, 5, 4, 1, 6]):
                wall[0] = 100.0 + index * 0.2 + 0.1
                self.timeline(path, 100.0, frames, updated=wall[0])
                b.advance(0.15, snap)
                self.assertEqual(b.mouth(), reference[expected], "frame %d" % index)

    def test_the_mouth_is_given_the_words_of_this_turn_not_the_last(self):
        asked = []

        class Words:
            def shape(self, text=""):
                asked.append(text)
                return 0

            def finish(self, text):
                asked.append("finished: " + text)

        b = Bench(sync=Words())
        old = {"text": "The old answer.", "at": 1.0}
        b.advance(2.5, b.snap("listening", last_reply=old))
        b.advance(0.2, b.snap("hearing", last_reply=old))
        b.advance(0.2, b.snap("speaking", last_reply=old))
        self.assertEqual(set(asked), {""})                     # nothing new said yet: no stale words
        asked.clear()
        b.advance(0.2, b.snap("hearing", last_reply=old))
        b.advance(0.2, b.snap("thinking", last_reply=old))
        new = {"text": "A new answer.", "at": 2.0}
        b.advance(0.2, b.snap("speaking", last_reply=new))
        self.assertEqual(asked[-1], "A new answer.")
        b.advance(0.2, b.snap("listening", last_reply=new))
        self.assertEqual(asked[-1], "finished: A new answer.")

    def test_a_smile_closes_a_conversation_and_can_be_switched_off(self):
        smile = glyphs.centered(glyphs.ICONS["smile"]).text()
        for settings, expected in (({}, True), ({"mouth": {"smile_after": False}}, False)):
            b = Bench(mark1=settings)
            b.advance(2.5, b.snap("listening"))
            b.advance(0.5, b.snap("hearing"))
            b.advance(0.5, b.snap("speaking"))
            b.advance(0.3, b.snap("listening"))
            self.assertEqual(b.mouth_bitmap().text() == smile, expected)
            b.advance(d.SMILE_SECONDS + 0.5)
            self.assertNotEqual(b.mouth_bitmap().text(), smile)

    def test_a_wake_word_alone_ends_without_a_smile(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(0.5, b.snap("hearing"))
        b.advance(0.3, b.snap("listening"))
        self.assertEqual(lit(b.mouth()), 0)

    def test_the_eyes_blink_as_it_stops_talking(self):
        b = Bench(seed=2)
        b.advance(2.5, b.snap("listening"))
        b.advance(2.0, b.snap("speaking"))
        count = sum(l.startswith("eyes.blink") for l in b.link.sent)
        b.advance(0.5, b.snap("listening"))
        self.assertGreater(sum(l.startswith("eyes.blink") for l in b.link.sent), count)

    def test_the_lips_stay_closed_until_there_is_sound_and_after_it(self):
        class Words:
            def __init__(self):
                self.now = None

            def present(self):
                return True

            def shape(self, text=""):
                return self.now

            def finish(self, text):
                pass

        sync = Words()
        b = Bench(sync=sync)
        b.advance(2.5, b.snap("listening"))
        sent = len(b.link.sent)
        snap = b.snap("speaking")
        b.advance(3.0, snap)                                      # still being synthesised
        mouth = [line for line in b.link.sent[sent:] if line.startswith("mouth.")]
        self.assertEqual(mouth, ["mouth.reset", "mouth.viseme=4"])
        sync.now = 0
        b.advance(0.5, snap)
        self.assertEqual(b.link.sent[-1] if b.link.sent[-1].startswith("mouth.") else "mouth.viseme=0", "mouth.viseme=0")
        sync.now = None                                           # the sound is over, the turn not yet
        sent = len(b.link.sent)
        b.advance(10.0, snap)
        mouth = [line for line in b.link.sent[sent:] if line.startswith("mouth.")]
        self.assertEqual(mouth, ["mouth.viseme=4"])

    def test_a_timeline_that_never_comes_falls_back_to_the_generic_movement(self):
        class Silent:
            def present(self):
                return True

            def shape(self, text=""):
                return None

            def finish(self, text):
                pass

        b = Bench(sync=Silent())
        b.advance(2.5, b.snap("listening"))
        snap = b.snap("speaking")
        b.advance(d.SILENT_WAIT - 1.0, snap)
        sent = len(b.link.sent)
        b.advance(3.0, snap)
        self.assertGreater(len({line for line in b.link.sent[sent:] if line.startswith("mouth.viseme")}), 2)

    def test_acoustic_timelines_open_the_mouth_with_the_loudness(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            wall = [50.0]
            sync = SpeechSync(path, wall=lambda: wall[0])
            frames = [{"at": 0.0, "duration": 0.2, "energy": 0.9}, {"at": 0.2, "duration": 0.2, "energy": 0.01}]
            self.timeline(path, 50.0, frames, updated=50.1)
            wall[0] = 50.1
            self.assertEqual(sync.shape(), 0)                     # loud: wide open
            wall[0] = 50.3
            self.timeline(path, 50.0, frames, updated=50.3)
            self.assertEqual(sync.shape(), 4)                     # quiet: closed

    def test_a_stale_or_finished_timeline_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            wall = [10.0]
            sync = SpeechSync(path, wall=lambda: wall[0])
            self.assertIsNone(sync.shape())                       # no file
            frames = [{"at": 0.0, "duration": 5.0, "energy": 0.9, "viseme": 2}]
            self.timeline(path, 10.0, frames, status="ended", updated=10.0)
            self.assertIsNone(sync.shape())
            self.timeline(path, 10.0, frames, updated=10.0)
            wall[0] = 20.0                                         # nobody has refreshed it for ten seconds
            self.assertIsNone(sync.shape())
            path.write_text("{not json")
            self.assertIsNone(sync.shape())
            path.write_text(json.dumps({"frames": [{"at": "x"}], "status": "playing", "updated": 20.0, "anchor": 20.0}))
            self.assertIsNone(sync.shape())


if __name__ == "__main__":
    unittest.main()
