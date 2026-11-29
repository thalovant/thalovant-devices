# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import random
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests.harness import Bench, doc, needs_firmware
from tests.pipewire import DUMMY, RAW, PipeWire, recorded
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.aiy import ktd202x
from thalovant_devices.mark1.daemon import Mark1Service
from thalovant_devices.mute import (COMMAND_TIMEOUT, PUSH_SECONDS, REASSERT_SECONDS, SETTLE_SECONDS, STALE_SECONDS,
                                    MicMute, microphones_in)

VIRTUAL, BY_HAND = "array_source.speech", "array_source.all"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.keep = Path(tmp.name) / "mute"
        self.pw, self.told, self.now, self.slept = PipeWire(), [], [10.0], []

    def make(self, uid=1000):
        return MicMute(lambda: uid, self.keep, tell=self.told.append, run=self.pw, clock=lambda: self.now[0],
                       sleep=self.slept.append)

    def again(self, mute, after=REASSERT_SECONDS + 0.1):
        """One look from the daemon's loop, a while later."""
        self.now[0] += after
        mute.keep()
        if mute._worker is not None:
            mute._worker.join(5)

    def claims(self, mute):
        """What is said, and the truth, after every tool run from here on."""
        seen = []
        self.pw.watch = lambda command: seen.append((command[:2], mute.off, self.pw.all_silent()))
        return seen


