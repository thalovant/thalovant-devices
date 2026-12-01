# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
""""Find my speaker" and the wake word test on the lights: the `find` and `wake_try` keys of the state file."""
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests.harness import Bench, doc, needs_firmware, pack
from tests.test_mute import Base, FakeActions, FakeMute, Lamp
from thalovant_devices import config, files, indicator, lamps, state
from thalovant_devices.aiy import daemon as aiy_daemon
from thalovant_devices.led import daemon as led_daemon
from thalovant_devices.mark1 import director as d
from thalovant_devices.mark1 import protocol
from thalovant_devices.mark1.daemon import Mark1Service

FIND = {"id": "f1", "seconds": 10}
TEST = {"id": "t1", "seconds": 60, "hits": 0}
RINGING = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}


def snap(state_name="listening", alive=True, **extra):
    return state.parse(doc(state_name, **extra), alive=alive)


class StateTests(unittest.TestCase):
    def test_an_older_satellite_says_nothing_and_nothing_changes(self):
        old = snap()
        self.assertEqual((old.find, old.wake_try), (None, None))
        asked = indicator.Asked()
        asked.look(old, 1.0)
        self.assertEqual((asked.finding, asked.testing, asked.hit), (False, False, False))
        self.assertEqual(indicator.mode_for(old, wakeword_only=False, extras=True, asked=asked), indicator.OFF)

    def test_what_is_read(self):
        read = snap(find=FIND, wake_try=dict(TEST, hits=2))
        self.assertEqual((read.find, read.wake_try), (("f1", 10.0), ("t1", 60.0, 2)))
        self.assertEqual(snap(find={"id": "x", "seconds": 10 ** 9}).find, ("x", state.ASKED_SECONDS_MOST))
        self.assertEqual(snap(wake_try={"id": "t", "seconds": 5, "hits": "many"}).wake_try, ("t", 5.0, 0))

    def test_what_cannot_be_read_is_nothing(self):
        for odd in (None, 1, "find", [], {}, {"id": "", "seconds": 10}, {"id": 5, "seconds": 10},
                    {"id": "a"}, {"id": "a", "seconds": 0}, {"id": "a", "seconds": -1},
                    {"id": "a", "seconds": True}, {"id": "a", "seconds": float("nan")}):
            read = snap(find=odd, wake_try=odd)
            self.assertEqual((read.find, read.wake_try), (None, None), odd)

    def test_a_dead_or_stopped_satellite_asks_for_nothing(self):
        for dead in (snap(alive=False, find=FIND, wake_try=TEST), snap("down", find=FIND, wake_try=TEST)):
            self.assertEqual((dead.find, dead.wake_try), (None, None))


class TimingTests(unittest.TestCase):
    def test_it_ends_on_its_own_clock_when_the_satellite_never_takes_the_key_away(self):
        asked = indicator.Asked()
        for key, flag, seconds in (({"find": FIND}, "finding", 10.0), ({"wake_try": TEST}, "testing", 60.0)):
            asked.look(snap(**key), 100.0)
            self.assertTrue(getattr(asked, flag))
            asked.look(snap(**key), 100.0 + seconds - 0.1)
            self.assertTrue(getattr(asked, flag))
            asked.look(snap(**key), 100.0 + seconds)
            self.assertFalse(getattr(asked, flag))
            asked.look(snap(**key), 100.0 + seconds + 60)             # the same id does not start again
            self.assertFalse(getattr(asked, flag))

    def test_it_ends_when_the_key_goes_and_a_new_id_starts_anew(self):
        asked = indicator.Asked()
        asked.look(snap(find=FIND), 0.0)
        asked.look(snap(), 1.0)
        self.assertFalse(asked.finding)
        asked.look(snap(find={"id": "f2", "seconds": 10}), 20.0)
        self.assertTrue(asked.finding)

    def test_a_try_that_would_wake_shows_for_a_moment(self):
        asked = indicator.Asked()
        asked.look(snap(wake_try=dict(TEST, hits=1)), 0.0)            # first seen with one: not news
        self.assertFalse(asked.hit)
        asked.look(snap(wake_try=dict(TEST, hits=2)), 1.0)
        self.assertTrue(asked.hit)
        asked.look(snap(wake_try=dict(TEST, hits=2)), 1.0 + indicator.HIT_SECONDS - 0.01)
        self.assertTrue(asked.hit)
        asked.look(snap(wake_try=dict(TEST, hits=2)), 1.0 + indicator.HIT_SECONDS)
        self.assertEqual((asked.hit, asked.testing), (False, True))


