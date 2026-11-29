# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests.harness import doc
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.aiy import daemon as aiy_daemon
from thalovant_devices.aiy import ktd202x
from thalovant_devices.led import daemon as led_daemon


def snap(state_name="listening", alive=True, **extra):
    return state.parse(doc(state_name, **extra), alive=alive)


RINGING = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}


class ModeTests(unittest.TestCase):
    def mode(self, s, wakeword_only=False, extras=True):
        return indicator.mode_for(s, wakeword_only=wakeword_only, extras=extras)

    def test_on_from_the_wake_word_to_the_end_of_the_turn(self):
        self.assertEqual(self.mode(snap("listening")), indicator.OFF)
        for name, mode in (("hearing", indicator.LISTEN), ("thinking", indicator.THINK), ("speaking", indicator.SPEAK)):
            self.assertEqual(self.mode(snap(name)), mode, name)
        self.assertEqual(self.mode(snap("listening")), indicator.OFF)

    def test_wakeword_only_means_only_while_listening_and_does_turn_off(self):
        # (The OVOS plugin's wakeword_only=true never turned the lamp off.)
        self.assertEqual(self.mode(snap("hearing"), wakeword_only=True), indicator.LISTEN)
        self.assertEqual(self.mode(snap("thinking"), wakeword_only=True), indicator.OFF)
        self.assertEqual(self.mode(snap("speaking"), wakeword_only=True), indicator.OFF)
        self.assertEqual(self.mode(snap("listening"), wakeword_only=True), indicator.OFF)

    def test_extras(self):
        self.assertEqual(self.mode(snap(alarms=RINGING)), indicator.ALARM)
        self.assertEqual(self.mode(snap("speaking", alarms=RINGING)), indicator.ALARM)
        paused = json.loads(json.dumps(RINGING))
        paused["paused"] = True
        self.assertEqual(self.mode(snap("hearing", alarms=paused)), indicator.LISTEN)
        self.assertEqual(self.mode(snap(hub={"connected": False})), indicator.OFFLINE)
        self.assertEqual(self.mode(snap("down", alive=False)), indicator.OFFLINE)
        self.assertEqual(self.mode(snap(notifications={"count": 1, "unread": 1, "items": []})), indicator.NOTIFY)

    def test_a_satellite_that_is_starting_breathes_and_is_not_an_outage(self):
        # The hub is not connected while the models load.
        self.assertEqual(self.mode(snap("starting", hub={"connected": False})), indicator.STARTING)
        self.assertEqual(self.mode(snap("starting", hub={"connected": False}), extras=False), indicator.OFF)

    def test_an_alarm_a_dead_satellite_was_ringing_is_not_ringing(self):
        self.assertEqual(self.mode(snap("speaking", alive=False, alarms=RINGING)), indicator.OFFLINE)

    def test_without_extras_it_does_only_what_the_ovos_plugins_did(self):
        for s in (snap(alarms=RINGING), snap(hub={"connected": False}), snap("down", alive=False),
                  snap(notifications={"count": 1, "unread": 1, "items": []})):
            self.assertEqual(self.mode(s, extras=False), indicator.OFF)
        self.assertEqual(self.mode(snap("hearing"), extras=False), indicator.LISTEN)