class MuteTests(Base):
    def test_only_the_boards_microphones_are_muted_as_their_owner(self):
        mute = self.make()
        self.assertTrue(mute.toggle())
        self.assertEqual(sorted(c[2:] for c in self.pw.writes()), [["51", "1"], ["53", "1"]])   # not the canceller
        self.assertEqual({runtime for _, runtime, _ in self.pw.calls}, {"/run/user/1000"})
        self.assertEqual((mute.muted, mute.off, mute.unsure, self.told, self.keep.exists()),
                         (True, True, False, [True], True))
        self.assertTrue(self.pw.all_silent())
        self.assertTrue(mute.toggle())
        self.assertTrue(self.pw.hears(RAW) and self.pw.hears(DUMMY))
        self.assertEqual((mute.muted, mute.off, mute.unsure, self.told, self.keep.exists()),
                         (False, False, False, [True, False], False))

    def test_a_node_the_card_never_told_is_told_itself(self):
        """The recorded fault: `wpctl get-volume` says [MUTED], the node lets everything through, and `wpctl set-mute 1`
        does nothing."""
        self.keep.write_text("muted\n")
        self.pw.load("lost-mute")
        self.assertTrue(self.pw.hears(RAW))
        self.assertTrue(self.pw.route(self.pw.node(RAW))["mute"])
        mute = self.make()
        seen = self.claims(mute)
        self.again(mute)
        self.assertTrue(self.pw.all_silent())
        self.assertEqual((mute.off, mute.unsure), (True, False))
        self.assertEqual(self.pw.told(), [(51, {"mute": True, "softMute": True})])     # that node, and nothing else
        self.assertEqual([s for s in seen if s[1] and not s[2]], [])                  # never "muted" over an open one
        self.assertEqual(self.pw.opening_writes(), [])

    def test_a_node_that_does_not_take_it_is_never_called_muted(self):
        self.pw.load("lost-mute")
        self.pw.deaf = True
        mute = self.make()
        with self.assertLogs("thalovant.devices.mute", level="ERROR") as said:
            self.assertFalse(mute.set(True))                                          # though every tool succeeded
        self.assertIn("may be open", said.output[0])
        self.assertEqual((mute.muted, mute.off, mute.unsure, self.told), (True, False, True, []))
        self.assertEqual(self.slept, [SETTLE_SECONDS])                                # a second reading, then no more
        self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (False, True))
        self.pw.deaf = False
        self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (True, False))

    def test_both_of_the_nodes_flags_are_needed(self):
        # PipeWire applies `mute` or `softMute` and does not say which: with one set the microphone may be heard.
        for flags in ({"mute": True, "soft": False}, {"mute": False, "soft": True}):
            self.pw = PipeWire("muted")
            self.keep.write_text("muted\n")
            self.pw.tell_node(RAW, **flags)
            self.pw.deaf = True
            mute = self.make()
            self.again(mute)
            self.assertEqual((mute.off, mute.unsure), (False, True), flags)
            self.pw.deaf = False
            self.again(mute)
            self.assertEqual((mute.off, self.pw.hears(RAW)), (True, False), flags)

    def test_a_mute_that_holds_is_only_looked_at(self):
        self.keep.write_text("muted\n")
        self.pw.load("muted")
        mute = self.make()
        for _ in range(3):
            self.again(mute)
        self.assertTrue(mute.off)
        self.assertEqual(self.pw.writes(), [])
        self.assertEqual(len(self.pw.calls), 3)                                       # one `pw-dump` a time

    def test_a_node_muted_while_its_card_is_not_has_the_card_muted_too(self):
        # Else the next start brings it back open.
        self.keep.write_text("muted\n")
        self.pw.load("muted")
        self.pw.route(self.pw.node(RAW))["mute"] = False
        mute = self.make()
        self.again(mute)
        self.assertTrue(self.pw.route(self.pw.node(RAW))["mute"])
        self.assertEqual((mute.off, self.pw.opening_writes()), (True, []))

    def test_new_nodes_after_a_restart_end_the_claim_before_anything_is_done(self):
        mute = self.make()
        mute.set(True)
        self.pw.load("lost-mute")                                                     # WirePlumber started again
        seen = self.claims(mute)
        with self.assertLogs("thalovant.devices.mute", level="WARNING") as said:
            self.again(mute)
        self.assertIn("muting it again", said.output[0])
        # Once the first reading is in (it found the node open), nothing is claimed until a node reads muted again.
        self.assertEqual(seen[1][1:], (False, False))
        self.assertEqual([s for s in seen[1:] if s[1] and not s[2]], [])
        self.assertEqual((mute.off, self.pw.all_silent()), (True, True))

    def test_the_reading_after_wpctl_ends_the_claim_if_it_finds_a_node_open_or_fails(self):
        # Every node reads muted but one card is not, so `wpctl` is run: what is said follows the reading after it.
        for what in ("open", "unreadable"):
            self.pw = PipeWire("muted")
            self.keep.write_text("muted\n")
            self.pw.route(self.pw.node(RAW))["mute"] = False
            mute = self.make()
            seen = []

            def after(command):
                seen.append((command[0], mute.off))
                if command[0] == "wpctl":
                    if what == "open":
                        self.pw.tell_node(RAW, mute=False, soft=False)    # the node was made anew meanwhile
                    else:
                        self.pw.down = True
                elif len(seen) == 3:
                    self.pw.down = False

            self.pw.watch = after
            self.again(mute)
            self.assertEqual([tool for tool, _ in seen[:3]], ["pw-dump", "wpctl", "pw-dump"], what)
            self.assertEqual(seen[1][1], True, what)                      # read muted, and nothing since says otherwise
            self.assertEqual(seen[3][1], False, (what, seen))
            self.assertEqual((mute.off, self.pw.all_silent()), (True, True), what)

    def test_it_outlives_a_restart_of_the_daemon_and_is_claimed_only_once_seen(self):
        self.make().set(True)
        self.pw.load("open")                                       # the board started again, and nothing was restored
        again = self.make()
        self.assertEqual((again.muted, again.off, again.unsure), (True, False, True))
        self.again(again)
        self.assertEqual((again.off, again.unsure, self.pw.all_silent()), (True, False, True))
        count = len(self.pw.calls)
        again.keep()                                               # not at every call
        self.assertEqual(len(self.pw.calls), count)

    def test_without_pipewire_the_microphone_may_be_open(self):
        mute = self.make()
        mute.set(True)
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (False, True))
        self.pw.down = False
        self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (True, False))

    def test_no_microphone_to_read_is_not_a_muted_one(self):
        self.keep.write_text("muted\n")
        self.pw.graph = [i for i in self.pw.graph if i["info"]["props"].get("node.name") not in (RAW, DUMMY)]
        mute = self.make()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.again(mute)
        self.assertEqual((mute.off, mute.unsure, self.pw.writes()), (False, True, []))

    def test_a_node_nothing_has_recorded_from_cannot_be_called_muted(self):
        self.keep.write_text("muted\n")
        self.pw.load("never-run")
        for name in (RAW, DUMMY):
            self.pw.never_ran(name)
        mute = self.make()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (False, True))
        self.assertTrue(self.pw.all_silent())                      # it was told all the same
        for name in (RAW, DUMMY):
            self.pw.run_node(name)                                 # the satellite starts recording
        self.again(mute)
        self.assertEqual((mute.off, mute.unsure), (True, False))

    def test_a_reading_grows_old(self):
        mute = self.make()
        mute.set(True)
        self.now[0] += STALE_SECONDS - 0.1
        self.assertTrue(mute.off)
        self.now[0] += 0.2                                         # nothing has looked since
        self.assertEqual((mute.off, mute.unsure), (False, True))

    def test_nobody_to_ask_means_no(self):
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(self.make(uid=None).set(True))
        self.assertEqual(self.pw.calls, [])

    def test_the_new_mute_is_no_warning_while_it_is_being_made(self):
        mute = self.make()
        warned = []
        self.pw.watch = lambda command: warned.append(mute.unsure)
        mute.set(True)
        self.assertEqual(set(warned), {False})

    def test_the_level_the_node_never_got_goes_with_the_mute(self):
        # Telling a node `softMute` makes it apply its soft volumes: where they are not the card's, the card's go too.
        self.keep.write_text("muted\n")
        self.pw.load("lost-mute")
        saved = self.pw.route(self.pw.node(RAW))
        saved["channelVolumes"], saved["softVolumes"] = [8.0, 8.0], [8.0, 8.0]
        self.again(self.make())
        self.assertEqual(self.pw.told(), [(51, {"channelVolumes": [8.0, 8.0], "channelMap": ["FL", "FR"],
                                                "softVolumes": [8.0, 8.0], "mute": True, "softMute": True})])

    def test_a_microphone_made_by_hand_or_over_bluetooth_is_one_too(self):
        graph = recorded("adapter-open")                           # a node made by hand over a card, a filter over that
        names = {m.name for m in microphones_in(graph)}
        self.assertIn(BY_HAND, names)
        self.assertNotIn(VIRTUAL, names)                           # a virtual source hears what the card's node does
        bluetooth = [{"id": 9, "type": "PipeWire:Interface:Node", "info": {"props": {
            "media.class": "Audio/Source", "node.name": "bluez_input.00_00", "device.api": "bluez5"}}}]
        self.assertEqual([m.name for m in microphones_in(bluetooth)], ["bluez_input.00_00"])
        for junk in (None, {}, [1, {"id": "x"}, {"id": 1, "info": None}, {"id": 2, "info": {"props": []}}]):
            self.assertEqual(microphones_in(junk), [])

    def test_a_node_without_a_route_is_muted_by_both_its_flags(self):
        self.pw.load("adapter-open")
        self.keep.write_text("muted\n")
        mute = self.make()
        self.assertTrue(self.pw.hears(BY_HAND))
        self.again(mute)
        self.assertTrue(mute.off)
        self.assertFalse(self.pw.hears(BY_HAND))
        node = self.pw.node(BY_HAND)["id"]
        self.assertIn((node, {"mute": True, "softMute": True}), self.pw.told())

    def test_a_pipewire_that_hangs_costs_one_push_no_more_than_its_time(self):
        def hung(command, **kwargs):
            self.now[0] += kwargs["timeout"]
            self.assertLessEqual(kwargs["timeout"], COMMAND_TIMEOUT)
            if command[0] == "pw-dump":
                return subprocess.CompletedProcess(command, 0, json.dumps(recorded("open")), "")
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])

        mute = MicMute(lambda: 1000, self.keep, run=hung, clock=lambda: self.now[0], sleep=self.slept.append)
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.set(True))
        self.assertLessEqual(self.now[0] - 10.0, PUSH_SECONDS + 0.01)
        self.assertEqual((mute.off, mute.unsure), (False, True))


