# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""A microphone muted from the dashboard (`mic.remote` in the state file): shown as the board's own mute is, and
turned on again by one hold, only where it was on show from before the press."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.harness import doc
from tests.test_mute import Base, FakeActions, Lamp, RAW
from thalovant_devices import config, indicator, lamps, state
from thalovant_devices.control import Actions, ControlClient, ControlError
from thalovant_devices.mark1 import protocol
from thalovant_devices.mark1.daemon import Mark1Service
from thalovant_devices.mute import LIFT_SECONDS, REASSERT_SECONDS

RINGING = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}


def snap(remote=None, state_="listening", ident="", **extra):
    """A state file of a satellite; `remote` None is one from before 0.13.4, which says nothing of `mic`."""
    if remote is not None:
        extra["mic"] = {"muted": remote, "remote": remote, **({"id": ident} if remote and ident else {})}
    return state.parse(doc(state_, **extra), alive=True)


class Satellite:
    """The satellite's side of the control port, as far as a daemon's hand goes."""

    def __init__(self, test):
        self.test = test
        self.remote = False
        self.ident = "first"
        self.asked = []                 # every lift asked: (what was shown as asked, the board's mic heard then)
        self.named = []                 # and which mute each named
        self.answer = True              # True, False, or None: the call is lost

    def lift(self, done, ident, still):
        mute = self.test.mute
        self.asked.append((mute.shown()[0], self.test.pw.hears(RAW)))
        self.named.append(ident)
        if self.answer is None:
            return
        if self.answer:
            self.remote = False
        done(self.answer)


class Case(Base):
    def setUp(self):
        super().setUp()
        self.pw.load("open")
        self.satellite = Satellite(self)
        self.actions = FakeActions()
        self.mute = self.make()
        self.mute.lift = self.satellite.lift

    def lamp_service(self, mute=True, **aiy):
        cfg, _ = config.validate({"aiy": aiy})
        self.lamp = Lamp()
        service = lamps.IndicatorService(cfg.aiy, self.lamp, Path("/nowhere/s"), Path("/nowhere/c"),
                                         actions=self.actions, button_action="action",
                                         mute=self.mute if mute else None)
        service._mono = lambda: self.now[0]
        return service

    def look(self, service, seconds=3.0, **extra):
        """The daemon's loop for a while: the microphones looked at, the state read, the lamp drawn."""
        for _ in range(max(1, int(seconds / 0.5))):
            self.mute._next = 0.0
            self.again(self.mute, 0.5)
            service.tick(snap(self.satellite.remote, ident=self.satellite.ident, **extra), self.now[0])

    def hold(self, service, for_=3.0, **extra):
        service.button_down()
        self.look(service, for_, **extra)
        service.button_held()
        service.button_up()

    def shown(self):
        return self.lamp.modes[-1]