class BrightnessTests(unittest.TestCase):
    def test_listening_is_steady_and_full(self):
        for pulse in (True, False):
            self.assertEqual({indicator.brightness(indicator.LISTEN, t / 10.0, pulse=pulse) for t in range(60)}, {1.0})

    def test_thinking_and_speaking_start_full_never_go_dark_and_differ_in_speed(self):
        for mode, period, low in ((indicator.THINK, indicator.THINK_SECONDS, indicator.THINK_LOW),
                                  (indicator.SPEAK, indicator.SPEAK_SECONDS, indicator.SPEAK_LOW)):
            self.assertEqual(indicator.brightness(mode, 0.0, pulse=True), 1.0, mode)
            self.assertAlmostEqual(indicator.brightness(mode, period / 2.0, pulse=True), low, msg=mode)
            self.assertAlmostEqual(indicator.brightness(mode, period, pulse=True), 1.0, msg=mode)
            values = [indicator.brightness(mode, t / 100.0, pulse=True) for t in range(0, 500)]
            self.assertTrue(all(low - 1e-9 <= v <= 1.0 for v in values), mode)
            self.assertEqual(indicator.brightness(mode, 12.3, pulse=False), 1.0)
        self.assertLess(indicator.THINK_SECONDS * 2, indicator.SPEAK_SECONDS)

    def test_the_fade_out_runs_once_and_only_when_it_pulses(self):
        half = indicator.FADE_SECONDS / 2.0
        self.assertAlmostEqual(indicator.brightness(indicator.OFF, half, pulse=True, fade_from=0.8), 0.4)
        self.assertEqual(indicator.brightness(indicator.OFF, indicator.FADE_SECONDS, pulse=True, fade_from=0.8), 0.0)
        self.assertEqual(indicator.brightness(indicator.OFF, 0.0, pulse=False, fade_from=1.0), 0.0)
        self.assertEqual(indicator.brightness(indicator.OFF, 5.0, pulse=True), 0.0)
        self.assertEqual(indicator.brightness(indicator.OFF, 0.0, pulse=True), 0.0)

    def test_duty_is_gamma_corrected_and_bounded(self):
        self.assertEqual((indicator.duty(0.0), indicator.duty(1.0), indicator.duty(-1), indicator.duty(2)), (0.0, 1.0, 0.0, 1.0))
        self.assertAlmostEqual(indicator.duty(0.5), 0.5 ** indicator.GAMMA)
        # The dimmest point of a turn is still plainly lit on an 8-bit or 192-step LED.
        self.assertGreater(indicator.duty(indicator.THINK_LOW) * 192, 5)

    def test_alarm_blinks_and_offline_flashes_twice_in_eight_seconds(self):
        alarm = {indicator.brightness(indicator.ALARM, t / 10.0, pulse=True) for t in range(40)}
        self.assertEqual(alarm, {0.0, 1.0})
        times = [t / 100.0 for t in range(0, 800)]
        lit = [indicator.brightness(indicator.OFFLINE, t, pulse=True) > 0 for t in times]
        edges = sum(1 for a, b in zip([False] + lit, lit) if b and not a)
        self.assertEqual(edges, 2)

    def test_a_waiting_notification_blinks_and_starts_lit(self):
        half = indicator.NOTIFY_HALF_PERIOD
        for pulse in (True, False):                       # `pulse` is about a turn: a notification blinks either way
            seen = [indicator.brightness(indicator.NOTIFY, (n + 0.5) * half, pulse=pulse) for n in range(6)]
            self.assertEqual(seen, [indicator.NOTIFY_BRIGHTNESS, 0.0] * 3)
        self.assertGreater(half, indicator.ALARM_HALF_PERIOD)     # not to be taken for a ringing alarm

    def test_the_bonnets_own_driver_blinks_a_notification_in_yellow(self):
        written = []

        class Driver:
            def apply(self, pattern, rgb, state):
                written.append((pattern, rgb, state))
                return True

        lamps.RgbLamp(Driver()).show(indicator.NOTIFY, 0.0, pulse=True, color=(0, 255, 0))
        pattern, rgb, state = written[0]
        self.assertEqual((pattern, state), (ktd202x.blink(1200), ktd202x.PATTERN))
        self.assertTrue(rgb[0] > rgb[1] > rgb[2])


class FakeDevice:
    def __init__(self):
        self.value = 0
        self.closed = False
        self.writes = 0

    def close(self):
        self.closed = True


class FakeActions:
    def __init__(self):
        self.calls = []

    def press(self): self.calls.append("press")
    def listen(self): self.calls.append("listen")
    def stop(self): self.calls.append("stop")
    def close(self): pass