class ModeTests(unittest.TestCase):
    def mode(self, s, extras=True, **muted):
        asked = indicator.Asked()
        asked.look(s, 0.0)
        return indicator.mode_for(s, wakeword_only=False, extras=extras, asked=asked, **muted)

    def test_a_ringing_alarm_then_the_microphone_then_find_then_the_test_then_the_turn(self):
        both = dict(find=FIND, wake_try=TEST)
        self.assertEqual(self.mode(snap(alarms=RINGING, **both), muted=True), indicator.ALARM)
        self.assertEqual(self.mode(snap(**both), muted=True), indicator.MUTED_FIND)
        self.assertEqual(self.mode(snap(wake_try=TEST), muted=True), indicator.MUTED)
        self.assertEqual(self.mode(snap(**both), mic_open=True), indicator.MIC_OPEN)
        self.assertEqual(self.mode(snap("hearing", **both)), indicator.FIND)
        self.assertEqual(self.mode(snap("speaking", wake_try=TEST)), indicator.TESTING)
        self.assertEqual(self.mode(snap(hub={"connected": False}, wake_try=TEST)), indicator.TESTING)

    def test_somebody_asked_so_extras_off_does_not_apply(self):
        self.assertEqual(self.mode(snap(find=FIND), extras=False), indicator.FIND)
        self.assertEqual(self.mode(snap(wake_try=TEST), extras=False), indicator.TESTING)


class PatternTests(unittest.TestCase):
    def test_find_on_one_colour_is_four_flashes_and_a_pause(self):
        lit = [indicator.brightness(indicator.FIND, ms / 1000.0, pulse=False) for ms in range(50, 1300, 100)]
        self.assertEqual(lit, [1, 0, 1, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0])
        self.assertEqual(indicator.brightness(indicator.FIND, 1.35, pulse=True), 1.0)

    def test_the_test_breathes_low(self):
        seen = [indicator.brightness(indicator.TESTING, t / 100.0, pulse=False) for t in range(240)]
        self.assertAlmostEqual(min(seen), indicator.TEST_LOW)
        self.assertAlmostEqual(max(seen), indicator.TEST_HIGH)
        self.assertEqual(indicator.brightness(indicator.HIT, 0.3, pulse=False), 1.0)

    def test_a_muted_light_that_is_found_dips_and_is_never_dark(self):
        seen = {indicator.brightness(indicator.MUTED_FIND, t / 100.0, pulse=False) for t in range(200)}
        self.assertEqual(seen, {indicator.MUTED_BRIGHTNESS, indicator.FIND_MUTED_LOW})


class Device:
    value = 0.0

    def close(self):
        pass


class Driver:
    def __init__(self):
        self.written = []

    def apply(self, pattern, rgb, state):
        self.written.append((pattern, rgb, state))
        return True

    def off(self):
        self.written.append("off")
        return True


