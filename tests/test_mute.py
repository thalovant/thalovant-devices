# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests.harness import Bench, doc, needs_firmware
from tests.pipewire import DUMMY, RAW, PipeWire, recorded
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.aiy import daemon as aiy
from thalovant_devices.aiy import ktd202x
from thalovant_devices.control import Actions, ControlError
from thalovant_devices.mark1 import protocol
from thalovant_devices.mark1.daemon import Mark1Service
from thalovant_devices.mute import (COMMAND_TIMEOUT, IDLE_SECONDS, PUSH_SECONDS, REASSERT_SECONDS, SEEN_SECONDS,
                                    SETTLE_SECONDS, STALE_SECONDS, TELL_AGAIN_SECONDS, TELL_TRIES, MicMute,
                                    microphones_in, satellite_instance)

VIRTUAL, BY_HAND = "array_source.speech", "array_source.all"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.keep = Path(tmp.name) / "mute"
        self.pw, self.told, self.now, self.slept = PipeWire(), [], [10.0], []
        self.deaf_satellite = False

    def make(self, uid=1000):
        return MicMute(lambda: uid, self.keep, tell=self.tell, run=self.pw, clock=lambda: self.now[0],
                       sleep=self.slept.append)

    def tell(self, muted, heard):
        """The satellite is told, and answers unless it is `deaf_satellite`."""
        self.told.append(muted)
        if not self.deaf_satellite:
            heard()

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
        self.now[0] += SEEN_SECONDS + 0.1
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

    def test_a_toggle_mutes_a_warning_and_opens_only_what_has_been_shown_muted(self):
        mute = self.muted()
        self.pw.load("open")
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.again(mute)
        self.assertTrue(mute.unsure)
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.toggle()                                          # "may be open": a toggle mutes, it never opens
        self.assertEqual((mute.muted, self.keep.exists()), (True, True))
        self.pw.down = False
        self.assertTrue(mute.toggle())
        self.assertEqual((mute.muted, mute.off), (True, True))     # still the mute: it was not shown as muted yet
        self.assertTrue(mute.toggle())
        self.assertEqual((mute.muted, mute.off), (True, True))     # nor long enough to have been seen
        self.now[0] += SEEN_SECONDS + 0.1
        self.assertTrue(mute.toggle())
        self.assertEqual((mute.muted, mute.off), (False, False))