class ServiceTests(unittest.TestCase):
    def service(self, aiy=None, led=None, button="action", rgb=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg, _ = config.validate({"led": led or {}, "aiy": aiy or {}})
        section = cfg.aiy if rgb or aiy is not None else cfg.led
        self.device = FakeDevice()
        lamp = lamps.PwmLamp(self.device, brightness=section.brightness)
        self.actions = FakeActions()
        svc = lamps.IndicatorService(section, lamp, Path(self.tmp.name) / "s.json", Path(self.tmp.name) / "c.json",
                                     actions=self.actions, button_action=button)
        return svc

    def test_the_lamp_follows_the_turn(self):
        svc = self.service(led={"pulse": False})
        svc.tick(snap("listening"), 1.0)
        self.assertEqual(self.device.value, 0)
        svc.tick(snap("hearing"), 1.1)
        self.assertEqual(self.device.value, 1.0)
        svc.tick(snap("speaking"), 1.2)
        self.assertEqual(self.device.value, 1.0)
        svc.tick(snap("listening"), 1.3)
        self.assertEqual(self.device.value, 0)

    def test_a_pattern_starts_with_its_state_whatever_the_clock_says(self):
        svc = self.service(led={})
        for now, name in ((1000.37, "hearing"), (1001.91, "thinking"), (1003.13, "speaking")):
            svc.tick(snap(name), now)
            self.assertEqual(self.device.value, 1.0, name)

    def test_a_turn_fades_out_and_the_loop_slows_down_afterwards(self):
        svc = self.service(led={})
        self.assertEqual(svc.interval(), svc.DARK_INTERVAL)
        svc.tick(snap("hearing"), 10.0)
        self.assertEqual(svc.interval(), svc.LIT_INTERVAL)
        svc.tick(snap("listening"), 11.0)
        self.assertEqual(self.device.value, 1.0)                    # from where it was
        seen = []
        for step in range(1, 5):
            svc.tick(snap("listening"), 11.0 + step * indicator.FADE_SECONDS / 4.0 + 1e-6)
            seen.append(self.device.value)
        self.assertEqual(seen, sorted(seen, reverse=True))
        self.assertEqual(seen[-1], 0)
        self.assertEqual(svc.interval(), svc.DARK_INTERVAL)

    def test_the_end_of_an_alarm_does_not_fade(self):
        svc = self.service(led={})
        svc.tick(snap(alarms=RINGING), 1.0)
        self.assertEqual(self.device.value, 1.0)
        svc.tick(snap("listening"), 1.05)
        self.assertEqual(self.device.value, 0)

    def test_brightness_is_scaled(self):
        svc = self.service(led={"pulse": False, "brightness": 0.25})
        svc.tick(snap("hearing"), 1.0)
        self.assertEqual(self.device.value, 0.25)

    def test_a_press_lights_the_lamp_at_once_and_asks_the_satellite(self):
        svc = self.service(aiy={}, button="listen")
        svc.press()
        self.assertEqual(self.actions.calls, ["listen"])
        svc.tick(snap("listening"), svc._mono() + 0.1)
        self.assertEqual(svc.mode, indicator.LISTEN)                # before the satellite has answered
        svc.tick(snap("listening"), svc._mono() + 5.0)
        self.assertEqual(svc.mode, indicator.OFF)                   # and not for ever if it never does

    def test_a_press_that_stops_an_alarm_does_not_light_the_lamp_for_a_turn(self):
        svc = self.service(aiy={}, button="action")
        svc.tick(snap(alarms=RINGING), 1.0)
        self.assertEqual(svc.mode, indicator.ALARM)
        svc.press()
        svc.tick(snap("listening"), svc._mono() + 0.1)
        self.assertEqual(svc.mode, indicator.OFF)

    def test_stop_does_not_light_the_lamp_and_none_does_nothing(self):
        svc = self.service(aiy={}, button="stop")
        svc.press()
        self.assertEqual(self.actions.calls, ["stop"])
        svc.tick(snap("listening"), svc._mono() + 0.1)
        self.assertEqual(svc.mode, indicator.OFF)
        svc = self.service(aiy={}, button="none")
        svc.press()
        self.assertEqual(self.actions.calls, [])

    def test_the_lamp_is_dark_when_the_service_stops(self):
        svc = self.service(led={"pulse": False})
        svc.tick(snap("hearing"), 1.0)
        svc.lamp.show(indicator.OFF, 0.0, pulse=False, color=(0, 0, 0))
        svc.lamp.close()
        self.assertEqual(self.device.value, 0)
        self.assertTrue(self.device.closed)


import contextlib


@contextlib.contextmanager
def _quiet():
    import logging
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(logging.NOTSET)


class KtdTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "registers").write_text("")
        (self.dir / "reset").write_text("")

    def registers(self):
        return (self.dir / "registers").read_text()

    def test_the_register_lines_are_the_aiy_librarys(self):
        # What `aiy.leds` writes for Pattern.breathe(500) with Color.GREEN as a pattern.
        self.assertEqual(ktd202x.breathe(500), "tflash=2;pwm1=77;trise=2;tfall=2;")
        self.assertEqual(ktd202x.blink(500), "tflash=2;pwm1=128;trise=0;tfall=0;")
        self.assertEqual(ktd202x.channels_command((0, 255, 0), ktd202x.PATTERN), "led1=0;ch1_enable=2;led2=255;ch2_enable=2;led3=0;ch3_enable=2;")
        self.assertEqual(ktd202x.channels_command((0, 0, 0), ktd202x.OFF), "led1=0;ch1_enable=0;led2=0;ch2_enable=0;led3=0;ch3_enable=0;")
        self.assertEqual(ktd202x.channels_command((300, -5, 0), ktd202x.ON), "led1=255;ch1_enable=1;led2=0;ch2_enable=1;led3=0;ch3_enable=1;")

    def test_a_repeat_is_not_written_again_and_a_failed_write_is_retried(self):
        driver = ktd202x.Ktd202x(str(self.dir))
        writes = []
        real = driver._write
        driver._write = lambda name, text: (writes.append((name, text)), real(name, text))[1]
        driver.apply(ktd202x.breathe(500), (0, 255, 0), ktd202x.PATTERN)
        self.assertEqual([w[0] for w in writes], ["registers", "registers"])
        self.assertTrue(writes[0][1].startswith("tflash=") and writes[1][1].startswith("led1="))   # pattern first, then channels
        driver.apply(ktd202x.breathe(500), (0, 255, 0), ktd202x.PATTERN)
        self.assertEqual(len(writes), 2)                              # a repeat is not written
        broken = ktd202x.Ktd202x(str(self.dir / "missing"))
        with self.assertLogs("thalovant.devices.aiy.ktd202x", level="WARNING"):
            broken.apply(None, (1, 2, 3), ktd202x.ON)
        with self.assertLogs("thalovant.devices.aiy.ktd202x", level="WARNING"):
            broken.apply(None, (1, 2, 3), ktd202x.ON)                 # not remembered as done: tried again
        self.assertFalse(broken.installed())

    def test_rgb_lamp_modes(self):
        driver = ktd202x.Ktd202x(str(self.dir))
        lamp = lamps.RgbLamp(driver, brightness=1.0)
        lamp.show(indicator.LISTEN, 0.0, pulse=True, color=(0, 255, 0))      # steady, even when it pulses
        self.assertTrue(self.registers().endswith("led1=0;ch1_enable=1;led2=255;ch2_enable=1;led3=0;ch3_enable=1;"))
        lamp.show(indicator.THINK, 0.0, pulse=True, color=(0, 255, 0))
        self.assertTrue(self.registers().endswith("led1=0;ch1_enable=2;led2=70;ch2_enable=2;led3=255;ch3_enable=2;"))
        lamp.show(indicator.SPEAK, 0.0, pulse=False, color=(0, 255, 0))
        self.assertTrue(self.registers().endswith("led1=0;ch1_enable=1;led2=210;ch2_enable=1;led3=190;ch3_enable=1;"))
        lamp.show(indicator.ALARM, 0.0, pulse=True, color=(0, 255, 0))
        self.assertTrue(self.registers().endswith("led1=255;ch1_enable=2;led2=13;ch2_enable=2;led3=13;ch3_enable=2;"))
        lamp.show(indicator.OFF, 0.0, pulse=True, color=(0, 255, 0))
        self.assertTrue(self.registers().endswith("led1=0;ch1_enable=0;led2=0;ch2_enable=0;led3=0;ch3_enable=0;"))
        lamp.close()
        self.assertEqual((self.dir / "reset").read_text(), "1")

    def test_a_write_the_chip_did_not_take_is_tried_again(self):
        driver = ktd202x.Ktd202x(str(self.dir))
        lamp = lamps.RgbLamp(driver)
        real = driver._write
        driver._write = lambda name, text: False                    # an I2C hiccup
        with self.assertLogs(level="WARNING") if False else _quiet():
            lamp.show(indicator.OFF, 0.0, pulse=True, color=(0, 255, 0))
        driver._write = real
        (self.dir / "registers").write_text("lit")
        lamp.show(indicator.OFF, 0.1, pulse=True, color=(0, 255, 0))
        self.assertTrue(self.registers().endswith("led3=0;ch3_enable=0;"))   # the "off" went out on the next pass

    def test_dimmed(self):
        driver = ktd202x.Ktd202x(str(self.dir))
        lamps.RgbLamp(driver, brightness=0.5).show(indicator.LISTEN, 0.0, pulse=False, color=(0, 200, 0))
        self.assertTrue(self.registers().endswith("led2=100;ch2_enable=1;led3=0;ch3_enable=1;"))


