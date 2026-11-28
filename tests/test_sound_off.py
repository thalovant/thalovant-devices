"""A speaker that is off (volume muted, or at zero) says so, for as long as it is.

The lamps and the Mark 1 are tested apart, rule by rule: what the sound-off look replaces, and what shows over it.
"""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests.harness import Bench, doc, lit, needs_firmware, pack
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.aiy import ktd202x
from thalovant_devices.mark1 import director as d
from thalovant_devices.mark1 import glyphs, protocol

#: What the satellite writes when the knob has been turned to zero: muted, the last level kept.
KNOB_AT_ZERO = {"level": 10, "muted": True, "percent": 0}
#: What it writes with one volume (`audio.master_volume`) and the speaker's own level at zero: not muted.
MASTER_AT_ZERO = {"level": 0, "muted": False, "percent": 0, "master": True}
ON = {"level": 50, "muted": False, "percent": 50}


def volume(percent, muted=False):
    return {"level": percent, "muted": muted, "percent": 0 if muted else percent}


RINGING = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}
PAUSED = dict(RINGING, paused=True)
UNREAD = {"count": 1, "unread": 1, "items": []}
NO_HUB = {"connected": False, "host": "hub", "name": "Hub"}


def timer(left, wall=1000.0):
    return {"ringing": None, "paused": False,
            "next": {"kind": "timer", "id": "t", "due": wall + left, "state": "scheduled"}}


def snap(state_name="listening", alive=True, off=True, **extra):
    if off:
        extra.setdefault("volume", dict(KNOB_AT_ZERO))
    return state.parse(doc(state_name, **extra), alive=alive)


class SnapshotTests(unittest.TestCase):
    def test_muted_or_zero_is_off_and_anything_else_is_not(self):
        for reading in (KNOB_AT_ZERO, MASTER_AT_ZERO, {"muted": True}, {"percent": 0}, volume(60, muted=True)):
            self.assertTrue(snap(volume=reading).sound_off, reading)
        for reading in (ON, volume(1), volume(100)):
            self.assertFalse(snap(volume=reading).sound_off, reading)

    def test_an_unknown_volume_is_not_off(self):
        for reading in (None, {}, [], "0", {"percent": None}, {"percent": "0"}, {"percent": False},
                        {"muted": "true"}, {"muted": 1}):
            self.assertFalse(snap(volume=reading).sound_off, reading)
        document = doc("listening")
        del document["volume"]                                    # a satellite that has not read its speaker yet
        self.assertFalse(state.parse(document).sound_off)

    def test_a_satellite_that_is_stopped_or_dead_says_nothing_of_its_speaker(self):
        self.assertFalse(snap("down").sound_off)
        self.assertFalse(snap(alive=False).sound_off)
        self.assertFalse(state.DOWN.sound_off)
        self.assertTrue(snap("starting").sound_off)

    def test_a_sounding_alarm_is_heard_and_a_paused_one_is_not(self):
        self.assertFalse(snap("speaking", alarms=RINGING).sound_off)
        self.assertTrue(snap("hearing", alarms=PAUSED).sound_off)

    def test_the_state_file_says_it_again_after_a_restart_and_a_stale_one_says_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / state.FILE_NAME
            path.write_text(json.dumps(doc("listening", volume=KNOB_AT_ZERO)), encoding="utf-8")
            for _daemon in range(2):                             # a daemon that has just started reads it at once
                self.assertTrue(state.StateReader(path).poll().sound_off)
            clock = [100.0]
            reader = state.StateReader(path, monotonic=lambda: clock[0])
            self.assertTrue(reader.poll().sound_off)
            clock[0] += state.FRESH_SECONDS + 1
            self.assertFalse(reader.poll().sound_off)