class HoldTests(Base):
    """A hold is about what was on the lamp when the button went down, not what is on it three seconds later."""

    def service(self):
        cfg, _ = config.validate({"aiy": {}})
        mute = self.make()
        service = lamps.IndicatorService(cfg.aiy, Lamp(), Path("/nowhere/s"), Path("/nowhere/c"),
                                         actions=FakeActions(), button_action="action", mute=mute)
        service._mono = lambda: self.now[0]
        return service, mute

    def look(self, mute, after=REASSERT_SECONDS + 0.1):
        mute._next = 0.0                                           # however far apart the looks have grown
        self.again(mute, after)

    def hold_ends(self, service, rest=0.9):
        self.now[0] += rest
        service.button_held()
        service.button_up()

    def assert_still_muted(self, mute):
        self.assertEqual((mute.muted, self.keep.exists(), self.pw.all_silent()), (True, True, True))
        self.assertEqual(self.pw.opening_writes(), [])

    def muted_and_drawn(self, ringing=False):
        """Muted for eight seconds, the lamp drawn after every look."""
        self.pw.load("open")
        service, mute = self.service()
        mute.set(True)
        self.pw.calls.clear()
        self.drawn(service, mute, ringing=ringing, looks=4)
        return service, mute

    def drawn(self, service, mute, ringing=False, looks=1):
        alarms = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                  "next": None, "paused": False}
        extra = {"alarms": alarms} if ringing else {}
        for _ in range(looks):
            self.look(mute, 2.0)
            service.tick(state.parse(doc("listening", **extra), alive=True), self.now[0])

    def test_a_hold_under_a_ringing_alarm_never_opens(self):
        service, mute = self.muted_and_drawn(ringing=True)
        self.assertEqual((mute.off, service.mode), (True, indicator.ALARM))
        service.button_down()
        self.drawn(service, mute, ringing=True, looks=2)
        service.button_held()
        service.button_up()
        self.assert_still_muted(mute)

    def test_nor_one_begun_on_a_muted_lamp_that_an_alarm_then_covered(self):
        service, mute = self.muted_and_drawn()
        self.assertEqual(service.mode, indicator.MUTED)
        service.button_down()
        self.drawn(service, mute, ringing=True)
        service.button_held()
        service.button_up()
        self.assert_still_muted(mute)

    def test_once_the_alarm_is_over_and_the_lamp_says_muted_again_a_hold_opens(self):
        service, mute = self.muted_and_drawn(ringing=True)
        self.drawn(service, mute, looks=2)
        self.assertEqual(service.mode, indicator.MUTED)
        service.button_down()
        self.now[0] += 3.0
        service.button_held()
        service.button_up()
        self.assertEqual((mute.muted, self.pw.hears(RAW)), (False, True))

    def test_a_stalled_loop_leaves_the_alarm_on_show(self):
        service, mute = self.muted_and_drawn(ringing=True)
        self.look(mute, 5.0)                                       # nothing is drawn for a while
        service.button_down()
        self.now[0] += 3.0
        self.look(mute, 0.1)
        service.button_held()
        service.button_up()
        self.assert_still_muted(mute)

    def test_muted_drawn_again_only_after_the_press_began_does_not_count(self):
        service, mute = self.muted_and_drawn(ringing=True)
        self.look(mute, 5.0)
        service.button_down()
        self.drawn(service, mute)                                  # the alarm ends while the button is down
        self.assertEqual(service.mode, indicator.MUTED)
        service.button_held()
        service.button_up()
        self.assert_still_muted(mute)

    def test_an_alarm_drawn_while_a_hold_waits_its_turn_keeps_it_muted(self):
        service, mute = self.muted_and_drawn()
        pressed = self.now[0]
        answer = []
        with mute._lock:                                           # a look at the microphones is under way
            hold = threading.Thread(target=lambda: answer.append(mute.toggle(pressed)))
            hold.start()
            time.sleep(0.05)
            self.assertEqual(answer, [])
            mute.drawn(False)                                      # and the alarm takes the lamp meanwhile
        hold.join(5)
        self.assertEqual(answer, [True])
        self.assert_still_muted(mute)

    def test_a_lamp_that_did_not_take_muted_does_not_count_as_showing_it(self):
        self.pw.load("open")
        service, mute = self.service()
        service.lamp.show = lambda mode, t, **kwargs: False        # the driver refuses every write
        mute.set(True)
        self.pw.calls.clear()
        self.drawn(service, mute, looks=4)
        self.assertEqual(service.mode, indicator.MUTED)
        service.button_down()
        self.now[0] += 3.0
        service.button_held()
        service.button_up()
        self.assert_still_muted(mute)

    def test_a_lamp_turned_all_the_way_down_still_shows_the_microphone(self):
        device = mock.Mock()
        pwm = lamps.PwmLamp(device, brightness=0.0)
        pwm.show(indicator.MUTED, 0.0, pulse=True, color=(0, 255, 0))
        self.assertGreater(device.value, 0)
        pwm.show(indicator.LISTEN, 0.0, pulse=False, color=(0, 255, 0))
        self.assertEqual(device.value, 0)                          # the rest stays as dark as asked
        written = []

        class Driver:
            def apply(self, pattern, rgb, lit):
                written.append(tuple(rgb))
                return True

            def off(self):
                return True

        rgb = lamps.RgbLamp(Driver(), brightness=0.0)
        for mode in (indicator.MUTED, indicator.MIC_OPEN, indicator.LISTEN):
            rgb.show(mode, 0.0, pulse=False, color=(0, 255, 0))
        self.assertTrue(any(written[0]) and any(written[1]))
        self.assertFalse(any(written[2]))
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("multi_index", "blue green red\n"), ("max_brightness", "192\n"),
                               ("multi_intensity", "0 0 0\n"), ("brightness", "0\n")):
                Path(folder, name).write_text(text)
            multi = lamps.MulticolorLamp(folder, brightness=0.0)
            self.assertTrue(multi.show(indicator.MUTED, 0.0, pulse=True, color=(0, 255, 0)))
            self.assertGreater(int(Path(folder, "brightness").read_text()), 0)
            multi.show(indicator.LISTEN, 0.0, pulse=False, color=(0, 255, 0))
            self.assertEqual(Path(folder, "brightness").read_text().strip(), "0")

    def test_a_decision_made_late_is_still_about_the_moment_of_the_press(self):
        self.pw.load("open")
        service, mute = self.service()
        mute.set(True)
        pressed = mute._silent_since + SEEN_SECONDS - 0.2          # muted had not been shown for long enough
        self.pw.calls.clear()
        self.now[0] += 4.0
        mute._silent_at = self.now[0]                              # still read muted when the decision is made
        self.assertTrue(mute.toggle(pressed))
        self.assert_still_muted(mute)

    def test_a_hold_begun_on_the_warning_at_a_start_never_opens(self):
        # The satellite is not recording yet; it starts while the button is down, and the next look finds the mute.
        self.keep.write_text("muted\n")
        self.pw.load("never-run")
        for name in (RAW, DUMMY):
            self.pw.never_ran(name)
        service, mute = self.service()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute)
        self.assertEqual((mute.off, mute.unsure), (False, True))
        service.button_down()
        self.pw.run_node(RAW)
        self.look(mute)
        self.assertEqual((mute.off, mute.unsure), (True, False))   # solid while the button is still down
        self.hold_ends(service)
        self.assert_still_muted(mute)

    def test_a_hold_begun_on_the_warning_after_a_restart_never_opens(self):
        self.pw.load("muted")
        self.keep.write_text("muted\n")
        service, mute = self.service()
        self.look(mute)
        self.pw.load("lost-mute")
        self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute)
        self.assertTrue(mute.unsure)
        service.button_down()
        self.pw.deaf = False
        self.look(mute)                                            # the repair takes while the button is down
        self.assertTrue(mute.off)
        self.hold_ends(service)
        self.assert_still_muted(mute)

    def test_a_second_hold_during_a_slow_first_mute_does_not_undo_it(self):
        self.pw.load("open")
        self.pw.deaf = self.pw.wpctl_fails = True
        service, mute = self.service()
        service.button_down()
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.hold_ends(service, 3.0)
        service.button_down()                                      # "it did not work": held again
        self.pw.deaf = self.pw.wpctl_fails = False
        self.look(mute)                                            # the first mute takes meanwhile
        self.assertTrue(mute.off)
        self.hold_ends(service)
        self.assertEqual((mute.muted, self.pw.all_silent()), (True, True))

    def solid(self, lead):
        """A mute shown for `lead` seconds when the button goes down."""
        self.pw.load("open")
        service, mute = self.service()
        self.assertTrue(mute.set(True))
        left = lead
        while left > 0:
            step = min(left, REASSERT_SECONDS)
            self.look(mute, step)
            left -= step
        service.button_down()
        return service, mute

    def test_muted_shown_before_the_press_is_opened_by_the_hold(self):
        for lead in (SEEN_SECONDS + 0.05, 10.0, 3600.0):
            service, mute = self.solid(lead)
            self.look(mute, 2.1)
            self.hold_ends(service)
            self.assertEqual((mute.muted, mute.off, self.pw.hears(RAW)), (False, False, True), lead)

    def test_muted_shown_only_just_before_the_press_is_not(self):
        service, mute = self.solid(SEEN_SECONDS - 0.2)
        self.hold_ends(service, 3.0)
        self.assertEqual((mute.muted, self.pw.all_silent()), (True, True))

    def test_a_warning_that_came_and_went_during_the_hold_keeps_the_mute(self):
        service, mute = self.solid(10.0)
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute, 1.0)
        self.pw.down = False
        self.look(mute, 1.0)
        self.assertTrue(mute.off)
        self.hold_ends(service, 1.0)
        self.assertEqual((mute.muted, self.pw.all_silent()), (True, True))

    def test_a_claim_that_lapsed_unseen_starts_over(self):
        service, mute = self.solid(10.0)
        self.now[0] += STALE_SECONDS + 1.0                          # nothing looked: the lamp stopped saying muted
        self.assertFalse(mute.off)
        self.look(mute, 0.0)
        self.hold_ends(service, 0.5)
        self.assertEqual(mute.muted, True)

    def test_a_hold_told_late_is_still_about_the_press(self):
        self.pw.load("open")
        service, mute = self.service()
        service.button_down()
        self.assertTrue(mute.set(True))                            # muted just after the press, by another hand
        for _ in range(4):
            self.look(mute, 2.0)
        self.hold_ends(service, 0.0)                               # the hold is reported eight seconds late
        self.assertEqual(mute.muted, True)