class LampTests(unittest.TestCase):
    def test_the_single_led_stays_lit_while_muted_and_found_however_dim_it_is_set(self):
        for brightness in (1.0, 0.01, 0.0):
            lamp = lamps.PwmLamp(Device(), brightness=brightness)
            seen = []
            for step in range(100):
                lamp.show(indicator.MUTED_FIND, step / 100.0, pulse=False, color=(0, 255, 0))
                seen.append(lamp.device.value)
            self.assertGreater(min(seen), 0.0, brightness)
            self.assertGreater(len(set(seen)), 1 if brightness == 1.0 else 0)

    def test_the_bonnets_led_dips_red_and_never_goes_dark(self):
        for brightness in (1.0, 0.0):
            driver = Driver()
            lamp = lamps.RgbLamp(driver, brightness=brightness)
            for step in range(100):
                self.assertTrue(lamp.show(indicator.MUTED_FIND, step / 100.0, pulse=True, color=(0, 255, 0)))
            self.assertTrue(all(rgb[0] > 0 and rgb[1:] == (0, 0) for _, rgb, _ in driver.written))
            self.assertLessEqual(len(driver.written), 5, "written on a change, not on every look")

    def test_the_bonnets_led_for_find_test_and_hit(self):
        driver = Driver()
        lamp = lamps.RgbLamp(driver)
        for mode in (indicator.FIND, indicator.TESTING, indicator.HIT):
            lamp.show(mode, 0.0, pulse=False, color=(0, 255, 0))
        find, test, hit = driver.written
        self.assertEqual(find, (lamps.ktd202x.blink(400), (255, 255, 255), lamps.ktd202x.PATTERN))
        self.assertEqual((test[0], len(set(test[1]))), (lamps.ktd202x.breathe(1200), 1))
        self.assertEqual(hit[1:], (indicator.HIT_RGB, lamps.ktd202x.ON))

    def test_the_multicolor_led(self):
        with tempfile.TemporaryDirectory() as tmp:
            led = Path(tmp)
            (led / "multi_index").write_text("red green blue\n")
            (led / "max_brightness").write_text("255\n")
            for name in ("multi_intensity", "brightness"):
                (led / name).write_text("0")
            lamp = lamps.MulticolorLamp(tmp)

            def shown():
                return (led / "multi_intensity").read_text(), int((led / "brightness").read_text())

            lamp.show(indicator.FIND, 0.05, pulse=False, color=(0, 255, 0))
            self.assertEqual(shown(), ("255 255 255", 255))
            lamp.show(indicator.FIND, 0.25, pulse=False, color=(0, 255, 0))
            self.assertEqual(shown()[1], 0)
            lamp.show(indicator.HIT, 0.0, pulse=False, color=(0, 255, 0))
            self.assertEqual(shown(), ("26 199 255", 255))
            dim = lamps.MulticolorLamp(tmp, brightness=0.0)
            for step in range(100):
                dim.show(indicator.MUTED_FIND, step / 100.0, pulse=False, color=(0, 255, 0))
                self.assertGreater(shown()[1], 0)


class ServiceTests(unittest.TestCase):
    def service(self, mute=None, **aiy):
        cfg, _ = config.validate({"aiy": aiy})
        self.actions, self.lamp, self.now = FakeActions(), Lamp(), [0.0]
        service = lamps.IndicatorService(cfg.aiy, self.lamp, Path("/nowhere/s"), Path("/nowhere/c"),
                                         actions=self.actions, button_action="action", mute=mute)
        service._mono = lambda: self.now[0]
        return service

    def look(self, service, at, **extra):
        self.now[0] = at
        service.tick(snap(**extra), at)
        return self.lamp.modes[-1]

    def test_no_passing_signal_draws_over_them(self):
        for key, mode in (({"find": FIND}, indicator.FIND), ({"wake_try": TEST}, indicator.TESTING)):
            service = self.service()
            self.look(service, 0.0)
            changed = dict(key, errors=3, volume={"level": 90, "muted": False, "percent": 90})
            self.assertEqual(self.look(service, 1.0, **changed), mode)

    def test_the_lamp_goes_back_to_rest_when_the_time_is_up(self):
        service = self.service()
        self.assertEqual(self.look(service, 0.0, find=FIND), indicator.FIND)
        self.assertEqual(self.look(service, 11.0, find=FIND), indicator.OFF)

    def test_a_press_that_stops_it_does_not_light_the_listening_lamp(self):
        service = self.service()
        self.look(service, 0.0, find=FIND)
        service.press()
        self.assertEqual(self.actions.calls, ["press"])               # the satellite is told as usual
        self.assertEqual(self.look(service, 0.1), indicator.OFF)
        service.press()                                               # an ordinary press still does
        self.assertEqual(self.look(service, 0.2), indicator.LISTEN)

    def test_a_muted_lamp_that_is_found_is_still_on_show_as_muted(self):
        mute = FakeMute()
        mute.muted = mute.off = True
        drawn = []
        mute.drawn = drawn.append
        service = self.service(mute=mute)
        self.assertEqual(self.look(service, 0.0, find=FIND), indicator.MUTED_FIND)
        self.assertEqual(drawn, [True])

    def test_without_a_button_that_mutes_a_dashboard_mute_dips_too(self):
        service = self.service()
        self.assertEqual(self.look(service, 0.0, find=FIND, mic={"muted": True, "remote": True}),
                         indicator.MUTED_FIND)


