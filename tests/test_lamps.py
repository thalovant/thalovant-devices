import json
import tempfile
import unittest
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

    def test_a_satellite_that_is_starting_is_not_an_outage(self):
        # The hub is not connected while the models load.
        self.assertEqual(self.mode(snap("starting", hub={"connected": False})), indicator.OFF)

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
        lamp.show(indicator.LISTEN, 0.0, pulse=False, color=(0, 255, 0))
        lamp._write = real
        lamp.show(indicator.LISTEN, 0.1, pulse=False, color=(0, 255, 0))
        self.assertEqual(self.read("multi_intensity"), "0 255 0")

    def test_the_aiy_daemon_picks_it_up_when_there_is_no_old_driver(self):
        cfg, _ = config.validate({"aiy": {"sysfs": "/nonexistent/ktd", "multicolor": str(self.dir), "button": "none"}})
        service = aiy_daemon.build(cfg.aiy, Path("/x"), Path("/y"))
        self.assertIsInstance(service.lamp, lamps.MulticolorLamp)
        service.actions.close()