class UnreadableTests(Base):
    """Nodes that cannot be read: nothing has recorded from them since they were made."""

    def seconds(self, mute, seconds, step=0.1):
        """The daemon's loop for a while; the tools run, counted."""
        self.pw.calls.clear()
        shown = []
        for _ in range(int(round(seconds / step))):
            self.again(mute, step)
            shown.append((self.now[0], mute.off))
        counts = Counter(c[0] for c, _, _ in self.pw.calls)
        return counts, shown

    def at_a_start(self):
        self.keep.write_text("muted\n")
        self.pw.load("never-run")
        for name in (RAW, DUMMY):
            self.pw.never_ran(name)
        return self.make()

    def test_a_warning_that_lasts_costs_little(self):
        mute = self.at_a_start()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            counts, shown = self.seconds(mute, 29.0)
        self.assertFalse(any(off for _, off in shown))
        # One push to tell them, then a single `pw-dump` each time, further and further apart.
        self.assertEqual((counts["wpctl"], counts["pw-cli"]), (2, 2))
        self.assertLessEqual(counts["pw-dump"], 3 + 6)
        counts, _ = self.seconds(mute, 60.0)
        # Two tellings (every half minute), each with its readings and a quicker look or two after it.
        self.assertLessEqual(counts["pw-dump"], 60 / IDLE_SECONDS + 2 * 6)
        self.assertLessEqual(counts["pw-cli"], 2 * 2)

    def test_muted_is_shown_soon_after_something_records(self):
        mute = self.at_a_start()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.seconds(mute, 40.0)
        self.pw.run_node(RAW)
        counts, shown = self.seconds(mute, IDLE_SECONDS + 0.2)
        self.assertTrue(mute.off)
        counts, shown = self.seconds(mute, 10.0)
        self.assertTrue(all(off for _, off in shown))
        self.assertGreaterEqual(counts["pw-dump"], 4)              # every two seconds again

    def test_a_node_at_work_that_will_not_take_it_is_tried_at_every_look(self):
        self.keep.write_text("muted\n")
        self.pw.load("lost-mute")
        self.pw.deaf = True
        mute = self.make()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            counts, _ = self.seconds(mute, 20.0)
        self.assertGreaterEqual(counts["pw-cli"], 9)

    def second_microphone(self):
        """The satellite records from the card; a second microphone, linked to nothing, has never run."""
        self.keep.write_text("muted\n")
        self.pw.load("second-unrecorded")
        self.pw.never_ran(DUMMY)
        self.assertFalse(self.pw.linked(DUMMY))
        return self.make()

    def test_a_microphone_nothing_is_linked_to_does_not_keep_muted_from_being_shown(self):
        mute = self.second_microphone()
        counts, shown = self.seconds(mute, 29.0)
        self.assertTrue(all(off for _, off in shown[1:]))
        self.assertTrue(self.pw.all_silent())                      # it was told all the same
        self.assertEqual((counts["wpctl"], counts["pw-cli"]), (1, 1))
        counts, shown = self.seconds(mute, 31.0)
        self.assertTrue(all(off for _, off in shown))              # being told again changes nothing
        self.assertLessEqual(counts["pw-cli"], 2)

    def test_a_hold_pressed_too_soon_does_not_end_what_is_shown(self):
        mute = self.second_microphone()
        self.seconds(mute, 6.0)
        self.pw.calls.clear()
        seen = []
        self.pw.watch = lambda command: seen.append(mute.off)
        self.assertTrue(mute.toggle(mute._silent_since + SEEN_SECONDS - 0.01))   # mutes: told again, shown throughout
        self.assertEqual(set(seen), {True})
        self.assertEqual(len(self.pw.told()), 1)

    def test_and_a_hold_can_open_the_microphones_again(self):
        mute = self.second_microphone()
        self.seconds(mute, 6.0)
        self.assertTrue(mute.toggle(self.now[0] - 3.0))
        self.assertEqual((mute.muted, mute.off), (False, False))
        self.assertTrue(self.pw.hears(RAW) and self.pw.hears(DUMMY))

    def test_it_counts_from_the_moment_something_links_to_it(self):
        mute = self.second_microphone()
        self.seconds(mute, 6.0)
        self.pw.tell_node(DUMMY, mute=False, soft=False)           # and what it was told did not hold
        self.pw.deaf = True
        self.pw.run_node(DUMMY)
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            counts, shown = self.seconds(mute, REASSERT_SECONDS + 0.1)
        self.assertEqual((mute.off, mute.unsure), (False, True))
        self.pw.deaf = False
        self.seconds(mute, REASSERT_SECONDS + 0.1)
        self.assertEqual((mute.off, self.pw.all_silent()), (True, True))

    def test_without_one_microphone_read_muted_nothing_is_claimed(self):
        mute = self.at_a_start()
        self.pw.unlink(RAW)                                        # no echo canceller: nothing linked at all
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            _, shown = self.seconds(mute, 30.0)
        self.assertFalse(any(off for _, off in shown))

    def test_numbers_given_again_after_a_restart_are_new_nodes(self):
        mute = self.second_microphone()
        self.seconds(mute, 6.0)
        self.pw.load("second-unrecorded")                          # PipeWire again: same numbers, another start
        self.pw.never_ran(DUMMY)
        next(i for i in self.pw.graph if i["type"].endswith(":Core"))["info"]["cookie"] += 1
        counts, _ = self.seconds(mute, REASSERT_SECONDS + 0.1)
        self.assertEqual(counts["pw-cli"], 1)                      # told at once, not in half a minute