class ShowsTests(unittest.TestCase):
    def test_the_file_is_readable_by_anybody_whatever_the_umask(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "run", "shows.json")
            old = os.umask(0o077)
            try:
                self.assertTrue(files.write_shows(path))
            finally:
                os.umask(old)
            self.assertEqual(json.loads(Path(path).read_text()),
                             {"v": 1, "shows": ["find", "wake_try", "mic_unmute"], "mute": False})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            files.remove_shows(path)
            files.remove_shows(path)
            self.assertFalse(os.path.exists(path))

    def test_a_folder_that_cannot_be_written_is_said_and_nothing_else(self):
        with tempfile.NamedTemporaryFile() as not_a_folder:
            with self.assertLogs("thalovant.devices.files", level="WARNING"):
                self.assertFalse(files.write_shows(not_a_folder.name + "/shows.json"))

    def test_a_lamp_says_it_only_while_its_loop_runs_with_the_lamp_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shows.json"
            cfg, _ = config.validate({"aiy": {}})
            lamp = Lamp()
            lamp.close = lambda: None
            service = lamps.IndicatorService(cfg.aiy, lamp, Path("/nowhere/s"), Path("/nowhere/c"),
                                             actions=FakeActions())
            service.shows = path
            seen = []
            self.assertFalse(path.exists())
            with mock.patch.object(lamps, "run_loop", lambda *a, **k: seen.append(path.exists())), \
                    mock.patch.object(lamps.Stopper, "install", lambda self: None):
                service.run()
            self.assertEqual((seen, path.exists()), ([True], False))

    def test_each_daemon_has_a_folder_of_its_own(self):
        self.assertEqual((aiy_daemon.SHOWS_PATH, led_daemon.SHOWS_PATH),
                         ("/run/thalovant-aiy/shows.json", "/run/thalovant-led/shows.json"))
        units = Path(__file__).resolve().parents[1] / "debian"
        for unit, folders in (("aiy", "thalovant-aiy"), ("led", "thalovant-led"),
                              ("mark1", "thalovant-devices thalovant-mark1")):
            text = (units / ("thalovant-devices.thalovant-%s.service" % unit)).read_text()
            self.assertIn("\nRuntimeDirectory=%s\n" % folders, text)

    def test_the_faceplate_says_it_only_once_it_is_drawn_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shows.json"
            cfg, _ = config.validate({"mark1": {}})
            mute = FakeMute()
            service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                                   level_path=Path(tmp) / "level", mute=mute, shows_path=str(path))
            self.addCleanup(service.actions.close)
            service.director.weather._ask = lambda *a, **k: None
            service.director.schedule.fetch = lambda *a, **k: None
            service.tick(snap(), 0.0)                                 # no faceplate yet
            self.assertEqual(json.loads(path.read_text())["shows"], [])
            service.link._connected.set()
            service.director._ready_at = 0.0
            service.tick(snap(), 1.0)
            self.assertTrue(path.exists())
            service.link._connected.clear()                           # unplugged
            service.director._ready_at = None
            service.tick(snap(), 2.0)
            self.assertEqual(json.loads(path.read_text())["shows"], [])