class ShownTests(Case):
    def test_it_is_the_muted_lamp(self):
        service = self.lamp_service()
        self.look(service)
        self.assertEqual(self.shown(), indicator.OFF)
        self.satellite.remote = True
        self.look(service, 0.5)
        self.assertEqual(self.shown(), indicator.MUTED)
        self.look(service, 0.5, state_="starting")                    # a restart of the satellite: it still stands
        self.assertEqual(self.shown(), indicator.MUTED)
        self.look(service, 0.5, alarms=RINGING)                       # an alarm comes first, as over the board's own
        self.assertEqual(self.shown(), indicator.ALARM)
        self.satellite.remote = False                                 # `config mic on`
        self.look(service, 0.5)
        self.assertEqual(self.shown(), indicator.OFF)

    def test_a_lamp_with_no_button_that_mutes_shows_it_too(self):
        service = self.lamp_service(mute=False)
        for remote, mode in ((True, indicator.MUTED), (False, indicator.OFF)):
            service.tick(snap(remote), self.now[0])
            self.assertEqual(self.shown(), mode)
        service.tick(snap(True), self.now[0])
        service.button_down()
        service.button_up()
        service.press()
        self.assertEqual(self.actions.calls, ["stop", "stop"])        # no turn is started on a deaf satellite

    def test_a_press_starts_no_turn(self):
        service = self.lamp_service()
        self.satellite.remote = True
        self.look(service)
        service.button_down()
        service.button_up()
        self.assertEqual(self.actions.calls, ["stop"])
        self.assertEqual(self.satellite.asked, [])

    def test_an_older_satellite_says_nothing_and_nothing_changes(self):
        service = self.lamp_service()
        service.tick(snap(None), 1.0)
        self.assertEqual((self.shown(), self.mute.remote_muted), (indicator.OFF, False))
        service.button_down()
        service.button_up()
        self.assertEqual(self.actions.calls, ["press"])
        self.hold(service)                                            # a hold mutes the board's own, as before
        self.assertEqual((self.mute.muted, self.pw.all_silent(), self.satellite.asked), (True, True, []))

    def test_a_state_file_that_stopped_changing_or_a_stopped_satellite_says_nothing(self):
        for dead in (state.parse(doc("listening", mic={"muted": True, "remote": True}), alive=False),
                     snap(True, "down")):
            self.assertFalse(dead.mic_remote)
        for odd in ("yes", 1, None, [], {"remote": "true"}):
            self.assertFalse(state.parse(doc("listening", mic=odd), alive=True).mic_remote, odd)