class SatelliteTests(Base):
    """The satellite is told what the microphone is, whenever that is first seen."""

    def make_told(self):
        self.instance = ["first"]
        return MicMute(lambda: 1000, self.keep, tell=self.tell, satellite=lambda: self.instance[0],
                       run=self.pw, clock=lambda: self.now[0], sleep=self.slept.append)

    def look(self, mute, times=1):
        for _ in range(times):
            mute._next = 0.0
            self.again(mute)

    def test_a_mute_kept_from_before_the_start_once_and_again_when_the_satellite_starts_anew(self):
        self.keep.write_text("muted\n")
        self.pw.load("muted")
        mute = self.make_told()
        self.look(mute, 3)
        self.assertEqual(self.told, [True])
        self.pw.load("lost-mute")                                  # PipeWire again: the satellite knows already
        self.look(mute, 2)
        self.assertEqual(self.told, [True])
        self.instance[0] = "second"
        self.look(mute, 3)
        self.assertEqual(self.told, [True, True])

    def test_not_before_there_is_a_satellite(self):
        self.keep.write_text("muted\n")
        self.pw.load("muted")
        mute = self.make_told()
        self.instance[0] = None
        self.look(mute, 2)
        self.assertEqual(self.told, [])
        self.instance[0] = "first"
        self.look(mute, 2)
        self.assertEqual(self.told, [True])

    def test_a_mute_and_an_unmute_that_take_only_later(self):
        mute = self.make_told()
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.set(True)
        self.assertEqual(self.told, [])
        self.pw.deaf = self.pw.wpctl_fails = False
        self.look(mute, 3)
        self.assertEqual(self.told, [True])
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.set(False)
        self.assertEqual(self.told, [True])
        self.pw.deaf = self.pw.wpctl_fails = False
        self.look(mute, 3)
        self.assertEqual(self.told, [True, False])

    def test_told_once_by_a_press_that_takes_at_once(self):
        mute = self.make_told()
        mute.set(True)
        self.look(mute, 3)
        self.assertEqual(self.told, [True])

    def test_news_it_does_not_answer_is_sent_again_until_it_does(self):
        mute = self.make_told()
        self.deaf_satellite = True
        mute.set(True)
        for _ in range(4):
            self.look(mute)                                        # eight seconds: the call may still be on its way
        self.assertEqual(self.told, [True])
        self.look(mute)
        self.assertEqual(self.told, [True, True])
        self.deaf_satellite = False
        for _ in range(20):
            self.look(mute)
        self.assertEqual(self.told, [True, True, True])            # answered, and no more

    def test_it_gives_up_after_a_few_tries(self):
        mute = self.make_told()
        self.deaf_satellite = True
        mute.set(True)
        for _ in range(100):
            self.look(mute)
        self.assertEqual(self.told, [True] * TELL_TRIES)

    def test_an_unmute_not_answered_is_sent_again_and_a_newer_choice_replaces_it(self):
        mute = self.make_told()
        mute.set(True)
        self.deaf_satellite = True
        mute.set(False)
        self.now[0] += TELL_AGAIN_SECONDS + 0.1
        mute.keep()                                                # nothing to look at: only the news is owed
        self.assertEqual(self.told, [True, False, False])
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            mute.set(True)
        for _ in range(12):
            self.now[0] += TELL_AGAIN_SECONDS + 0.1
            mute._next = float("inf")
            mute.keep()
        self.assertEqual(self.told, [True] + [False] * TELL_TRIES)  # the new mute has not taken: it is still on
        self.pw.deaf = self.pw.wpctl_fails = False
        mute._next = 0.0
        self.again(mute)
        self.assertEqual(self.told, [True] + [False] * TELL_TRIES + [True])

    def test_muted_is_not_sent_again_while_it_is_not_seen(self):
        mute = self.make_told()
        self.deaf_satellite = True
        mute.set(True)
        self.pw.down = True
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute, 8)
        self.assertEqual(self.told, [True])
        self.pw.down = False
        self.look(mute, 2)
        self.assertEqual(self.told, [True, True])

    def test_the_daemons_call_says_whether_the_satellite_answered(self):
        class Client:
            answer = {"ok": False, "kind": "http_404"}

            def call(inner, method, route, body):
                if inner.answer is None:
                    raise ControlError("no satellite is listening")
                return inner.answer

        client, heard = Client(), []
        actions = Actions(client)
        self.addCleanup(actions.close)
        with self.assertLogs("thalovant.devices.control", level="WARNING"):
            actions.mic(True, lambda: heard.append("refused"))     # an answer all the same: not sent again
            actions.drain()
            client.answer = None
            actions.mic(True, lambda: heard.append("lost"))
            actions.drain()
        self.assertEqual(heard, ["refused"])

    def test_a_start_of_the_satellite_is_a_new_control_file(self):
        path = self.keep.with_name("control.json")
        self.assertIsNone(satellite_instance(path))
        path.write_text("{}")
        first = satellite_instance(lambda: path)
        self.assertEqual(satellite_instance(path), first)
        anew = path.with_suffix(".tmp")
        anew.write_text("{}")
        os.replace(anew, path)
        self.assertNotEqual(satellite_instance(path), first)

    def test_both_daemons_ask_about_the_satellite(self):
        path = self.keep.with_name("control.json")
        path.write_text("{}")
        cfg, _ = config.validate({"mark1": {}, "aiy": {"enabled": "true"}})
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), path, socket_path=None,
                               level_path=self.keep.with_name("level"))
        self.addCleanup(service.actions.close)
        self.assertEqual(service.mute.satellite(), satellite_instance(path))
        built = {}

        class Real:
            def __init__(inner, *args, **kwargs):
                built.update(kwargs)

            def drawn(inner, muted):
                built["drawn"] = muted

            def alarm(inner):
                pass

        with mock.patch.object(aiy, "MicMute", Real), mock.patch.object(aiy.PwmLamp, "on_pin", return_value=Lamp()), \
                mock.patch.dict(sys.modules, {"gpiozero": mock.MagicMock()}):
            aiy_service = aiy.build(cfg.aiy, Path("/nowhere/s"), lambda: path)
        self.addCleanup(aiy_service.actions.close)
        self.assertEqual(built["satellite"](), satellite_instance(path))
        self.assertIs(built["drawn"], False)                       # a lamp that has not said muted yet