class UnmuteTests(Base):
    def muted(self):
        mute = self.make()
        self.assertTrue(mute.set(True))
        self.told.clear()
        return mute

    def test_nothing_is_called_muted_while_it_is_being_undone(self):
        mute = self.muted()
        seen = self.claims(mute)
        self.assertTrue(mute.set(False))
        self.assertEqual({claimed for _, claimed, _ in seen}, {False})

    def test_a_node_muted_behind_an_open_card_is_opened_when_asked(self):
        mute = self.muted()
        self.pw.load("node-only-mute")                             # `wpctl set-mute 0` changes nothing here
        self.assertFalse(self.pw.hears(RAW))
        self.assertTrue(mute.set(False))
        self.assertTrue(self.pw.hears(RAW) and self.pw.hears(DUMMY))
        self.assertEqual(self.told, [False])

    def test_an_unmute_that_does_not_take_is_shown_as_it_is_and_tried_again(self):
        mute = self.muted()
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.set(False))
        self.assertEqual((mute.muted, mute.off, mute.unsure, self.told), (False, True, False, []))  # it is still muted
        self.pw.deaf = self.pw.wpctl_fails = False
        self.again(mute)
        self.assertTrue(self.pw.hears(RAW))
        self.assertEqual((mute.off, mute.unsure), (False, False))
        count = len(self.pw.calls)
        self.again(mute)
        self.assertEqual(len(self.pw.calls), count)                # done: nothing more is looked at

    def test_a_mute_asked_again_cancels_the_unmute(self):
        mute = self.muted()
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.set(False)
            mute.set(True)
        self.pw.down = False
        self.pw.calls.clear()
        self.again(mute)
        self.assertEqual((mute.off, self.pw.opening_writes()), (True, []))

    def test_a_held_button_does_the_opposite_of_what_is_shown(self):
        mute = self.muted()
        self.pw.load("open")
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.again(mute)
        self.assertTrue(mute.unsure)
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.toggle()                                          # "may be open": a hold mutes, it never opens
        self.assertEqual((mute.muted, self.keep.exists()), (True, True))
        self.pw.down = False
        self.assertTrue(mute.toggle())
        self.assertEqual((mute.muted, mute.off), (True, True))     # still the mute: it was not shown as muted yet
        self.assertTrue(mute.toggle())
        self.assertEqual((mute.muted, mute.off), (False, False))