class HoldTests(Case):
    def muted_from_the_dashboard(self, **aiy):
        service = self.lamp_service(**aiy)
        self.satellite.remote = True
        self.look(service)
        self.assertEqual(self.shown(), indicator.MUTED)
        return service

    def test_one_hold_turns_it_on_and_leaves_the_boards_own_alone(self):
        service = self.muted_from_the_dashboard()
        self.hold(service)
        self.assertEqual(len(self.satellite.asked), 1)
        self.assertEqual(self.satellite.asked[0][0], False)           # nothing said muted as it was asked
        self.assertFalse(self.satellite.remote)
        self.assertEqual((self.mute.muted, self.pw.writes(), self.told), (False, [], []))
        self.assertEqual(self.satellite.named, ["first"])
        self.look(service, 1.0)
        self.assertEqual(self.shown(), indicator.OFF)

    def test_another_mute_made_while_the_button_is_down_is_not_the_one_seen(self):
        service = self.muted_from_the_dashboard()
        service.button_down()
        self.satellite.ident = "second"                               # lifted and muted again from elsewhere
        self.look(service)
        service.button_held()
        service.button_up()
        self.assertEqual((self.satellite.asked, self.satellite.remote), ([], True))

    def test_an_earlier_lift_that_fails_late_leaves_the_newer_one_alone(self):
        queued = []
        self.mute.lift = lambda done, ident, still: queued.append(done)
        service = self.muted_from_the_dashboard()
        self.hold(service)
        self.satellite.ident = "second"                               # muted again while the first is on its way
        self.look(service)
        self.hold(service)
        self.assertEqual(len(queued), 2)
        queued[0](False)                                              # the first one's no, late
        self.assertTrue(self.mute.lifting)
        self.look(service, 0.5)
        self.assertNotEqual(self.shown(), indicator.MUTED)
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            queued[1](False)
        self.look(service, 0.5)
        self.assertEqual(self.shown(), indicator.MUTED)

    def test_an_alarm_after_the_call_was_queued_stops_it(self):
        queued = []
        self.mute.lift = lambda done, ident, still: queued.append((done, still))
        service = self.muted_from_the_dashboard()
        self.hold(service)
        done, still = queued[0]
        self.assertTrue(still())
        self.look(service, 0.5, alarms=RINGING)                       # before the worker gets to it
        self.assertFalse(still())

    def test_a_hold_begun_before_the_lamp_said_so_never_lifts(self):
        service = self.lamp_service()
        self.look(service)
        service.button_down()
        self.satellite.remote = True                                  # muted while the button is down
        self.look(service)
        service.button_held()
        service.button_up()
        self.assertEqual(self.satellite.asked, [])
        self.assertEqual((self.mute.muted, self.pw.all_silent()), (True, True))     # it mutes, as any unseen hold

    def test_nor_one_begun_a_moment_after(self):
        service = self.lamp_service()
        self.satellite.remote = True
        self.look(service, 0.5)
        self.hold(service)
        self.assertEqual((self.satellite.asked, self.mute.muted), ([], True))

    def test_nor_under_a_ringing_alarm(self):
        service = self.muted_from_the_dashboard()
        self.look(service, 2.0, alarms=RINGING)
        self.hold(service, alarms=RINGING)
        self.assertEqual(self.satellite.asked, [])
        self.assertTrue(self.satellite.remote)

    def test_nor_one_an_alarm_covered_while_the_button_was_down(self):
        service = self.muted_from_the_dashboard()
        service.button_down()
        self.look(service, 1.0, alarms=RINGING)
        service.button_held()
        service.button_up()
        self.assertEqual(self.satellite.asked, [])
        self.assertTrue(self.satellite.remote)

    def test_an_alarm_between_the_judgement_and_the_asking_stops_it(self):
        service = self.muted_from_the_dashboard()
        self.mute.opening = self.mute.alarm                           # it takes the face as the face is redrawn
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.hold(service)
        self.assertEqual((self.satellite.asked, self.satellite.remote), ([], True))
        self.assertEqual(self.mute.shown(), (True, False))

    def test_nor_a_lamp_that_did_not_take_muted(self):
        service = self.lamp_service()
        self.lamp.show = lambda mode, t, **kwargs: False
        self.satellite.remote = True
        self.look(service)
        self.hold(service)
        self.assertEqual(self.satellite.asked, [])

    def test_a_start_of_the_daemon_never_lifts(self):
        self.keep.write_text("muted\n")                               # and one with its own mute kept
        mute = self.mute = self.make()
        mute.lift = self.satellite.lift
        service = self.lamp_service()
        self.satellite.remote = True
        self.look(service, 30.0)
        self.assertEqual((self.satellite.asked, self.satellite.remote), ([], True))
        self.assertEqual(set(self.told), {True})

    def test_a_lost_call_leaves_it_muted_and_shown_so_again(self):
        service = self.muted_from_the_dashboard()
        self.satellite.answer = None
        self.hold(service)
        self.assertEqual(len(self.satellite.asked), 1)
        self.look(service, 1.0)
        self.assertNotEqual(self.shown(), indicator.MUTED)            # not said while it may be on its way
        self.look(service, LIFT_SECONDS)
        self.assertEqual(self.shown(), indicator.MUTED)
        self.assertEqual(len(self.satellite.asked), 1)                # and not asked again by itself
        self.satellite.answer = True
        self.hold(service)
        self.assertEqual((len(self.satellite.asked), self.satellite.remote), (2, False))

    def test_a_refused_call_is_shown_muted_at_once(self):
        service = self.muted_from_the_dashboard()
        self.satellite.answer = False
        with self.assertLogs("thalovant.devices.mute", level="WARNING"):
            self.hold(service)
        self.look(service, 0.5)
        self.assertEqual(self.shown(), indicator.MUTED)

    def test_a_restarted_satellite_has_to_be_seen_again(self):
        service = self.muted_from_the_dashboard()
        service.tick(snap(True, "down"), self.now[0])                 # it stopped
        service.button_down()
        self.look(service)                                            # and is back, still muted
        service.button_held()
        service.button_up()
        self.assertEqual(self.satellite.asked, [])