class NeverClaimedOpenTests(Base):
    def test_whatever_happens_muted_is_never_said_of_an_open_microphone(self):
        """Restarts, lost mutes, a PipeWire that is away or takes nothing, recorders that come and go, holds of the
        button of any age: `off` implies that nothing is heard, a mute never writes what opens a node, and a hold
        opens only where muted was shown from before the button went down."""
        chance = random.Random(11)
        mute = self.make()
        broken, since, opened_by_a_hold = [], [None], 0

        def look(*_):
            if mute.off and not self.pw.nothing_heard():
                broken.append(("claimed", step, event))

        for step in range(1500):
            event = chance.choice(("restart", "lose", "down", "deaf", "heal", "hold", "hold", "record",
                                   "look", "look", "look", "look"))
            if event == "restart":
                shape = chance.choice(("open", "muted", "lost-mute", "node-only-mute", "second-unrecorded"))
                self.pw.load(shape)
                if shape == "second-unrecorded":
                    self.pw.never_ran(DUMMY)
                # What changed behind the daemon's back is claimed until its next look: look at once.
                mute._next = 0.0
                self.again(mute)
            elif event == "lose":
                self.pw.tell_node(chance.choice((RAW, DUMMY)), mute=False, soft=False)
                mute._next = 0.0
                self.again(mute)
            elif event == "record":
                self.pw.run_node(chance.choice((RAW, DUMMY)))
                mute._next = 0.0
                self.again(mute)
            elif event in ("down", "deaf"):
                setattr(self.pw, event, True)
            elif event == "heal":
                self.pw.down = self.pw.deaf = False
            self.pw.watch = look
            before = len(self.pw.calls)
            if event == "hold":
                began = chance.choice((0.0, 3.0, 8.0))
                shown, wanted = since[0], mute.muted
                now = self.now[0]
                mute.toggle(now - began)
                if wanted and not mute.muted:
                    opened_by_a_hold += 1
                    if shown is None or now - shown < began + SEEN_SECONDS:
                        broken.append(("opened by a hold", step, (shown, now, began)))
                if not mute.muted:
                    before = len(self.pw.calls)        # a hold that asked to open may write; one that mutes may not
            self.again(mute, chance.choice((0.3, REASSERT_SECONDS + 0.1, IDLE_SECONDS + 0.1)))
            if mute.muted:
                opened = [c for c in self.pw.opening_writes() if c in [x for x, _, _ in self.pw.calls[before:]]]
                if opened:
                    broken.append(("opened", step, opened))
            look()
            if not mute.off:
                since[0] = None
            elif since[0] is None:
                since[0] = self.now[0]
            self.pw.watch = None
            self.pw.calls.clear()
        self.assertEqual(broken[:5], [])
        self.assertGreater(opened_by_a_hold, 10)                   # and holds do open microphones in this run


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

    def toggle(self, pressed=None):
        self.muted = self.off = not self.muted

    def shown(self):
        return self.off, self.unsure

    def remote(self, muted, ident=""):
        pass

    def chiming(self, playing):
        pass

    def drawn(self, muted):
        pass

    def alarm(self):
        pass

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
        # (When the hold is reported is `HoldTests`' matter.)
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