class NeverClaimedOpenTests(Base):
    def test_whatever_happens_muted_is_never_said_of_an_open_microphone(self):
        """Restarts, lost mutes, a PipeWire that is away or takes nothing, holds of the button: at every tool run and
        after every step, `off` implies silence, and while a mute is wanted nothing that opens a node is written."""
        chance = random.Random(11)
        mute = self.make()
        broken = []

        def look(*_):
            if mute.off and not self.pw.all_silent():
                broken.append(("claimed", step, event))

        for step in range(600):
            event = chance.choice(("restart", "lose", "down", "deaf", "heal", "toggle", "look", "look", "look"))
            if event == "restart":
                self.pw.load(chance.choice(("open", "muted", "lost-mute", "node-only-mute")))
                # What changed behind the daemon's back is claimed until its next look: look at once.
                self.again(mute)
            elif event == "lose":
                self.pw.tell_node(chance.choice((RAW, DUMMY)), mute=False, soft=False)
                self.again(mute)
            elif event in ("down", "deaf"):
                setattr(self.pw, event, True)
            elif event == "heal":
                self.pw.down = self.pw.deaf = False
            self.pw.watch = look
            writes = len(self.pw.calls)
            if event == "toggle":
                mute.toggle()
            self.again(mute)
            if mute.muted:
                opened = [c for c in self.pw.opening_writes() if c in [x for x, _, _ in self.pw.calls[writes:]]]
                if opened:
                    broken.append(("opened", step, opened))
            look()
            self.pw.watch = None
            self.pw.calls.clear()
        self.assertEqual(broken[:5], [])


class FakeActions:
    def __init__(self):
        self.calls = []

    def press(self): self.calls.append("press")
    def listen(self): self.calls.append("listen")
    def stop(self): self.calls.append("stop")
    def close(self): pass


class FakeMute:
    def __init__(self):
        self.muted = self.off = self.unsure = False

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