class LampModeTests(unittest.TestCase):
    def mode(self, s, wakeword_only=False, extras=True, muted=False):
        return indicator.mode_for(s, wakeword_only=wakeword_only, extras=extras, muted=muted)

    def test_it_takes_the_place_of_a_dark_lamp(self):
        self.assertEqual(self.mode(snap()), indicator.SOUND_OFF)
        self.assertEqual(self.mode(snap(volume=MASTER_AT_ZERO)), indicator.SOUND_OFF)
        self.assertEqual(self.mode(snap(off=False)), indicator.OFF)
        self.assertEqual(self.mode(snap(volume={})), indicator.OFF)

    def test_a_ringing_alarm_comes_first(self):
        for extras in (True, False):
            self.assertNotEqual(self.mode(snap("speaking", alarms=RINGING), extras=extras), indicator.SOUND_OFF)
        self.assertEqual(self.mode(snap("speaking", alarms=RINGING)), indicator.ALARM)

    def test_the_muted_microphone_wins(self):
        for name in ("listening", "speaking", "thinking"):
            self.assertEqual(self.mode(snap(name), muted=True), indicator.MUTED, name)

    def test_hearing_and_thinking_look_as_usual(self):
        self.assertEqual(self.mode(snap("hearing")), indicator.LISTEN)
        self.assertEqual(self.mode(snap("thinking")), indicator.THINK)

    def test_an_answer_nobody_hears_is_the_sound_off_light(self):
        self.assertEqual(self.mode(snap("speaking")), indicator.SOUND_OFF)
        self.assertEqual(self.mode(snap("speaking", off=False)), indicator.SPEAK)

    def test_starting_offline_and_a_notification_show_over_it(self):
        self.assertEqual(self.mode(snap("starting")), indicator.STARTING)
        self.assertEqual(self.mode(snap(hub=NO_HUB)), indicator.OFFLINE)
        self.assertEqual(self.mode(snap(notifications=UNREAD)), indicator.NOTIFY)

    def test_it_is_a_mute_so_it_needs_no_extras_and_shows_where_wakeword_only_is_dark(self):
        self.assertEqual(self.mode(snap(), extras=False), indicator.SOUND_OFF)
        self.assertEqual(self.mode(snap(hub=NO_HUB), extras=False), indicator.SOUND_OFF)
        for name in ("thinking", "speaking", "listening"):
            self.assertEqual(self.mode(snap(name), wakeword_only=True), indicator.SOUND_OFF, name)
        self.assertEqual(self.mode(snap("hearing"), wakeword_only=True), indicator.LISTEN)

    def test_a_single_lamps_light_is_steady_and_clearly_dimmer_than_the_muted_microphones(self):
        seen = {indicator.brightness(indicator.SOUND_OFF, t / 10.0, pulse=pulse)
                for t in range(200) for pulse in (True, False)}
        self.assertEqual(seen, {indicator.SOUND_OFF_BRIGHTNESS})
        muted = indicator.brightness(indicator.MUTED, 0.0, pulse=True)
        self.assertLessEqual(indicator.duty(indicator.SOUND_OFF_BRIGHTNESS), indicator.duty(muted) / 5)
        self.assertGreater(indicator.duty(indicator.SOUND_OFF_BRIGHTNESS), 0.08)      # and plainly lit

    def test_purple_is_no_other_signals_colour(self):
        others = [getattr(indicator, name) for name in dir(indicator)
                  if name.endswith("_RGB") and name != "SOUND_OFF_RGB"]
        others += [d.BRAND, d.CYAN, d.VIOLET, d.AMBER, d.YELLOW, d.RED, d.MUTED_RED, d.GREY]
        for other in others:
            self.assertGreater(sum(abs(a - b) for a, b in zip(indicator.SOUND_OFF_RGB, other)), 80, other)
        red, green, blue = indicator.SOUND_OFF_RGB
        self.assertTrue(green == 0 and red > 100 and blue > 100)


class Device:
    def __init__(self):
        self.value = 0

    def close(self):
        pass


class Actions:
    def __init__(self):
        self.calls = []

    def press(self): self.calls.append("press")
    def listen(self): self.calls.append("listen")
    def stop(self): self.calls.append("stop")
    def close(self): pass


class Mute:
    muted = off = True

    def keep(self):
        pass