class KnobTests(Base):
    def daemon(self):
        cfg, _ = config.validate({"mark1": {}})
        self.mute = self.make()
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                               level_path=self.keep.with_name("level"), mute=self.mute)
        self.addCleanup(service.actions.close)
        service.link._connected.set()                              # a faceplate that is there and drawn on
        service.director._ready_at = 0.0
        return service

    def tick(self, service):
        service.tick(state.parse(doc("listening"), alive=True), self.now[0])

    def look(self, after=REASSERT_SECONDS + 0.1):
        self.mute._next = 0.0
        self.again(self.mute, after)

    def knob(self, service, ago=0.0):
        """The firmware's report of a held knob, heard `ago` seconds before the daemon gets to it."""
        service.events.put((protocol.MUTE, protocol.Event(protocol.MUTE, at=self.now[0] - ago)))
        self.tick(service)

    def test_a_warning_that_turned_solid_while_the_knob_was_down_stays_muted(self):
        self.keep.write_text("muted\n")
        self.pw.load("lost-mute")
        self.pw.deaf = True
        service = self.daemon()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look()
        self.pw.deaf = False
        self.look()                                                # solid, two seconds into the hold
        self.now[0] += 1.0
        self.knob(service)
        self.assertEqual((self.mute.muted, self.pw.all_silent(), self.pw.opening_writes()), (True, True, []))

    def test_a_report_the_daemon_gets_to_late_is_about_the_knob_as_it_went_down(self):
        self.pw.load("open")
        service = self.daemon()
        self.mute.set(True)
        for _ in range(4):
            self.look(2.0)                                         # shown for eight seconds
        self.knob(service, ago=10.0)                               # but the knob went down thirteen seconds ago
        self.assertTrue(self.mute.muted)

    def test_a_knob_held_on_a_muted_face_opens_it_and_the_face_changes_first(self):
        self.pw.load("open")
        service = self.daemon()
        self.mute.set(True)
        for _ in range(3):
            self.look(2.0)
            self.tick(service)
        self.assertTrue(service.director.mic_muted)
        order = []
        draw = service.director.tick

        def drawn(snap, now):
            order.append(("face", service.director.mic_muted or service.director.mic_open))
            return draw(snap, now)

        service.director.tick = drawn
        self.pw.watch = lambda command: order.append((command[0], not self.pw.all_silent()))
        self.knob(service)
        self.assertEqual((self.mute.muted, self.pw.hears(RAW)), (False, True))
        first_write = next(i for i, (what, _) in enumerate(order) if what in ("wpctl", "pw-cli"))
        self.assertIn(("face", False), order[:first_write])

    def rung(self, service, ringing, looks=4):
        alarms = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                  "next": None, "paused": False}
        extra = {"alarms": alarms} if ringing else {}
        for _ in range(looks):
            self.look(2.0)
            service.tick(state.parse(doc("listening", **extra), alive=True), self.now[0])

    def test_neither_the_knob_nor_a_toggle_opens_under_a_ringing_alarm(self):
        self.pw.load("open")
        service = self.daemon()
        self.mute.set(True)
        self.rung(service, True)
        self.assertEqual((self.mute.off, service.director.shows_mute), (True, False))
        self.pw.calls.clear()
        self.knob(service)
        self.assertTrue(service._command({"cmd": "mute", "value": "toggle"}, self.now[0])["ok"])
        self.assertEqual((self.mute.muted, self.pw.opening_writes()), (True, []))
        self.rung(service, False)
        self.assertTrue(service.director.shows_mute)
        self.now[0] += 3.0
        self.knob(service)
        self.assertEqual((self.mute.muted, self.pw.hears(RAW)), (False, True))

    def test_a_face_that_stops_being_drawn_on_stops_saying_muted(self):
        def gone(service):
            service.link._connected.clear()

        def demonstrating(service):
            service.director.demo(self.now[0])

        for name, stop in (("disconnected", gone), ("a demonstration", demonstrating)):
            with self.subTest(name):
                self.keep.unlink(missing_ok=True)
                self.pw.load("open")
                service = self.daemon()
                self.mute.set(True)
                self.rung(service, False)
                self.assertTrue(service.director.shows_mute)
                stop(service)
                self.rung(service, False, looks=1)
                self.assertFalse(service.director.shows_mute)
                self.pw.calls.clear()
                self.knob(service)
                self.assertEqual((self.mute.muted, self.pw.opening_writes()), (True, []))

    def test_a_face_that_cannot_be_drawn_on_is_blanked_before_the_microphone_opens(self):
        def reconnecting(service):
            service.director._ready_at = None                      # its link has just been set up again

        def demonstrating(service):
            service.director.demo(self.now[0])

        for name, stop in (("reconnecting", reconnecting), ("a demonstration", demonstrating)):
            with self.subTest(name):
                service = self.daemon()
                self.mute.set(True)
                self.tick(service)
                stop(service)
                service.link.drop_pending()
                queued = []
                self.pw.watch = lambda command: queued.append([line for _, line, _ in service.link._pending])
                self.assertTrue(service._command({"cmd": "mute", "value": "off"}, self.now[0])["ok"])
                eyes = protocol.eyes_color(tuple(service.cfg.eyes.color))
                self.assertIn(eyes, queued[0])
                self.assertIn("mouth.reset", queued[0])
                self.pw.watch = None

    def test_a_line_lost_since_the_last_tick_starts_muted_over(self):
        self.pw.load("open")
        service = self.daemon()
        self.mute.set(True)
        self.rung(service, False)
        self.pw.calls.clear()
        service.link.lost += 1                                     # perhaps the very line that showed it
        self.knob(service)
        self.assertEqual((self.mute.muted, self.pw.opening_writes()), (True, []))

    def test_two_commands_before_the_first_frame_never_open(self):
        self.pw.load("open")
        service = self.daemon()
        self.assertTrue(service._command({"cmd": "mute", "value": "on"}, self.now[0])["ok"])
        self.now[0] += SEEN_SECONDS + 0.5                          # read muted for long enough, never drawn
        self.mute._silent_at = self.now[0]
        self.pw.calls.clear()
        self.assertTrue(service._command({"cmd": "mute", "value": "toggle"}, self.now[0])["ok"])
        self.assertEqual((self.mute.muted, self.pw.opening_writes()), (True, []))

    def test_a_face_that_is_not_drawn_on_does_not_say_muted(self):
        self.pw.load("open")
        service = self.daemon()
        service.director._ready_at = None                          # a faceplate not ready yet
        self.mute.set(True)
        for _ in range(4):
            self.look(2.0)
            self.tick(service)
        self.pw.calls.clear()
        self.knob(service)
        self.assertEqual((self.mute.muted, self.pw.opening_writes()), (True, []))

    def test_a_line_lost_while_opening_has_the_face_drawn_again_first(self):
        service = self.daemon()
        self.mute.set(True)
        self.tick(service)
        order = []

        def written(timeout):
            order.append("written")
            if order.count("written") == 1:
                service.link.lost += 1                             # a line did not get there
            return True

        handle = service.director.handle
        service.director.handle = lambda kind, *a: (order.append(kind), handle(kind, *a))
        service.link.drain = written
        self.pw.watch = lambda command: order.append(command[0])
        self.assertTrue(service._command({"cmd": "mute", "value": "off"}, self.now[0])["ok"])
        self.assertEqual(order[:3], ["written", "redraw", "written"])
        self.assertIn("wpctl", order[3:])

    def test_a_face_that_keeps_losing_lines_does_not_keep_the_microphone_shut(self):
        service = self.daemon()
        self.mute.set(True)
        self.tick(service)

        def lossy(timeout):
            service.link.lost += 1
            return True

        service.link.drain = lossy
        with mock.patch("thalovant_devices.mark1.daemon.DRAIN_SECONDS", 0.2):
            began = time.monotonic()
            self.assertTrue(service._command({"cmd": "mute", "value": "off"}, self.now[0])["ok"])
        self.assertLess(time.monotonic() - began, 2.0)
        self.assertTrue(self.pw.hears(RAW))

    def test_the_microphone_is_opened_only_once_the_face_is_on_the_wire(self):
        service = self.daemon()
        self.mute.set(True)
        self.tick(service)
        order = []
        service.link.drain = lambda timeout: order.append("drained") or True
        self.pw.watch = lambda command: order.append(command[0])
        self.assertTrue(service._command({"cmd": "mute", "value": "off"}, self.now[0])["ok"])
        self.assertLess(order.index("drained"), order.index("wpctl"))

    def test_mark1_mute_off_changes_the_face_first_too(self):
        service = self.daemon()
        self.mute.set(True)
        self.tick(service)
        order = []
        draw = service.director.tick
        service.director.tick = lambda snap, now: (order.append(service.director.mic_muted), draw(snap, now))
        self.pw.watch = lambda command: order.append(command[0])
        self.assertTrue(service._command({"cmd": "mute", "value": "off"}, self.now[0])["ok"])
        self.assertLess(order.index(False), order.index("wpctl"))

    def test_a_face_that_cannot_be_redrawn_does_not_keep_the_microphone_shut(self):
        mute = self.make()
        mute.set(True)
        mute.opening = mock.Mock(side_effect=RuntimeError("no faceplate"))
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertTrue(mute.set(False))
        self.assertTrue(self.pw.hears(RAW))