class MayBeOpenLampTests(Base):
    """A mute that is wanted and not seen is shown as a microphone that may be open, never as a muted one."""

    def service(self, lamp=None, **aiy):
        cfg, _ = config.validate({"aiy": aiy})
        self.actions, self.lamp = FakeActions(), lamp or Lamp()
        return lamps.IndicatorService(cfg.aiy, self.lamp, Path("/nowhere/s"), Path("/nowhere/c"), actions=self.actions,
                                      button_action="action", mute=self.make())

    def look(self, service, now, state_name="listening", **extra):
        service.tick(state.parse(doc(state_name, **extra), alive=True), now)
        if service.mute._worker is not None:
            service.mute._worker.join(5)
        self.now[0] += REASSERT_SECONDS + 0.1
        service.tick(state.parse(doc(state_name, **extra), alive=True), now + 0.01)
        service.mute._worker.join(5)

    def test_from_the_start_until_the_mute_is_seen_and_again_when_it_is_lost(self):
        self.keep.write_text("muted\n")
        self.pw.down = True                                        # PipeWire is not up yet
        service = self.service()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(service, 1.0)
        self.assertEqual(self.lamp.modes[-1], indicator.MIC_OPEN)
        self.pw.down = False
        self.look(service, 2.0)
        self.assertEqual(self.lamp.modes[-1], indicator.MUTED)
        self.pw.load("lost-mute")
        self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(service, 3.0)
        self.assertEqual(self.lamp.modes[-1], indicator.MIC_OPEN)

    def test_it_stands_over_the_turn_the_sound_off_and_no_extras_but_not_over_a_ring(self):
        ringing = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                   "next": None, "paused": False}
        quiet = {"level": 0, "muted": True, "percent": 0}
        for extras in (True, False):
            for name, extra in (("hearing", {}), ("speaking", {}), ("listening", {"volume": quiet}),
                                ("down", {}), ("starting", {})):
                self.assertEqual(indicator.mode_for(state.parse(doc(name, **extra), alive=True), wakeword_only=False,
                                                    extras=extras, mic_open=True), indicator.MIC_OPEN, (name, extras))
        self.assertEqual(indicator.mode_for(state.parse(doc("listening", alarms=ringing), alive=True),
                                            wakeword_only=False, extras=True, mic_open=True), indicator.ALARM)
        self.pw.down = True
        self.keep.write_text("muted\n")
        service = self.service(night_brightness=0.0)
        service._local = lambda: datetime(2026, 11, 28, 2, 0)
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(service, 1.0, errors=0)
        self.look(service, 2.0, errors=1, volume=quiet)            # a failure and a change of volume keep off it
        self.assertEqual(self.lamp.modes[-1], indicator.MIC_OPEN)

    def test_it_looks_like_nothing_else(self):
        def lit(mode, seconds=8.0):
            return [indicator.brightness(mode, step / 100.0 + 0.001, pulse=True) > 0 for step in range(int(seconds * 100))]

        warning = lit(indicator.MIC_OPEN)
        self.assertEqual(sum(1 for a, b in zip([False] + warning, warning) if b and not a), 16)   # two a second
        for other in (indicator.MUTED, indicator.ALARM, indicator.NOTIFY, indicator.OFFLINE, indicator.OFF):
            self.assertNotEqual(warning, lit(other), other)
        self.assertNotIn(indicator.MIC_OPEN_RGB, (indicator.MUTED_RGB, indicator.ALARM_RGB, indicator.ERROR_RGB,
                                                  indicator.OFFLINE_RGB, indicator.NOTIFY_RGB))

    def test_every_kind_of_lamp_draws_it(self):
        told = []

        class Driver:
            def apply(self, pattern, rgb, mode):
                told.append((pattern, rgb, mode))
                return True

        lamps.RgbLamp(Driver()).show(indicator.MIC_OPEN, 0.0, pulse=True, color=(0, 255, 0))
        self.assertEqual(told, [(ktd202x.pattern_command(1000, 0.25), indicator.MIC_OPEN_RGB, ktd202x.PATTERN)])
        with tempfile.TemporaryDirectory() as tmp:
            for part, text in (("multi_index", "red green blue\n"), ("max_brightness", "255\n"),
                               ("multi_intensity", "0 0 0\n"), ("brightness", "0\n")):
                (Path(tmp) / part).write_text(text)
            lamp = lamps.MulticolorLamp(tmp)
            lamp.show(indicator.MIC_OPEN, 0.05, pulse=True, color=(0, 255, 0))
            self.assertEqual((Path(tmp) / "multi_intensity").read_text(), "255 60 0")
            self.assertEqual((Path(tmp) / "brightness").read_text(), "255")
            lamp.show(indicator.MIC_OPEN, 0.6, pulse=True, color=(0, 255, 0))
            self.assertEqual((Path(tmp) / "brightness").read_text(), "0")

    def test_a_press_starts_no_turn_and_a_hold_mutes(self):
        self.keep.write_text("muted\n")
        self.pw.down = True
        service = self.service()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(service, 1.0)
        service.button_down(); service.button_up()
        self.assertEqual(self.actions.calls, ["stop"])
        self.pw.down = False
        service.button_down(); service.button_held(); service.button_up()
        self.assertEqual((service.mute.muted, service.mute.off, self.pw.all_silent()), (True, True, True))