@needs_firmware
class FaceTests(unittest.TestCase):
    def bench(self, **mark1):
        b = Bench(mark1=mark1 or None)
        b.advance(2.5, b.snap("listening"))
        return b

    def said(self, b):
        return [line for line in b.link.sent if line.startswith("mouth.text=")]

    def test_find_blinks_white_and_says_here(self):
        b = self.bench()
        b.advance(0.05, b.snap(find=FIND))
        self.assertEqual((b.director._eyes.color, b.director._eyes.mode), (d.WHITE, "notify"))
        self.assertEqual(self.said(b)[-1], "mouth.text=HERE")
        seen = set()
        snap_ = b.snap(find=FIND)
        for _ in range(20):
            b.advance(0.05, snap_)
            seen.add(frozenset(b.eye_colours()))
        self.assertIn(frozenset({pack(d.WHITE)}), seen)
        self.assertIn(frozenset({0}), seen)
        b.advance(11.0, b.snap(find=FIND))                            # its own timer, the key still there
        self.assertEqual(b.director._eyes.color, d.BRAND)

    def test_a_test_has_white_eyes_and_a_hit_smiles_in_cyan(self):
        b = self.bench()
        b.advance(1.0, b.snap(wake_try=TEST))
        self.assertEqual((b.director._eyes.color, b.director._mouth), (d.WHITE, ("word", "TEST")))
        b.advance(0.3, b.snap(wake_try=dict(TEST, hits=1)))
        self.assertEqual((b.director._eyes.color, b.director._mouth), (d.CYAN, ("smile",)))
        b.advance(0.8, b.snap(wake_try=dict(TEST, hits=1)))
        self.assertEqual((b.director._eyes.color, b.director._mouth), (d.WHITE, ("word", "TEST")))
        b.advance(1.0, b.snap())
        self.assertEqual(b.director._eyes.color, d.BRAND)

    def test_muted_and_found_the_eyes_stay_red_and_never_go_dark_and_the_face_still_says_muted(self):
        b = self.bench()
        b.director.mic_muted = True
        b.advance(1.0, b.snap())
        s = b.snap(find=FIND)
        seen = set()
        for _ in range(40):
            b.advance(0.05, s)
            seen.add(frozenset(b.eye_colours()))
            self.assertTrue(b.director.shows_mute)
            self.assertEqual(b.director._mouth, ("icon", "muted"))
        self.assertEqual(seen, {frozenset({pack(d.MUTED_RED)}), frozenset({pack(d.MUTED_DIM_RED)})})

    def test_a_ringing_alarm_comes_first(self):
        b = self.bench()
        b.advance(1.0, b.snap(find=FIND, alarms=RINGING))
        self.assertEqual(b.director._eyes.color, d.AMBER)
        self.assertNotEqual(b.director._mouth, ("word", "HERE"))

    def test_nothing_is_asked_of_the_satellite_while_a_test_runs(self):
        # A weather question is typed to the satellite, and a typed question ends a test.
        b = Bench(mark1={"mouth": {"idle": "info"}})
        asked = []
        b.director.weather.maybe_ask = lambda now, quiet: asked.append(quiet)
        b.advance(3.0, b.snap())
        self.assertTrue(asked[-1])
        for key in ({"wake_try": TEST}, {"find": FIND}):
            b.advance(0.5, b.snap(**key))
            self.assertFalse(asked[-1], key)

    def test_night_does_not_dim_what_was_asked_for(self):
        b = Bench(local=datetime(2026, 11, 22, 2, 0, 0))
        b.advance(2.5, b.snap())
        dim = b.director._eyes.level
        b.advance(0.5, b.snap(wake_try=TEST))
        self.assertGreater(b.director._eyes.level, dim)

OPENED = {"id": "o1", "seconds": 5}