class OrderTests(Base):
    """What is said, and when, while another thread may be at work."""

    def test_news_goes_out_before_anything_else_can_be_chosen(self):
        mute = self.make()
        held = []
        mute.tell = lambda muted, heard: held.append(mute._lock.locked())
        mute.set(True)
        mute._told = None                                          # a satellite that has started since
        self.again(mute)
        mute.set(False)
        self.assertEqual(held, [True, True, True])

    def test_an_unanswered_news_is_not_resent_in_the_middle_of_a_choice(self):
        self.deaf_satellite = True
        mute = self.make()
        mute.set(True)
        self.now[0] += TELL_AGAIN_SECONDS + 0.1
        mute._silent_at = self.now[0]                              # and still read muted
        with mute._lock:
            mute._send_again()
        self.assertEqual(self.told, [True])
        mute._send_again()
        self.assertEqual(self.told, [True, True])

    def test_a_mute_that_does_not_take_does_not_drop_an_on_again_still_owed(self):
        self.pw.load("open")
        mute = self.make()
        mute.set(True)
        self.deaf_satellite = True
        mute.set(False)                                            # sent, and not answered
        self.pw.wpctl_fails = self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.set(True))
        self.deaf_satellite = False
        self.now[0] += TELL_AGAIN_SECONDS + 0.1
        mute._send_again()
        self.assertEqual(self.told, [True, False, False])
        self.assertIsNone(mute._unheard)

    def test_an_owed_on_again_is_forgotten_once_a_mute_holds(self):
        self.pw.load("open")
        mute = self.make()
        self.deaf_satellite = True
        mute.set(False)
        mute.muted, mute._silent_at = True, self.now[0] + TELL_AGAIN_SECONDS      # a mute has taken since
        self.now[0] += TELL_AGAIN_SECONDS + 0.1
        mute._send_again()
        self.assertEqual((self.told, mute._unheard), ([False], None))

    def test_a_node_read_open_after_a_repair_ends_the_claim_before_the_wait(self):
        self.pw.load("open")
        mute = self.make()
        mute.set(True)
        self.pw.route(self.pw.node(RAW))["mute"] = False           # both flags set, the card not: to be told again
        said, reads = [], []
        mute._sleep = lambda seconds: said.append(mute.off)

        def opened_late(command):
            if command[0] == "pw-dump":
                reads.append(command)
                if len(reads) == 2:                                # shows from the reading after the repair on
                    self.pw.tell_node(RAW, mute=False, soft=False)

        self.pw.watch = opened_late
        mute._next = 0.0
        self.again(mute)
        self.assertEqual(said, [False])

    def test_no_retry_of_an_unmute_opens_under_a_claim_of_muted(self):
        self.pw.load("open")
        mute = self.make()
        mute.set(True)
        self.pw.wpctl_fails = self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.set(False))
        self.assertTrue(mute.off)                                  # still muted, and read so
        self.pw.wpctl_fails = self.pw.deaf = False
        redrawn, seen = [], []
        mute.opening = lambda: redrawn.append(mute.off)
        self.pw.watch = lambda command: seen.append(mute.off)
        mute._next = 0.0
        self.again(mute)
        self.assertEqual((redrawn, set(seen)), ([False], {False}))
        self.assertTrue(self.pw.hears(RAW))

    def test_muted_and_may_be_open_are_never_both_said(self):
        mute = self.make()
        mute.muted = True
        mute._silent_at = self.now[0]
        self.assertEqual(mute.shown(), (True, False))
        self.now[0] += STALE_SECONDS
        self.assertEqual(mute.shown(), (False, True))
        # The claim runs out between two looks at the clock: one look is all that is taken.
        ticks = iter([mute._silent_at, mute._silent_at + STALE_SECONDS])
        mute._clock = lambda: next(ticks)
        self.assertEqual(mute.shown(), (True, False))


