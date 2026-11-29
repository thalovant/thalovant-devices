# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.harness import Bench, doc, needs_firmware
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.mute import REASSERT_SECONDS, MicMute

GRAPH = json.dumps([
    {"id": 40, "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.platform-soc_sound.stereo-fallback"}}},
    {"id": 38, "info": {"props": {"media.class": "Audio/Source", "node.name": "aiy_echo_source"}}},
    {"id": 41, "info": {"props": {"media.class": "Audio/Sink", "node.name": "alsa_output.platform-soc_sound.stereo-fallback"}}},
    {"id": 7, "info": None},
])


class Tools:
    def __init__(self):
        self.calls, self.down = [], False

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs.get("env", {}).get("XDG_RUNTIME_DIR")))
        if self.down:
            return subprocess.CompletedProcess(command, 1, "", "no PipeWire")
        return subprocess.CompletedProcess(command, 0, GRAPH if command[0] == "pw-dump" else "", "")

    def mutes(self):
        return [c[2:] for c, _ in self.calls if c[:2] == ["wpctl", "set-mute"]]


class MuteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.keep = Path(tmp.name) / "mute"
        self.tools, self.told, self.now = Tools(), [], [10.0]

    def make(self, uid=1000):
        return MicMute(lambda: uid, self.keep, tell=self.told.append, run=self.tools, clock=lambda: self.now[0])

    def test_only_the_boards_microphones_are_muted_as_their_owner(self):
        mute = self.make()
        self.assertTrue(mute.toggle())
        self.assertEqual(self.tools.mutes(), [["40", "1"]])
        self.assertEqual({runtime for _, runtime in self.tools.calls}, {"/run/user/1000"})
        self.assertEqual((mute.muted, mute.off, self.told, self.keep.exists()), (True, True, [True], True))
        self.assertTrue(mute.toggle())
        self.assertEqual(self.tools.mutes()[-1], ["40", "0"])
        self.assertEqual((mute.muted, mute.off, self.told, self.keep.exists()), (False, False, [True, False], False))

    def test_a_mute_pipewire_refuses_is_not_claimed_and_is_tried_again(self):
        mute = self.make()
        self.tools.down = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.set(True))
        self.assertEqual((mute.muted, mute.off, self.told), (True, False, []))
        self.tools.down = False
        self.now[0] += REASSERT_SECONDS + 0.1
        mute.keep()
        mute._worker.join(2)
        self.assertTrue(mute.off)

    def test_it_outlives_a_restart_and_is_pushed_again(self):
        self.make().set(True)
        again = self.make()
        self.assertTrue(again.muted)
        self.assertFalse(again.off)                               # not until PipeWire has taken it
        again.keep()
        again._worker.join(2)
        self.assertTrue(again.off)
        count = len(self.tools.mutes())
        again.keep()                                              # not at every call
        self.assertEqual(len(self.tools.mutes()), count)
        self.now[0] += REASSERT_SECONDS + 0.1
        again.keep()
        again._worker.join(2)
        self.assertEqual(len(self.tools.mutes()), count + 1)

    def test_nobody_to_ask_means_no(self):
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(self.make(uid=None).set(True))
        self.assertEqual(self.tools.calls, [])


class FakeActions:
    def __init__(self):
        self.calls = []

    def press(self): self.calls.append("press")
    def listen(self): self.calls.append("listen")
    def stop(self): self.calls.append("stop")
    def close(self): pass


class FakeMute:
    def __init__(self):
        self.muted = self.off = False

    def toggle(self):
        self.muted = self.off = not self.muted

    def keep(self):
        pass


class Lamp:
    def __init__(self):
        self.modes = []

    def show(self, mode, t, **kwargs):
        self.modes.append(mode)


class ButtonTests(unittest.TestCase):
    def service(self):
        cfg, _ = config.validate({"aiy": {}})
        self.actions, self.mute, self.lamp = FakeActions(), FakeMute(), Lamp()
        return lamps.IndicatorService(cfg.aiy, self.lamp, Path("/nowhere/s"), Path("/nowhere/c"),
                                      actions=self.actions, button_action="action", mute=self.mute)

    def test_three_seconds_by_default_and_it_can_be_switched_off(self):
        self.assertEqual(config.validate({})[0].aiy.mute_hold_seconds, 3.0)
        self.assertEqual(config.validate({"aiy": {"mute_hold_seconds": 0}})[0].aiy.mute_hold_seconds, 0.0)

    def test_a_short_press_acts_when_let_go_and_a_hold_only_mutes(self):
        service = self.service()
        service.button_down()
        self.assertEqual(self.actions.calls, [])
        service.button_up()
        self.assertEqual((self.actions.calls, self.mute.muted), (["press"], False))
        service.button_down()
        service.button_held()
        service.button_up()
        self.assertEqual((self.actions.calls, self.mute.muted), (["press"], True))

    def test_muted_the_lamp_says_so_and_a_press_starts_no_turn(self):
        service = self.service()
        service.button_down(); service.button_held(); service.button_up()
        service.tick(state.parse(doc("listening"), alive=True), 1.0)
        self.assertEqual(self.lamp.modes[-1], indicator.MUTED)
        service.button_down(); service.button_up()
        self.assertEqual(self.actions.calls, ["stop"])
        service.button_down(); service.button_held(); service.button_up()
        service.tick(state.parse(doc("listening"), alive=True), 2.0)
        self.assertEqual(self.lamp.modes[-1], indicator.OFF)

    def test_solid_through_an_answer_but_a_ringing_alarm_still_shows(self):
        ringing = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                   "next": None, "paused": False}
        self.assertEqual(indicator.mode_for(state.parse(doc("speaking"), alive=True), wakeword_only=False, extras=True, muted=True), indicator.MUTED)
        self.assertEqual(indicator.mode_for(state.parse(doc("listening", alarms=ringing), alive=True), wakeword_only=False, extras=True, muted=True), indicator.ALARM)
        self.assertEqual(indicator.brightness(indicator.MUTED, 3.0, pulse=True), indicator.MUTED_BRIGHTNESS)