@needs_firmware
class Mark1MayBeOpenTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(mark1={"eyes": {"idle_blink": False}})
        self.bench.advance(2.5, self.bench.snap("listening"))

    def colours(self, seconds, snap):
        from tests.harness import pack
        seen = []
        for _ in range(int(seconds / 0.1)):
            self.bench.advance(0.1, snap)
            seen.append(frozenset(self.bench.eye_colours()))
        return seen, pack

    def test_red_and_amber_in_turn_and_the_mouth_asks_whether_the_microphone_is_on(self):
        from thalovant_devices.mark1 import director as d, glyphs
        b = self.bench
        quiet = b.mouth()
        b.director.mic_open = True
        for name, extra in (("listening", {}), ("hearing", {}), ("thinking", {}),
                            ("listening", {"volume": {"level": 0, "muted": True, "percent": 0}})):
            b.advance(2.5, b.snap(name, **extra))
            seen, pack = self.colours(3.0, b.snap(name, **extra))
            self.assertEqual(set(seen), {frozenset({pack(d.RED)}), frozenset({pack(d.AMBER)})}, (name, extra))
            self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["micopen"]).text(), (name, extra))
        b.director.mic_open = False
        b.advance(d.SMILE_SECONDS + 2.0, b.snap("listening"))
        self.assertEqual(b.mouth(), quiet)
        self.assertNotIn(pack(d.RED), b.eye_colours())

    def test_a_knob_press_starts_no_turn_then_either(self):
        from thalovant_devices.mark1 import protocol
        b = self.bench
        b.director.mic_open = True
        b.advance(0.2, b.snap("listening"))
        b.actions.calls.clear()
        b.director.handle(protocol.BUTTON, protocol.Event(protocol.BUTTON), b.t)
        self.assertEqual(b.actions.calls, [("stop",)])


class DaemonTests(Base):
    def daemon(self):
        cfg, _ = config.validate({"mark1": {}})
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                               level_path=self.keep.with_name("level"), mute=self.make())
        self.addCleanup(service.actions.close)
        return service

    def test_the_daemon_tells_the_face_and_the_tool_the_truth(self):
        self.keep.write_text("muted\n")
        self.pw.down = True
        service = self.daemon()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            service.tick(state.parse(doc("listening"), alive=True), 1.0)
            service.mute._worker.join(5)
        service.tick(state.parse(doc("listening"), alive=True), 1.1)
        self.assertEqual((service.director.mic_muted, service.director.mic_open), (False, True))
        status = service._command({"cmd": "status"}, 1.2)
        self.assertEqual((status["muted"], status["mic_may_be_open"]), (False, True))
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            answer = service._command({"cmd": "mute", "value": "toggle"}, 1.3)
        self.assertEqual(answer, {"ok": False, "error": "PipeWire did not take it: the microphone may be open"})
        self.assertTrue(service.mute.muted)                        # a toggle while it may be open mutes
        self.pw.down = False
        self.assertEqual(service._command({"cmd": "mute", "value": "on"}, 1.4), {"ok": True, "muted": True})
        service.tick(state.parse(doc("listening"), alive=True), 1.5)
        self.assertEqual((service.director.mic_muted, service.director.mic_open), (True, False))
        self.assertEqual(service._command({"cmd": "mute", "value": "off"}, 1.6), {"ok": True, "muted": False})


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