class LampServiceTests(unittest.TestCase):
    """The loop that drives a lamp: the passing signals, the night, and both kinds of Bonnet."""

    def service(self, lamp=None, local=datetime(2026, 11, 28, 14, 0), wall=1000.0, **aiy):
        cfg, problems = config.validate({"aiy": aiy})
        self.assertEqual(problems, [])
        self.device = Device()
        lamp = lamp if lamp is not None else lamps.PwmLamp(self.device)
        self.actions = Actions()
        return lamps.IndicatorService(cfg.aiy, lamp, Path("/nowhere/s"), Path("/nowhere/c"), actions=self.actions,
                                      button_action="listen", wall=lambda: wall, local_time=lambda: local)

    def tick(self, service, now, state_name="listening", **extra):
        service.tick(snap(state_name, **extra), now)
        return service.mode

    def test_it_lasts_as_long_as_the_sound_is_off_and_is_there_from_the_first_look(self):
        service = self.service()
        for now in (1.0, 2.0, 60.0, 3600.0, 86400.0):
            self.assertEqual(self.tick(service, now), indicator.SOUND_OFF, now)       # no volume flash at start
            self.assertAlmostEqual(self.device.value, indicator.duty(indicator.SOUND_OFF_BRIGHTNESS), places=3)
        self.assertEqual(service.interval(), service.DARK_INTERVAL)                   # it stands still
        self.assertEqual(self.tick(service, 90000.0, volume=ON), indicator.VOLUME)
        self.assertEqual(self.tick(service, 90010.0, volume=ON), indicator.OFF)
        self.assertEqual(self.device.value, 0)

    def test_turned_to_zero_it_shows_the_change_and_then_stays(self):
        service = self.service()
        self.assertEqual(self.tick(service, 1.0, volume=ON), indicator.OFF)
        self.assertEqual(self.tick(service, 2.0), indicator.VOLUME)
        self.assertAlmostEqual(self.device.value, indicator.duty(indicator.VOLUME_SILENT), places=3)
        self.assertEqual(self.tick(service, 2.0 + indicator.VOLUME_SECONDS + 0.1), indicator.SOUND_OFF)

    def test_a_failed_request_shows_over_it(self):
        service = self.service()
        self.tick(service, 1.0, errors=0)
        self.assertEqual(self.tick(service, 2.0, errors=1), indicator.ERROR)
        self.assertEqual(self.tick(service, 2.1 + indicator.ERROR_SECONDS, errors=1), indicator.SOUND_OFF)

    def test_a_timer_ticks_over_it_at_rest_but_not_over_a_silent_answer(self):
        service = self.service()
        self.assertEqual(self.tick(service, 1.0, alarms=timer(120.0)), indicator.TIMER)
        self.assertEqual(self.tick(service, 1.1, alarms=timer(120.0)), indicator.TIMER)     # and keeps the lamp
        service = self.service()
        for left in (120.0, 5.0):
            self.assertEqual(self.tick(service, 1.0, "speaking", alarms=timer(left)), indicator.SOUND_OFF, left)
        self.assertEqual(self.tick(self.service(), 1.0, alarms=timer(100 * 60.0)), indicator.SOUND_OFF)

    def test_after_a_silent_answer_a_timer_takes_the_lamp_back(self):
        service = self.service()
        self.tick(service, 1.0, "thinking", alarms=timer(300.0))
        self.tick(service, 2.0, "speaking", alarms=timer(300.0))
        self.tick(service, 3.0, alarms=timer(300.0))
        self.assertEqual(self.tick(service, 3.5, alarms=timer(300.0)), indicator.TIMER)

    def test_the_muted_microphone_has_the_lamp_to_itself(self):
        service = self.service()
        service.mute = Mute()
        self.assertEqual(self.tick(service, 1.0), indicator.MUTED)
        self.assertEqual(self.device.value, 1.0)

    def test_a_press_still_lights_the_lamp_at_once(self):
        service = self.service()
        self.tick(service, 1.0)
        service.press()
        self.assertEqual(self.tick(service, service._mono() + 0.1), indicator.LISTEN)
        self.assertEqual(self.tick(service, service._mono() + 5.0), indicator.SOUND_OFF)

    def test_the_night_dims_it_and_never_makes_it_dark(self):
        night = datetime(2026, 11, 28, 23, 0)
        day = indicator.duty(indicator.SOUND_OFF_BRIGHTNESS)
        for setting in (0.0, 0.1, 0.35, 1.0):
            service = self.service(local=night, night_brightness=setting)
            self.assertEqual(self.tick(service, 1.0), indicator.SOUND_OFF)
            self.assertGreaterEqual(self.device.value, round(indicator.duty(indicator.NIGHT_FLOOR), 3), setting)
            if setting < 1.0:
                self.assertLess(self.device.value, day / 2, setting)
        # The other quiet signals keep their rule: 0 turns them off at night.
        service = self.service(local=night, night_brightness=0.0)
        service.tick(snap(off=False, notifications=UNREAD), 1.0)
        self.assertEqual(self.device.value, 0)

    def test_the_multicolor_bonnet_is_steady_purple_by_day_and_night(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, text in (("multi_index", "blue green red\n"), ("max_brightness", "192\n"),
                               ("multi_intensity", "0 0 0\n"), ("brightness", "0\n")):
                (folder / name).write_text(text)
            read = lambda name: (folder / name).read_text().strip()
            red, green, blue = indicator.SOUND_OFF_RGB
            service = self.service(lamp=lamps.MulticolorLamp(str(folder)))
            self.tick(service, 1.0)
            self.assertEqual(read("multi_intensity"), "%d %d %d" % (blue, green, red))
            by_day = int(read("brightness"))
            self.assertTrue(0 < by_day < 192 / 5, by_day)
            self.tick(service, 99.0)
            self.assertEqual(int(read("brightness")), by_day)
            (folder / "brightness").write_text("0\n")
            service = self.service(lamp=lamps.MulticolorLamp(str(folder)), local=datetime(2026, 11, 28, 23, 0),
                                   night_brightness=0.0)
            self.tick(service, 1.0)
            self.assertTrue(0 < int(read("brightness")) < by_day)

    def test_googles_driver_is_given_a_steady_purple_dimmed_at_night(self):
        written = []

        class Driver:
            def apply(self, pattern, rgb, lit_state):
                written.append((pattern, rgb, lit_state))
                return True

            def off(self):
                written.append("off")
                return True

        for local in (datetime(2026, 11, 28, 14, 0), datetime(2026, 11, 28, 23, 0)):
            service = self.service(lamp=lamps.RgbLamp(Driver()), local=local, night_brightness=0.0)
            self.tick(service, 1.0)
            self.tick(service, 2.0)
        self.assertEqual(len(written), 2)                                   # set once each, then left alone
        (day, night) = written
        for pattern, rgb, lit_state in written:
            self.assertEqual((pattern, lit_state, rgb[1]), (None, ktd202x.ON, 0))
            self.assertTrue(rgb[0] > 0 and rgb[2] > 0, rgb)
        self.assertTrue(sum(night[1]) < sum(day[1]) < 120, written)

    def test_a_plain_led_follows_too(self):
        cfg, _ = config.validate({"led": {}})
        device = Device()
        service = lamps.IndicatorService(cfg.led, lamps.PwmLamp(device), Path("/nowhere/s"), Path("/nowhere/c"),
                                         actions=Actions())
        service._local = lambda: datetime(2026, 11, 28, 14, 0)
        service.tick(snap(), 1.0)
        self.assertAlmostEqual(device.value, indicator.duty(indicator.SOUND_OFF_BRIGHTNESS), places=3)


PURPLE = pack(indicator.SOUND_OFF_RGB)


def icon(name, dot=False):
    face = glyphs.centered(glyphs.ICONS[name])
    if dot:
        face.set(face.width - 1, face.height - 1)
    return [r.replace("#", "1").replace(".", "0") for r in face.text()]


@needs_firmware
class Mark1Tests(unittest.TestCase):
    def bench(self, mark1=None, **kwargs):
        mark1 = dict(mark1 or {})
        mark1.setdefault("eyes", {}).setdefault("idle_blink", False)     # a blink caught halfway has dark LEDs
        return Bench(mark1=mark1, **kwargs)

    def off(self, b, state_name="listening", **extra):
        extra.setdefault("volume", dict(KNOB_AT_ZERO))
        return b.snap(state_name, **extra)

    def run_off(self, b, seconds=2.5, state_name="listening", **extra):
        b.advance(seconds, self.off(b, state_name, **extra))

    def assert_sound_off(self, b, eyes=PURPLE, mouth="soundoff"):
        self.assertEqual(b.eye_colours(), {eyes})
        self.assertEqual(b.mouth(), icon(mouth))

    def test_at_rest_purple_eyes_and_a_crossed_out_speaker_from_the_first_look(self):
        for reading in (KNOB_AT_ZERO, MASTER_AT_ZERO):
            b = self.bench()
            self.run_off(b, volume=reading)
            self.assert_sound_off(b)
            self.assertEqual(b.arduino.eyes.bright, 30)

    def test_it_stays_and_survives_a_faceplate_reset(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 600.0)
        self.assert_sound_off(b)
        b.arduino = type(b.arduino)(clock=b.clock)                        # a brown-out: it has forgotten everything
        b.director.handle("boot", protocol.Event(protocol.BOOT, "1.4.2"), b.t)
        self.run_off(b, 3.0)
        self.assert_sound_off(b)

    def test_an_unknown_volume_or_one_that_is_on_changes_nothing(self):
        for reading in ({}, ON):
            b = self.bench()
            b.advance(2.5, b.snap("listening", volume=reading))
            self.assertEqual(b.eye_colours(), {pack(d.BRAND)})
            self.assertEqual(lit(b.mouth()), 0)

    def test_the_knob_turned_to_zero_shows_the_bars_then_stays_purple_and_up_again_is_blue(self):
        b = self.bench()
        b.advance(2.5, b.snap("listening", volume=volume(10)))
        self.run_off(b, 0.5)
        self.assertEqual(b.arduino.eyes.current_anim.value, "volume")
        self.run_off(b, 3.0)
        self.assert_sound_off(b)
        b.advance(4.0, b.snap("listening", volume=volume(10)))
        self.assertEqual(b.eye_colours(), {pack(d.BRAND)})
        self.assertEqual(lit(b.mouth()), 0)

    def test_hearing_and_thinking_look_as_usual(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 1.0, "hearing")
        self.assertEqual((b.eye_colours(), b.mouth_state()), ({pack(d.CYAN)}, "listen"))
        self.run_off(b, 2.0, "thinking")
        self.assertEqual((b.arduino.eyes.color, b.mouth_state()), (pack(d.VIOLET), "think"))

    def test_a_silent_answer_moves_no_lips(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 1.0, "thinking")
        b.link.sent.clear()
        self.run_off(b, 3.0, "speaking", volume=MASTER_AT_ZERO)
        self.assert_sound_off(b)
        self.assertFalse([line for line in b.link.sent
                          if line.startswith(("mouth.talk", "mouth.viseme", "mouth.lips"))], b.link.sent)

    def test_a_reply_a_muted_speaker_did_not_say_is_still_written_then_the_mark_returns(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 1.0, "thinking")
        reply = {"text": "It is 3:42 PM.", "at": 50.0}
        b.link.sent.clear()
        self.run_off(b, 4.0, last_reply=reply)
        self.assertIn("mouth.text=IT IS 3:42 PM.", b.link.sent)
        self.run_off(b, 15.0, last_reply=reply)
        self.assert_sound_off(b)

    def test_no_smile_in_its_place_after_a_silent_conversation(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 1.0, "speaking", volume=MASTER_AT_ZERO)
        self.run_off(b, 0.5)
        self.assertEqual(b.mouth(), icon("soundoff"))

    def test_it_takes_the_place_of_every_idle_face(self):
        for idle in ("blank", "clock", "smile", "info"):
            b = self.bench({"mouth": {"idle": idle}})
            self.run_off(b, 60.0)
            self.assertEqual(b.mouth(), icon("soundoff"), idle)

    def test_a_ringing_alarm_comes_first(self):
        b = self.bench()
        self.run_off(b)
        self.run_off(b, 3.0, "speaking", alarms=RINGING)
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertNotEqual(b.mouth(), icon("soundoff"))
        self.assertGreater(lit(b.mouth()), 20)                          # the bells, or the time

    def test_the_muted_microphone_has_the_eyes_and_the_mouth_says_both(self):
        b = self.bench()
        b.director.mic_muted = True
        for name, reading in (("listening", KNOB_AT_ZERO), ("speaking", MASTER_AT_ZERO)):
            self.run_off(b, 3.0, name, volume=reading)
            self.assert_sound_off(b, eyes=pack(d.MUTED_RED), mouth="muted_soundoff")
        b.advance(3.0, b.snap("listening", volume=ON))
        b.advance(3.0)
        self.assertEqual(b.mouth(), icon("muted"))
        b.director.mic_muted = False
        self.run_off(b, 12.0)
        self.assert_sound_off(b)

    def test_offline_and_down_show_over_it(self):
        b = self.bench()
        self.run_off(b, hub=NO_HUB)
        self.assert_sound_off(b, eyes=pack(d.AMBER), mouth="offline")
        b.t += 200
        b.director.started -= 200
        self.run_off(b, 3.0, "down")
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertEqual(b.mouth(), icon("warning"))

    def test_a_waiting_notification_keeps_the_eyes_and_the_mouth_still_says_the_sound_is_off(self):
        for idle in ("blank", "info"):
            b = self.bench({"mouth": {"idle": idle}})
            self.run_off(b)
            colours = set()
            snapshot = self.off(b, notifications=UNREAD)
            for _ in range(30):
                b.advance(0.1, snapshot)
                colours |= b.eye_colours()
            self.assertIn(pack(d.YELLOW), colours)
            self.assertNotIn(PURPLE, colours - {pack(d.YELLOW), 0})
            self.assertEqual(b.mouth(), icon("soundoff"), idle)

    def test_a_failed_request_frowns_over_it(self):
        b = self.bench()
        self.run_off(b, errors=0)
        self.run_off(b, 1.0, "thinking", errors=1)
        self.run_off(b, 1.0, errors=1)
        self.assert_sound_off(b, eyes=pack(d.AMBER), mouth="frown")
        self.run_off(b, d.FROWN_SECONDS + 1.0, errors=1)
        self.assert_sound_off(b)

    def test_a_timer_shows_over_it(self):
        b = self.bench(local=datetime(2026, 11, 22, 14, 30, 0))
        wall = b.local.timestamp()
        self.run_off(b, alarms=timer(8.0, wall))
        self.assertEqual(b.eye_colours(), {pack(d.AMBER)})
        self.assertNotEqual(b.mouth(), icon("soundoff"))
        b = self.bench()
        self.run_off(b, alarms=timer(3000.0, wall))                     # a long one takes turns with the mark
        seen = set()
        for _ in range(100):
            b.advance(0.5)
            seen.add(tuple(b.mouth()))
        self.assertIn(tuple(icon("soundoff")), seen)
        self.assertGreater(len(seen), 1)
        self.assertEqual(b.eye_colours(), {PURPLE})

    def test_starting_spins_as_always(self):
        b = self.bench()
        self.run_off(b, 3.0, "starting")
        self.assertEqual(b.arduino.eyes.current_anim.value, "spin")
        self.assertEqual(lit(b.mouth()), 0)

    def test_at_night_it_is_dimmed_and_still_there(self):
        for level in (1, 4):
            b = self.bench({"night": {"eyes_level": level}}, local=datetime(2026, 11, 22, 23, 30))
            b.director.handle("boot", protocol.Event(protocol.BOOT, "1.6.0"), b.t)
            self.run_off(b, 3.0)
            self.assertEqual(b.arduino.eyes.bright, level)
            self.assert_sound_off(b)
            self.assertIn(protocol.mouth_level(3), b.link.sent)
        # What the strip is given at the dimmest setting: the firmware scales each channel by (level + 1) / 256.
        self.assertTrue(all(channel * 2 // 256 >= 1 for channel in indicator.SOUND_OFF_RGB if channel))

    def test_at_night_an_alarm_that_is_set_keeps_its_led_beside_the_mark(self):
        b = self.bench(local=datetime(2026, 11, 22, 23, 30))
        wall = b.local.timestamp()
        alarm = {"ringing": None, "paused": False,
                 "next": {"kind": "alarm", "id": "a", "due": wall + 7 * 3600, "state": "scheduled"}}
        self.run_off(b, 3.0, alarms=alarm)
        self.assertEqual(b.mouth(), icon("soundoff", dot=True))

    def test_the_two_marks_are_their_own(self):
        drawn = {name: glyphs.centered(glyphs.ICONS[name]).text() for name in glyphs.ICONS}
        for name in ("soundoff", "muted_soundoff"):
            self.assertEqual([other for other in drawn if drawn[other] == drawn[name]], [name])
        self.assertEqual((glyphs.ICONS["muted_soundoff"].width, glyphs.ICONS["muted_soundoff"].height), (32, 8))


if __name__ == "__main__":
    unittest.main()