class BuildTests(unittest.TestCase):
    def test_aiy_with_the_driver_present_builds_an_rgb_service_and_resets_the_chip(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "registers").write_text("")
            (Path(tmp) / "reset").write_text("")
            cfg, _ = config.validate({"aiy": {"sysfs": tmp, "button": "none"}})
            service = aiy_daemon.build(cfg.aiy, Path(tmp) / "s", Path(tmp) / "c")
            self.assertIsInstance(service.lamp, lamps.RgbLamp)
            self.assertEqual((Path(tmp) / "reset").read_text(), "1")
            service.actions.close()

    def test_aiy_without_the_driver_touches_no_pin_unless_told_it_is_a_voice_hat(self):
        cfg, _ = config.validate({"aiy": {"sysfs": "/nonexistent/ktd"}})
        old, aiy_daemon.DRIVER_WAIT_SECONDS = aiy_daemon.DRIVER_WAIT_SECONDS, 0.0
        try:
            self.assertIsNone(aiy_daemon.build(cfg.aiy, Path("/x"), Path("/y")))   # auto: GPIO 25 is not ours to drive
        finally:
            aiy_daemon.DRIVER_WAIT_SECONDS = old

    def test_led_without_a_pin_does_nothing(self):
        cfg, _ = config.validate({})
        self.assertIsNone(led_daemon.build(cfg.led, Path("/x"), Path("/y")))
        cfg, _ = config.validate({"led": {"enabled": "true"}})
        with self.assertLogs("thalovant.devices.led", level="ERROR"):
            self.assertIsNone(led_daemon.build(cfg.led, Path("/x"), Path("/y")))

    def test_a_pin_that_cannot_be_driven_is_a_failure_not_nothing_to_do(self):
        import sys
        cfg, _ = config.validate({"led": {"gpio": 17}})
        saved = sys.modules.get("gpiozero")
        sys.modules["gpiozero"] = None                       # import fails
        try:
            with self.assertRaises(lamps.DeviceError):
                led_daemon.build(cfg.led, Path("/x"), Path("/y"))
        finally:
            if saved is None:
                sys.modules.pop("gpiozero", None)
            else:
                sys.modules["gpiozero"] = saved

    def test_an_aiy_daemon_waits_for_a_driver_that_loads_late(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = ktd202x.Ktd202x(str(Path(tmp) / "late"))
            clock = [0.0]
            def sleep(s):
                clock[0] += s
                if clock[0] >= 6:
                    (Path(tmp) / "late").mkdir(exist_ok=True)
            self.assertTrue(aiy_daemon.wait_for_driver(driver, 60, sleep=sleep, monotonic=lambda: clock[0]))
            never = ktd202x.Ktd202x(str(Path(tmp) / "never"))
            clock[0] = 0.0
            self.assertFalse(aiy_daemon.wait_for_driver(never, 10, sleep=lambda s: clock.__setitem__(0, clock[0] + s), monotonic=lambda: clock[0]))


class SignalTests(unittest.TestCase):
    """Passing signals of the lamp: a failure, the volume, a timer, the night, one colour into the next."""

    def service(self, *, rgb=True, local=datetime(2026, 11, 26, 14, 0), wall=1000.0, **aiy):
        cfg, problems = config.validate({"aiy": aiy})
        self.assertEqual(problems, [])
        shown = self.shown = []

        class Lamp:
            def show(inner, mode, t, **kw):
                shown.append((mode, kw.get("level"), kw.get("tint")))

        if rgb:
            Lamp.colour_of = lambda inner, mode, color: {indicator.THINK: (0, 0, 200), indicator.LISTEN: (0, 200, 0)}.get(mode, color)
        self.wall = [wall]
        return lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"), actions=FakeActions(),
                                      wall=lambda: self.wall[0], local_time=lambda: local)

    def tick(self, service, now, state_name="listening", **extra):
        service.tick(snap(state_name, **extra), now)
        return self.shown[-1]

    def test_a_failed_request_blinks_and_an_old_count_does_not(self):
        service = self.service()
        self.assertEqual(self.tick(service, 1.0, errors=3)[0], indicator.OFF)
        self.assertEqual(self.tick(service, 2.0, "speaking", errors=4)[0], indicator.ERROR)
        self.assertEqual(self.tick(service, 2.0 + indicator.ERROR_SECONDS + 0.1, "speaking", errors=4)[0], indicator.SPEAK)
        quiet = self.service(extras=False)
        self.tick(quiet, 1.0, errors=0)
        self.assertEqual(self.tick(quiet, 2.0, errors=1)[0], indicator.OFF)

    def test_a_new_volume_is_shown_as_brightness_for_a_moment(self):
        service = self.service()
        volume = lambda percent, muted=False: {"level": percent, "muted": muted, "percent": percent}
        self.assertEqual(self.tick(service, 1.0, volume=volume(20))[0], indicator.OFF)
        mode, level, _ = self.tick(service, 2.0, volume=volume(80))
        self.assertEqual((mode, round(level, 3)), (indicator.VOLUME, round(indicator.volume_brightness(80), 3)))
        self.assertEqual(self.tick(service, 2.1, volume=volume(80, True))[1], indicator.VOLUME_SILENT)
        for percent in (1, 5, 10):                                  # still plain to see at the quiet settings
            self.assertGreater(indicator.duty(indicator.volume_brightness(percent)) * 192, 15, percent)
        self.assertEqual(self.tick(service, 2.1 + indicator.VOLUME_SECONDS + 0.1, volume=volume(80, True))[0],
                         indicator.SOUND_OFF)                       # muted: the lamp goes on saying so
        self.assertEqual(self.tick(service, 9.0, "hearing", volume=volume(30))[0], indicator.LISTEN)

    def test_a_running_timer_blinks_every_five_seconds_then_every_second(self):
        service = self.service(wall=1000.0)
        def at(left, kind="timer", state="scheduled"):
            return {"ringing": None, "paused": False, "next": {"kind": kind, "id": "t", "due": 1000.0 + left, "state": state}}
        self.assertEqual(self.tick(service, 1.0, alarms=at(120.0))[0], indicator.TIMER)
        for kind, left in (("alarm", 60.0), ("timer", 100 * 60.0), ("timer", -1.0)):
            self.assertEqual(self.tick(service, 1.0, alarms=at(left, kind))[0], indicator.OFF, (kind, left))
        lit = [left for left in range(1200, 0, -1) if indicator.timer_brightness(left / 10.0) > 0]
        self.assertTrue(all((v / 10.0) % 5 == 0 or (v / 10.0) % 5 > 4.85 for v in lit if v > 100), lit[:10])
        last = [indicator.timer_brightness(t / 20.0) > 0 for t in range(0, 200)]
        self.assertEqual(sum(1 for a, b in zip([False] + last, last) if b and not a), 11)   # each second, and the end

    def test_a_running_timer_leaves_a_notification_the_lamp_until_its_last_seconds(self):
        note = {"count": 1, "unread": 1, "items": []}
        def timer(left):
            return {"ringing": None, "paused": False, "next": {"kind": "timer", "id": "t", "due": 1000.0 + left, "state": "scheduled"}}
        service = self.service()
        self.assertEqual(self.tick(service, 1.0, notifications=note, alarms=timer(5000.0))[0], indicator.NOTIFY)
        self.assertEqual(self.tick(service, 2.0, notifications=note, alarms=timer(9.0))[0], indicator.TIMER)

    def test_a_turn_fades_out_before_a_running_timer_takes_the_lamp(self):
        timer = {"ringing": None, "paused": False, "next": {"kind": "timer", "id": "t", "due": 1500.0, "state": "scheduled"}}
        service = self.service(rgb=False)
        self.tick(service, 1.0, "speaking", alarms=timer)
        self.assertEqual(self.tick(service, 2.0, alarms=timer)[0], indicator.OFF)
        self.assertEqual(self.tick(service, 2.0 + indicator.FADE_SECONDS / 2, alarms=timer)[0], indicator.OFF)
        self.assertEqual(self.tick(service, 2.0 + indicator.FADE_SECONDS + 0.05, alarms=timer)[0], indicator.TIMER)

    def test_a_new_request_ends_the_last_ones_failure_blink(self):
        service = self.service()
        self.tick(service, 1.0, errors=0)
        self.assertEqual(self.tick(service, 2.0, "speaking", errors=1)[0], indicator.ERROR)
        self.assertEqual(self.tick(service, 2.1, "hearing", errors=1)[0], indicator.LISTEN)
        self.assertEqual(self.tick(service, 2.2, "thinking", errors=1)[0], indicator.THINK)

    def test_a_ring_raising_the_sink_is_not_a_volume_change(self):
        def volume(percent):
            return {"level": percent, "muted": False, "percent": percent}
        service = self.service()
        self.tick(service, 1.0, volume=volume(20))
        self.tick(service, 2.0, volume=volume(60), alarms=RINGING)
        quiet = {"ringing": None, "paused": False, "next": None}
        self.assertEqual(self.tick(service, 2.5, volume=volume(20), alarms=quiet)[0], indicator.OFF)
        self.assertEqual(self.tick(service, 9.0, volume=volume(30), alarms=quiet)[0], indicator.VOLUME)

    def test_a_steady_lamp_and_a_single_led_change_at_once_to_hearing(self):
        for kwargs in ({"pulse": False}, {"extras": False}):
            service = self.service(**kwargs)
            self.tick(service, 1.0)
            self.assertEqual(self.tick(service, 2.0, "hearing")[2], (0, 200, 0), kwargs)          # no white flash
        single = self.service(rgb=False)
        self.tick(single, 1.0, "speaking")
        self.assertIsNone(self.tick(single, 2.0, "hearing")[1])                                   # no ramp: full at once

    def test_the_register_driver_dims_at_night_and_ticks_faster_at_a_timers_end(self):
        written: list = []

        class Driver:
            def apply(self, pattern, rgb, state):
                written.append((pattern, rgb))
                return True

            def off(self):
                return True

        lamp = lamps.RgbLamp(Driver())
        lamp.show(indicator.NOTIFY, 0.0, pulse=True, color=(0, 255, 0))
        lamp.show(indicator.NOTIFY, 0.0, pulse=True, color=(0, 255, 0), dim=0.35)
        self.assertLess(sum(written[-1][1]), sum(written[-2][1]) / 3)
        self.assertGreater(sum(written[-1][1]), 0)
        lamp.show(indicator.TIMER, 0.0, pulse=True, color=(0, 255, 0))
        lamp.show(indicator.TIMER, 0.0, pulse=True, color=(0, 255, 0), urgent=True)
        self.assertEqual(written[-1][0], ktd202x.pattern_command(1000, 0.12))
        self.assertNotEqual(written[-1][0], written[-2][0])
        self.assertGreater(sum(written[-1][1]), sum(written[-2][1]))

    def test_the_register_driver_says_when_the_chip_did_not_take_it(self):
        took = [False]

        class Driver:
            def apply(self, pattern, rgb, state):
                return took[0]

            def off(self):
                return took[0]

        lamp = lamps.RgbLamp(Driver())
        self.assertFalse(lamp.show(indicator.MUTED, 0.0, pulse=True, color=(0, 255, 0)))
        took[0] = True
        self.assertTrue(lamp.show(indicator.MUTED, 0.1, pulse=True, color=(0, 255, 0)))
        self.assertTrue(lamp.show(indicator.MUTED, 0.2, pulse=True, color=(0, 255, 0)))       # as it already is

    def test_the_failure_blinks_three_times_on_the_chips_own_pattern(self):
        self.assertIn("tflash=1;", ktd202x.blink(indicator.ERROR_BLINK * 2000))
        self.assertEqual(indicator.ERROR_BLINK * 2000, 384)                      # exactly what the chip does
        self.assertEqual(indicator.ERROR_SECONDS, 3 * 0.384)

    def test_night_brightness_zero_is_dark(self):
        self.assertEqual(indicator.night_share(indicator.NOTIFY_BRIGHTNESS, 0.0), 0.0)
        self.assertEqual(indicator.night_share(0.05, 0.35), 1.0)

    def test_quiet_signals_are_dimmer_at_night(self):
        note = {"count": 1, "unread": 1, "items": []}
        day = self.service()
        self.tick(day, 1.0, notifications=note)
        self.assertIsNone(self.shown[-1][1])                       # the lamp's own pattern
        night = self.service(local=datetime(2026, 11, 26, 23, 0))
        self.assertAlmostEqual(self.tick(night, 1.0, notifications=note)[1], indicator.NOTIFY_BRIGHTNESS * 0.35)
        # A signal that is dim to begin with keeps enough light to be seen, and never gains any.
        timer = {"ringing": None, "paused": False, "next": {"kind": "timer", "id": "t", "due": 1065.0, "state": "scheduled"}}
        night = self.service(local=datetime(2026, 11, 26, 23, 0))
        ticks = []
        for step in range(400):                                     # eight seconds of the timer
            self.wall[0] = 1000.0 + step * 0.02
            ticks.append(self.tick(night, step * 0.02, alarms=timer)[1])
        self.assertAlmostEqual(max(ticks), indicator.NIGHT_FLOOR)
        self.assertEqual(min(ticks), 0.0)
        self.assertTrue(lamps.in_night(datetime(2026, 11, 26, 5, 59), "22:00", "06:00"))
        self.assertFalse(lamps.in_night(datetime(2026, 11, 26, 6, 0), "22:00", "06:00"))

    def test_the_wake_word_flashes_white_and_a_turns_colours_blend(self):
        service = self.service()
        self.tick(service, 1.0)
        mode, level, tint = self.tick(service, 2.0, "hearing")
        self.assertEqual(tint, indicator.WAKE_RGB)
        self.assertEqual(self.tick(service, 2.0 + indicator.WAKE_FLASH_SECONDS + 0.01, "hearing")[2], (0, 200, 0))
        first = self.tick(service, 3.0, "thinking")[2]
        middle = self.tick(service, 3.0 + indicator.CROSSFADE_SECONDS / 2, "thinking")[2]
        end = self.tick(service, 3.0 + indicator.CROSSFADE_SECONDS + 0.01, "thinking")[2]
        self.assertEqual((first, end), ((0, 200, 0), (0, 0, 200)))
        self.assertTrue(0 < middle[1] < 200 and 0 < middle[2] < 200, middle)
        plain = self.service(rgb=False)
        self.tick(plain, 1.0)
        self.assertEqual(self.tick(plain, 2.0, "hearing"), (indicator.LISTEN, None, None))

    def test_the_new_signals_drive_both_kinds_of_bonnet_lamp(self):
        written = []

        class Driver:
            def apply(self, pattern, rgb, state):
                written.append((pattern, rgb, state))
                return True

            def off(self):
                written.append("off")
                return True

        lamp = lamps.RgbLamp(Driver())
        for mode in (indicator.STARTING, indicator.ERROR, indicator.VOLUME, indicator.TIMER):
            lamp.show(mode, 0.0, pulse=True, color=(0, 255, 0), level=0.5)
        self.assertEqual(len(written), 4)
        self.assertTrue(all(entry != "off" for entry in written))