class OpenedTests(unittest.TestCase):
    def test_read_and_timed(self):
        self.assertEqual(snap(mic_opened=OPENED).mic_opened, ("o1", 5.0))
        self.assertIsNone(snap().mic_opened)
        self.assertIsNone(snap(alive=False, mic_opened=OPENED).mic_opened)
        asked = indicator.Asked()
        asked.look(snap(mic_opened=OPENED), 0.0)
        self.assertTrue(asked.opened)
        asked.look(snap(mic_opened=OPENED), 5.0)
        self.assertFalse(asked.opened)

    def test_before_all_but_an_alarm_and_the_mutes_lights(self):
        def mode(extras=True, alarms=None, **muted):
            extra = dict(mic_opened=OPENED, find=FIND, wake_try=TEST)
            if alarms:
                extra["alarms"] = alarms
            asked = indicator.Asked()
            asked.look(snap(**extra), 0.0)
            return indicator.mode_for(snap(**extra), wakeword_only=False, extras=extras, asked=asked, **muted)

        self.assertEqual(mode(), indicator.OPENED)
        self.assertEqual(mode(extras=False), indicator.OPENED)
        self.assertEqual(mode(alarms=RINGING), indicator.ALARM)
        self.assertEqual(mode(mic_open=True), indicator.MIC_OPEN)
        self.assertEqual(mode(muted=True), indicator.MUTED_FIND)

    def test_the_patterns(self):
        lit = [indicator.brightness(indicator.OPENED, ms / 1000.0, pulse=False) for ms in range(50, 1000, 100)]
        self.assertEqual(lit, [1] * 8 + [0] * 2)
        driver = Driver()
        lamp = lamps.RgbLamp(driver)
        for step in range(100):
            lamp.show(indicator.OPENED, step / 50.0, pulse=False, color=(0, 255, 0))
        self.assertEqual([rgb for _, rgb, _ in driver.written],
                         [(255, 255, 255), (255, 0, 0), (255, 255, 255), (255, 0, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            led = Path(tmp)
            (led / "multi_index").write_text("red green blue\n")
            (led / "max_brightness").write_text("255\n")
            for name in ("multi_intensity", "brightness"):
                (led / name).write_text("0")
            lamp = lamps.MulticolorLamp(tmp)
            for at, colour in ((0.1, "255 255 255"), (0.6, "255 0 0"), (0.9, "255 0 0")):
                lamp.show(indicator.OPENED, at, pulse=False, color=(0, 255, 0))
                self.assertEqual(((led / "multi_intensity").read_text(), (led / "brightness").read_text()),
                                 (colour, "255"))

    def test_the_file_says_when_the_boards_mute_is_wanted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shows.json"
            cfg, _ = config.validate({"aiy": {}})
            mute = FakeMute()
            service = lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"),
                                             actions=FakeActions(), mute=mute)
            service.shows = path
            service._say_shows()
            for wanted in (True, False):
                mute.muted = wanted
                service.tick(snap(), 1.0)
                self.assertIs(json.loads(path.read_text())["mute"], wanted)


@needs_firmware
class OpenedFaceTests(unittest.TestCase):
    def test_white_and_red_eyes_and_mic_on(self):
        b = Bench()
        b.advance(2.5, b.snap())
        s = b.snap(mic_opened=OPENED)
        seen = set()
        for _ in range(30):
            b.advance(0.05, s)
            seen.add(frozenset(b.eye_colours()))
        self.assertEqual(b.director._mouth, ("word", "MIC ON"))
        self.assertIn(frozenset({pack(d.WHITE)}), seen)
        self.assertIn(frozenset({pack(d.MUTED_RED)}), seen)
        b.advance(6.0, s)
        self.assertEqual(b.director._eyes.color, d.BRAND)



CHIMING = {"id": "c1", "seconds": 5}


def chiming_snap(on=True, **extra):
    extra["mic"] = {"muted": True, "remote": True, "id": "m1"}
    if on:
        extra["mic_opening"] = CHIMING
    return snap(**extra)


class ChimingTests(Base):
    """While the dashboard's unmute chimes, a hand at the board means "no"."""

    def board(self):
        self.pw.load("open")
        self.actions = FakeActions()
        self.mute = self.make()
        self.lifts = []
        self.mute.lift = lambda done, ident, still: self.lifts.append(ident)
        cfg, _ = config.validate({"aiy": {}})
        service = lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"),
                                         actions=self.actions, button_action="action", mute=self.mute)
        service._mono = lambda: self.now[0]
        return service

    def look(self, service, seconds, chime):
        for _ in range(max(1, int(seconds / 0.5))):
            self.mute._next = 0.0
            self.again(self.mute, 0.5)
            service.tick(chiming_snap(chime), self.now[0])

    def hold(self, service, chime_for, for_=3.0):
        service.button_down()
        if chime_for:
            self.look(service, chime_for, True)
        self.look(service, for_ - chime_for, False)
        service.button_held()
        service.button_up()

    def test_a_button_pressed_while_it_chimes_stops_it_at_once(self):
        service = self.board()
        self.look(service, 3.0, False)                      # muted from the dashboard, on show
        self.look(service, 0.5, True)
        service.button_down()
        self.assertEqual(self.actions.calls, ["stop"])

    def test_a_hold_that_meets_the_chime_mutes_and_lifts_nothing(self):
        service = self.board()
        self.look(service, 3.0, False)
        self.look(service, 0.5, True)
        self.hold(service, 1.0)
        self.assertEqual((self.lifts, self.mute.muted), ([], True))
        self.assertTrue(self.pw.all_silent())

    def test_a_hold_begun_just_before_the_chime_too(self):
        service = self.board()
        self.look(service, 3.0, False)
        service.button_down()
        self.look(service, 1.0, False)
        self.look(service, 1.0, True)
        self.look(service, 1.0, False)
        service.button_held()
        self.assertEqual((self.lifts, self.mute.muted), ([], True))

    def test_a_hold_long_after_a_chime_is_an_ordinary_hold(self):
        service = self.board()
        self.look(service, 3.0, False)
        self.look(service, 0.5, True)
        self.look(service, 5.0, False)
        self.hold(service, 0.0)
        self.assertEqual((self.lifts, self.mute.muted), (["m1"], False))

    def test_a_state_file_says_when_it_chimes(self):
        self.assertEqual(chiming_snap().mic_opening, ("c1", 5.0))
        self.assertIsNone(snap().mic_opening)


class ReportingTests(Base):
    """`shows.json` is the satellite's word on the board's mute: rewritten every few seconds, and never gone while
    the daemon runs."""

    def test_a_lamp_rewrites_it_every_few_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shows.json"
            cfg, _ = config.validate({"aiy": {}})
            service = lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"),
                                             actions=FakeActions(), mute=FakeMute())
            service.shows = path
            service.tick(snap(), 100.0)
            writes = []
            with mock.patch.object(lamps, "write_shows", lambda *a, **k: writes.append(k) or True):
                for at in (101.0, 104.0, 105.5, 108.0, 110.6):
                    service.tick(snap(), at)
            self.assertEqual(len(writes), 2)

    def test_the_faceplate_gone_the_mute_is_still_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shows.json"
            cfg, _ = config.validate({"mark1": {}})
            mute = FakeMute()
            service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                                   level_path=Path(tmp) / "level", mute=mute, shows_path=str(path))
            self.addCleanup(service.actions.close)
            service.director.weather._ask = lambda *a, **k: None
            service.director.schedule.fetch = lambda *a, **k: None

            def said():
                return json.loads(path.read_text())

            service.tick(snap(), 0.0)                              # no faceplate yet
            self.assertEqual((said()["shows"], said()["mute"]), ([], False))
            service.link._connected.set()
            service.director._ready_at = 0.0
            service.tick(snap(), 1.0)
            self.assertIn("mic_unmute", said()["shows"])
            service.link._connected.clear()                        # unplugged, and the knob's mute wanted
            service.director._ready_at = None
            mute.muted = True
            service.tick(snap(), 2.0)
            self.assertEqual((said()["shows"], said()["mute"]), ([], True))
            os.utime(path, (0, 0))
            service.tick(snap(), 8.0)                              # said again though nothing changed
            self.assertGreater(path.stat().st_mtime, 1000)


if __name__ == "__main__":
    unittest.main()