class AlarmDuringAHoldTests(Base):
    """An alarm that begins after a hold is judged and before the microphone is open."""

    service, look, drawn = HoldTests.service, HoldTests.look, HoldTests.drawn
    muted_and_drawn, assert_still_muted = HoldTests.muted_and_drawn, HoldTests.assert_still_muted

    def ringing(self, service):
        alarms = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                  "next": None, "paused": False}
        service.tick(state.parse(doc("listening", alarms=alarms), alive=True), self.now[0])

    def held_with_an_alarm_at(self, wanted, nth=1):
        """A hold on a muted lamp, the alarm drawn just after the `nth` run of the tool `wanted` begins to matter."""
        service, mute = self.muted_and_drawn()
        seen = []

        def watch(command):
            if command[0] == wanted:
                seen.append(command)
                if len(seen) == nth:
                    self.ringing(service)
                    self.assertEqual(service.mode, indicator.ALARM)

        self.pw.watch = watch
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        return service, mute, pressed

    def test_before_the_first_command_that_would_open_it(self):
        service, mute, pressed = self.held_with_an_alarm_at("pw-dump")
        with self.assertLogs("thalovant.devices.mute", level="WARNING") as logged:
            self.assertTrue(mute.toggle(pressed))
        self.assertIn("it stays muted", logged.output[0])
        self.assert_still_muted(mute)
        self.assertEqual(mute.shown(), (True, False))
        self.assertEqual(self.told[-1], True)

    def test_without_an_alarm_the_same_hold_opens(self):
        service, mute = self.muted_and_drawn()
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        self.assertTrue(mute.toggle(pressed))
        self.assertEqual((mute.muted, self.pw.hears(RAW), mute._guard), (False, True, None))

    def test_a_command_to_unmute_is_not_a_hold_and_goes_ahead(self):
        service, mute, _ = self.held_with_an_alarm_at("pw-dump")
        self.assertTrue(mute.set(False))
        self.assertTrue(self.pw.hears(RAW))

    def test_between_the_two_commands_that_open_it(self):
        service, mute, pressed = self.held_with_an_alarm_at("pw-dump", nth=2)
        self.pw.tell_node(RAW, mute=True, soft=True)
        card = self.pw.route(self.pw.node(RAW))
        real = self.pw._run

        def card_only(command):                                    # `set-mute 0` changes the card, not the node
            if command[:2] == ["wpctl", "set-mute"] and command[3] == "0":
                card["mute"] = False
                return 0, ""
            return real(command)

        self.pw._run = card_only
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.assertTrue(mute.toggle(pressed))
        self.assertFalse(any(c[0] == "pw-cli" and not json.loads(c[4]).get("mute") for c in self.pw.writes()))
        self.assertEqual((mute.muted, self.pw.all_silent(), card["mute"]), (True, True, True))

    def test_once_it_is_open_an_alarm_changes_nothing(self):
        service, mute, pressed = self.held_with_an_alarm_at("pw-dump", nth=3)
        mute.toggle(pressed)
        self.assertEqual((mute.muted, self.pw.hears(RAW)), (False, True))

    def test_a_hold_tried_again_is_taken_back_by_an_alarm_in_between(self):
        service, mute = self.muted_and_drawn()
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        self.pw.wpctl_fails = self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.toggle(pressed))
        self.ringing(service)
        self.pw.wpctl_fails = self.pw.deaf = False
        self.pw.calls.clear()
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute)
        self.assert_still_muted(mute)

    def test_once_one_microphone_is_open_a_later_alarm_takes_nothing_back(self):
        self.keep.write_text("muted\n")
        self.pw.load("second-unrecorded")
        service, mute = self.service()
        self.look(mute)
        self.pw.never_ran(DUMMY)                                   # keeps reading muted, whatever it is told
        self.drawn(service, mute, looks=3)
        self.assertEqual(service.mode, indicator.MUTED)
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.toggle(pressed))                 # not every node reads open: tried again
        self.assertTrue(self.pw.hears(RAW))
        self.now[0] += 3600.0
        self.ringing(service)
        self.look(mute)
        self.assertEqual((mute.muted, self.pw.hears(RAW)), (False, True))

    def test_an_alarm_that_comes_while_a_command_runs_takes_it_back_too(self):
        # Drawn while the last of the commands that open still runs: nothing after it would look.
        service, mute, pressed = self.held_with_an_alarm_at("pw-cli", nth=2)
        with self.assertLogs("thalovant.devices.mute", level="WARNING") as logged:
            self.assertTrue(mute.toggle(pressed))
        self.assertEqual((mute.muted, self.pw.all_silent()), (True, True))
        self.assertNotIn("restart of PipeWire", " ".join(logged.output))

    def test_a_knob_report_in_the_frame_that_brings_the_alarm_does_not_open(self):
        self.pw.load("open")
        cfg, _ = config.validate({"mark1": {}})
        mute = self.make()
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                               level_path=self.keep.with_name("level"), mute=mute)
        self.addCleanup(service.actions.close)
        service.link._connected.set()
        service.director._ready_at = 0.0
        mute.set(True)
        for _ in range(4):
            self.look(mute, 2.0)
            service.tick(state.parse(doc("listening"), alive=True), self.now[0])
        self.assertTrue(service.director.shows_mute)
        self.pw.calls.clear()
        alarms = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                  "next": None, "paused": False}
        service.events.put((protocol.MUTE, protocol.Event(protocol.MUTE, at=self.now[0])))
        self.now[0] += 0.05
        service.tick(state.parse(doc("listening", alarms=alarms), alive=True), self.now[0])
        self.assertEqual((mute.muted, self.pw.opening_writes()), (True, []))

    def test_the_lamp_says_so_before_a_retry_can_be_started(self):
        service, mute = self.muted_and_drawn()
        order = []
        mute.alarm = lambda: order.append("alarm")
        mute.drawn = lambda muted: order.append("not on show")
        keep = mute.keep
        mute.keep = lambda: (order.append("keep"), keep())
        self.ringing(service)
        self.assertEqual(order[:3], ["not on show", "alarm", "keep"])

    def test_a_reading_that_showed_one_open_ends_the_rule_even_if_the_last_one_fails(self):
        service, mute = self.muted_and_drawn()
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        reads = []

        def watch(command):
            if command[0] == "pw-dump":
                reads.append(command)
                if len(reads) == 2:                    # the card's command has opened; nothing can be read after
                    self.pw.down = True

        self.pw.watch = watch
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.toggle(pressed))
        self.assertIsNone(mute._guard)
        self.pw.down, self.pw.watch = False, None
        self.ringing(service)
        self.look(mute)
        self.assertEqual((mute.muted, self.pw.hears(RAW)), (False, True))

    def test_a_node_that_read_open_all_along_does_not_end_the_rule(self):
        self.keep.write_text("muted\n")
        self.pw.load("second-unrecorded")
        self.pw.never_ran(DUMMY)                                   # reads open, and nothing records from it
        service, mute = self.service()
        self.look(mute)
        self.drawn(service, mute, looks=3)
        self.assertEqual(service.mode, indicator.MUTED)
        pressed = self.now[0]
        self.now[0] += 3.0
        mute._silent_at = self.now[0]
        self.pw.wpctl_fails = self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.assertFalse(mute.toggle(pressed))                 # nothing opened
        self.assertIsNotNone(mute._guard)
        self.ringing(service)
        self.pw.wpctl_fails = self.pw.deaf = False
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.look(mute)
        self.assertEqual((mute.muted, self.pw.hears(RAW)), (True, False))

    def test_the_face_says_so_before_it_draws_one(self):
        cfg, _ = config.validate({"mark1": {}})
        mute = self.make()
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                               level_path=self.keep.with_name("level"), mute=mute)
        self.addCleanup(service.actions.close)
        order = []
        mute.alarm = lambda: order.append("said")
        draw = service.director.tick
        service.director.tick = lambda snap, now: (order.append("drawn"), draw(snap, now))
        alarms = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
                  "next": None, "paused": False}
        service.tick(state.parse(doc("listening", alarms=alarms), alive=True), self.now[0])
        service.tick(state.parse(doc("listening"), alive=True), self.now[0] + 1)
        self.assertEqual(order, ["said", "drawn", "drawn"])


@needs_firmware
class BlankTests(unittest.TestCase):
    def test_blanking_takes_the_red_off_a_faceplate_of_either_firmware(self):
        from thalovant_devices.mark1 import director as d
        from tests.harness import pack
        for firmware in ("1.4.2", "1.6.0"):
            with self.subTest(firmware):
                b = Bench(mark1={"eyes": {"idle_blink": False}})
                b.director.handle("boot", protocol.Event(protocol.BOOT, firmware), b.t)
                b.director.mic_muted = True
                b.advance(8.0, b.snap("listening"))
                self.assertIn(pack(d.MUTED_RED), b.eye_colours())
                muted_mouth = b.mouth()
                b.director.blank()
                self.assertNotIn(pack(d.MUTED_RED), b.eye_colours())
                self.assertNotEqual(b.mouth(), muted_mouth)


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