class BothTests(Case):
    """The board's own mute and the dashboard's, standing together."""

    def both(self):
        service = self.lamp_service()
        self.mute.set(True)
        self.satellite.remote = True
        self.look(service, 4.0)
        self.assertEqual((self.shown(), self.pw.all_silent()), (indicator.MUTED, True))
        self.pw.calls.clear()
        self.told.clear()
        return service

    def test_one_hold_turns_both_on_the_boards_first(self):
        service = self.both()
        self.hold(service)
        self.assertEqual((self.mute.muted, self.pw.hears(RAW), self.satellite.remote), (False, True, False))
        self.assertEqual(self.satellite.asked, [(False, True)])       # nothing said muted, the board's mic open
        self.assertEqual(self.told, [False])
        self.look(service, 1.0)
        self.assertEqual(self.shown(), indicator.OFF)

    def test_a_dashboard_mute_made_during_the_hold_stays(self):
        service = self.lamp_service()
        self.mute.set(True)
        self.look(service, 4.0)
        service.button_down()
        self.satellite.remote = True
        self.look(service, 3.0)
        service.button_held()
        service.button_up()
        self.assertEqual((self.mute.muted, self.satellite.asked, self.satellite.remote), (False, [], True))
        self.look(service, 1.0)
        self.assertEqual(self.shown(), indicator.MUTED)               # still muted, and said so
        self.hold(service)                                            # the next hold is about it
        self.assertEqual((len(self.satellite.asked), self.satellite.remote), (1, False))

    def test_where_the_board_will_not_open_nothing_is_lifted(self):
        service = self.both()
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.hold(service)
        self.assertEqual((self.satellite.asked, self.satellite.remote), ([], True))
        self.pw.deaf = self.pw.wpctl_fails = False
        self.look(service, 4.0)                                       # it opens later, by itself
        self.assertEqual((self.pw.hears(RAW), self.satellite.asked, self.satellite.remote), (True, [], True))
        self.assertEqual(self.shown(), indicator.MUTED)

    def test_a_board_unmute_that_will_not_take_does_not_hide_a_dashboard_mute(self):
        service = self.lamp_service()
        self.mute.set(True)
        self.look(service, 4.0)
        self.pw.deaf = self.pw.wpctl_fails = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.hold(service)                                        # the board's own does not open
        self.satellite.remote = True
        seen = []
        for _ in range(8):                                            # it is tried again and again meanwhile
            self.look(service, 0.5)
            seen.append(self.shown())
        self.assertEqual(set(seen), {indicator.MUTED})
        self.hold(service)                                            # and a hold lifts the dashboard's
        self.assertEqual((len(self.satellite.asked), self.satellite.remote), (1, False))

    def test_a_warning_stays_a_warning_and_a_hold_mutes(self):
        service = self.lamp_service()
        self.pw.load("lost-mute")
        self.pw.deaf = True
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.mute.set(True)
        self.satellite.remote = True
        self.look(service)
        self.assertEqual(self.shown(), indicator.MIC_OPEN)
        with self.assertLogs("thalovant.devices.mute", level="ERROR"):
            self.hold(service)
        self.assertEqual((self.mute.muted, self.satellite.asked), (True, []))

    def test_asked_for_by_name_both_are_turned_on(self):
        self.both()
        self.mute.alarm()
        self.assertTrue(self.mute.set(False))
        self.assertEqual((len(self.satellite.asked), self.satellite.remote), (1, False))