if __name__ == "__main__":
    unittest.main()


class MulticolorTests(unittest.TestCase):
    """The Voice Bonnet's LED as the mainline KTD2026 driver exposes it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "multi_index").write_text("blue green red\n")        # the order the real board reported
        (self.dir / "max_brightness").write_text("192\n")
        (self.dir / "multi_intensity").write_text("0 0 0\n")
        (self.dir / "brightness").write_text("0\n")

    def read(self, name):
        return (self.dir / name).read_text().strip()

    def test_colours_are_written_in_the_leds_own_channel_order(self):
        lamp = lamps.MulticolorLamp(str(self.dir))
        lamp.show(indicator.LISTEN, 0.0, pulse=False, color=(255, 128, 0))     # red 255, green 128, blue 0
        self.assertEqual(self.read("multi_intensity"), "0 128 255")
        self.assertEqual(self.read("brightness"), "192")

    def test_modes_have_their_own_colours_and_off_is_dark(self):
        lamp = lamps.MulticolorLamp(str(self.dir))
        lamp.show(indicator.ALARM, 0.0, pulse=True, color=(0, 255, 0))
        self.assertEqual(self.read("multi_intensity"), "13 13 255")             # the alarm's red, not the user's green
        lamp.show(indicator.OFF, 1.0, pulse=True, color=(0, 255, 0))
        self.assertEqual(self.read("brightness"), "0")

    def test_a_breath_changes_the_brightness_in_steps_and_is_not_rewritten_when_it_has_not_moved(self):
        lamp = lamps.MulticolorLamp(str(self.dir))
        seen = set()
        for step in range(0, 200):
            lamp.show(indicator.THINK, step / 100.0, pulse=True, color=(0, 255, 0))
            seen.add(self.read("brightness"))
        self.assertGreater(len(seen), 30)
        writes = []
        real = lamp._write
        lamp._write = lambda n, t: (writes.append(n), real(n, t))[1]
        lamp.show(indicator.LISTEN, 1.0, pulse=False, color=(0, 255, 0))
        lamp.show(indicator.LISTEN, 1.1, pulse=False, color=(0, 255, 0))
        self.assertLessEqual(writes.count("brightness"), 1)

    def test_each_part_of_a_turn_has_its_colour_and_the_fade_keeps_it(self):
        lamp = lamps.MulticolorLamp(str(self.dir), thinking_color=(1, 2, 3))
        lamp.show(indicator.LISTEN, 0.0, pulse=True, color=(0, 255, 0))
        self.assertEqual((self.read("multi_intensity"), self.read("brightness")), ("0 255 0", "192"))
        lamp.show(indicator.THINK, 0.0, pulse=True, color=(0, 255, 0))
        self.assertEqual(self.read("multi_intensity"), "3 2 1")                 # blue green red
        self.assertEqual(self.read("brightness"), "192")
        lamp.show(indicator.SPEAK, 0.0, pulse=True, color=(0, 255, 0))
        self.assertEqual(self.read("multi_intensity"), "190 210 0")
        lamp.show(indicator.OFF, indicator.FADE_SECONDS / 2.0, pulse=True, color=(0, 255, 0), fade_from=1.0)
        self.assertEqual(self.read("multi_intensity"), "190 210 0")
        self.assertTrue(0 < int(self.read("brightness")) < 192)
        lamp.show(indicator.OFF, 1.0, pulse=True, color=(0, 255, 0), fade_from=1.0)
        self.assertEqual(self.read("brightness"), "0")

    def test_a_new_colour_at_the_same_brightness_is_still_applied(self):
        # The driver takes a new colour with the next brightness write.
        lamp = lamps.MulticolorLamp(str(self.dir))
        lamp.show(indicator.LISTEN, 0.0, pulse=False, color=(0, 255, 0))
        writes = []
        real = lamp._write
        lamp._write = lambda n, t: (writes.append(n), real(n, t))[1]
        lamp.show(indicator.SPEAK, 0.0, pulse=False, color=(0, 255, 0))
        self.assertEqual(writes, ["multi_intensity", "brightness"])

    def test_a_led_that_is_not_rgb_is_refused_and_a_failed_write_is_retried(self):
        (self.dir / "multi_index").write_text("white\n")
        with self.assertRaises(lamps.DeviceError):
            lamps.MulticolorLamp(str(self.dir))
        (self.dir / "multi_index").write_text("blue green red\n")
        lamp = lamps.MulticolorLamp(str(self.dir))
        real = lamp._write
        lamp._write = lambda n, t: False
        self.assertFalse(lamp.show(indicator.LISTEN, 0.0, pulse=False, color=(0, 255, 0)))
        lamp._write = lambda n, t: n != "multi_intensity" and real(n, t)    # the colour alone refused
        self.assertFalse(lamp.show(indicator.LISTEN, 0.05, pulse=False, color=(0, 255, 0)))
        lamp._write = real
        self.assertTrue(lamp.show(indicator.LISTEN, 0.1, pulse=False, color=(0, 255, 0)))
        self.assertEqual(self.read("multi_intensity"), "0 255 0")

    def test_the_aiy_daemon_picks_it_up_when_there_is_no_old_driver(self):
        cfg, _ = config.validate({"aiy": {"sysfs": "/nonexistent/ktd", "multicolor": str(self.dir), "button": "none"}})
        service = aiy_daemon.build(cfg.aiy, Path("/x"), Path("/y"))
        self.assertIsInstance(service.lamp, lamps.MulticolorLamp)
        service.actions.close()