@needs_firmware
class Mark1Tests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(mark1={"eyes": {"idle_blink": False}})      # a blink caught halfway has dark LEDs
        self.bench.advance(2.5, self.bench.snap("listening"))

    def test_muted_the_eyes_are_red_and_the_lips_zipped_until_it_ends(self):
        from thalovant_devices.mark1 import director as d, glyphs
        from tests.harness import pack
        b = self.bench
        quiet = b.mouth()
        b.director.mic_muted = True
        b.advance(1.0, b.snap("listening"))
        self.assertIn(pack(d.MUTED_RED), b.eye_colours())
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["muted"]).text())
        b.advance(1.0, b.snap("speaking"))                       # an announcement still moves the mouth
        self.assertNotEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["muted"]).text())
        b.director.mic_muted = False
        b.advance(d.SMILE_SECONDS + 1.0, b.snap("listening"))      # past the smile that closes the answer
        self.assertNotIn(pack(d.MUTED_RED), b.eye_colours())
        self.assertEqual(b.mouth(), quiet)

    def test_a_knob_press_starts_no_turn_while_muted(self):
        from thalovant_devices.mark1 import protocol
        b = self.bench
        b.director.mic_muted = True
        b.advance(0.2, b.snap("listening"))
        b.actions.calls.clear()
        b.director.handle(protocol.BUTTON, protocol.Event(protocol.BUTTON), b.t)
        self.assertEqual(b.actions.calls, [("stop",)])

    def test_a_firmware_that_reports_a_held_knob_is_understood(self):
        from thalovant_devices.mark1 import protocol
        self.assertEqual(protocol.LineParser().parse("mic.mute.toggle").kind, protocol.MUTE)
        self.assertEqual(protocol.LineParser().parse("Command: mic.mute.toggle").kind, protocol.ECHO)


class FollowAudioTests(unittest.TestCase):
    """The lamp moves with the voice while the satellite speaks."""

    def service(self, voice, **aiy):
        cfg, _ = config.validate({"aiy": aiy})
        self.levels = []

        class Lamp:
            def show(inner, mode, t, **kwargs):
                self.levels.append((mode, kwargs.get("level")))

        return lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"), actions=FakeActions(), voice=voice)

    class Voice:
        def __init__(self, value=None, there=True):
            self.value, self.there = value, there

        def level(self):
            return self.value

        def present(self):
            return self.there

    def say(self, service, now):
        service.tick(state.parse(doc("speaking"), alive=True), now)
        return self.levels[-1]

    def test_dim_before_the_sound_bright_with_it_and_falling_gently(self):
        voice = self.Voice()
        service = self.service(voice)
        self.assertEqual(self.say(service, 1.0), (indicator.SPEAK, indicator.VOICE_FLOOR))
        voice.value = 1.0
        self.assertEqual(self.say(service, 1.02)[1], 1.0)
        voice.value = 0.0
        fallen = self.say(service, 1.02 + indicator.VOICE_RELEASE_SECONDS / 2)[1]
        self.assertTrue(indicator.VOICE_FLOOR < fallen < 1.0)
        self.assertEqual(self.say(service, 2.0)[1], indicator.VOICE_FLOOR)

    def test_without_a_timeline_or_when_switched_off_it_breathes_as_before(self):
        self.assertIsNone(self.say(self.service(self.Voice(there=False)), 1.0)[1])
        self.assertIsNone(self.say(self.service(self.Voice(1.0), follow_audio=False), 1.0)[1])
        self.assertIsNone(self.say(self.service(None), 1.0)[1])
        service = self.service(self.Voice())
        self.say(service, 1.0)
        self.assertIsNone(self.say(service, 1.0 + indicator.VOICE_WAIT_SECONDS + 1.0)[1])

    def test_only_speech_is_followed(self):
        service = self.service(self.Voice(1.0))
        service.tick(state.parse(doc("hearing"), alive=True), 1.0)
        self.assertEqual(self.levels[-1], (indicator.LISTEN, None))

    def test_the_timeline_gives_the_loudness_of_this_instant(self):
        from thalovant_devices.mark1.speechsync import SpeechSync
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sync.json"
            frames = [{"at": i * 0.1, "duration": 0.1, "energy": e} for i, e in enumerate([0.6, 0.3, 0.0, 0.6])]
            wall = [100.0]
            sync = SpeechSync(lambda: path, wall=lambda: wall[0])
            self.assertIsNone(sync.level())
            for now, expected in ((99.9, 0.0), (100.02, 1.0), (100.12, 0.5), (100.22, 0.0)):
                wall[0] = now
                path.write_text(json.dumps({"schema": 1, "status": "playing", "anchor": 100.0, "updated": now, "frames": frames}))
                import os
                os.utime(path, (now, now))
                self.assertAlmostEqual(sync.level(), expected, msg=now)


if __name__ == "__main__":
    unittest.main()