class Mark1Tests(Case):
    def daemon(self):
        cfg, _ = config.validate({"mark1": {}})
        service = Mark1Service(cfg.mark1, Path("/nowhere/s"), Path("/nowhere/c"), socket_path=None,
                               level_path=self.keep.with_name("level"), mute=self.mute)
        self.addCleanup(service.actions.close)
        service.actions.close()
        service.actions = self.actions
        service.director.actions = self.actions
        service.link._connected.set()
        service.director._ready_at = 0.0
        return service

    def tick(self, service, seconds=3.0, **extra):
        for _ in range(max(1, int(seconds / 0.5))):
            self.mute._next = 0.0
            self.again(self.mute, 0.5)
            service.tick(snap(self.satellite.remote, ident=self.satellite.ident, **extra), self.now[0])

    def knob(self, service, kind=protocol.MUTE):
        service.events.put((kind, protocol.Event(kind, at=self.now[0])))
        service.tick(snap(self.satellite.remote, ident=self.satellite.ident), self.now[0])

    def test_the_face_says_muted_and_a_held_knob_turns_it_on(self):
        service = self.daemon()
        self.satellite.remote = True
        self.tick(service, 6.0)
        self.assertTrue(service.director.mic_muted)
        self.assertEqual(service._command({"cmd": "status"}, self.now[0])["muted_from_dashboard"], True)
        self.knob(service, protocol.BUTTON)                           # a short press starts no turn
        self.assertEqual(self.actions.calls, ["stop"])
        self.knob(service)
        self.assertEqual((self.satellite.asked, self.satellite.remote), ([(False, True)], False))
        self.tick(service, 0.5)
        self.assertFalse(service.director.mic_muted)

    def test_a_knob_held_since_before_the_face_said_so_does_not(self):
        service = self.daemon()
        self.tick(service)
        self.satellite.remote = True
        self.tick(service, 1.0)
        self.knob(service)                                            # held three seconds: since before
        self.assertEqual(self.satellite.asked, [])
        self.assertTrue(self.mute.muted)

    def test_mute_off_by_name_says_the_dashboards_was_asked(self):
        service = self.daemon()
        self.satellite.remote = True
        self.satellite.answer = None
        self.tick(service, 1.0)
        answer = service._command({"cmd": "mute", "value": "off"}, self.now[0])
        self.assertEqual(answer, {"ok": True, "muted": False, "dashboard_mute": "asked"})

    def test_the_knob_is_not_judged_before_the_tick_knows_of_the_mute(self):
        service = self.daemon()
        self.satellite.remote = True
        self.tick(service, 6.0)
        self.satellite.remote = False                                 # lifted elsewhere, as the knob's report comes
        self.knob(service)
        self.assertEqual(self.satellite.asked, [])
        self.assertTrue(self.mute.muted)                              # a hold on an unmuted face mutes


class _Port(BaseHTTPRequestHandler):
    calls = []
    answer = {"ok": True}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        type(self).calls.append((self.path, body))
        data = json.dumps(type(self).answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class CallTests(unittest.TestCase):
    """What goes over the control port."""

    def setUp(self):
        _Port.calls, _Port.answer = [], {"ok": True}
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        endpoint = Path(folder.name) / "control.json"
        endpoint.write_text(json.dumps({"port": server.server_address[1], "token": "t"}))
        self.actions = Actions(ControlClient(endpoint))
        self.addCleanup(self.actions.close)

    def test_a_report_lifts_nothing_and_a_hand_says_it_is_one(self):
        done = []
        self.actions.mic(True)
        self.actions.mic(False)
        self.actions.lift_mic(done.append)
        self.assertTrue(self.actions.drain(5))
        self.assertEqual(_Port.calls, [("/v1/mic", {"muted": True, "lift": False}),
                                       ("/v1/mic", {"muted": False, "lift": False}),
                                       ("/v1/mic", {"muted": False, "lift": True, "id": ""})])
        self.assertEqual(done, [True])
        _Port.answer = {"ok": False, "kind": "mic_lift_failed"}
        self.actions.lift_mic(done.append, "a1b2", lambda: True)
        self.assertTrue(self.actions.drain(5))
        self.assertEqual(done, [True, False])
        self.assertEqual(_Port.calls[-1], ("/v1/mic", {"muted": False, "lift": True, "id": "a1b2"}))
        asked = len(_Port.calls)
        self.actions.lift_mic(done.append, "a1b2", lambda: False)    # no longer allowed by the time it is due
        self.assertTrue(self.actions.drain(5))
        self.assertEqual((len(_Port.calls), done), (asked, [True, False, False]))


if __name__ == "__main__":
    unittest.main()
