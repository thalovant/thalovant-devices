# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""One test for each defect an independent review found in the first version. Each failed then."""

import json
import queue
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

from tests.fakes import FakePort, wait_for
from tests.harness import Bench, doc, lit, needs_firmware, pack
from thalovant_devices import config, state
from thalovant_devices.mark1 import director as d
from thalovant_devices.mark1 import glyphs, protocol
from thalovant_devices.mark1 import link as linkmod
from thalovant_devices.mark1.daemon import Mark1Service

RINGING = {"ringing": {"kind": "alarm", "id": "a1", "label": "Wake up", "due": 1.0, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}


@needs_firmware
class DirectorRegressions(unittest.TestCase):
    def test_idle_smile_is_a_picture_and_replaces_whatever_was_there(self):
        # `mouth.smile` is not a firmware command; a notification still scrolling then stayed on for ever.
        b = Bench(mark1={"mouth": {"idle": "smile"}})
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["smile"]).text())
        self.assertFalse(any(l == "mouth.smile" for l in b.link.sent))
        note = {"id": "n", "kind": "info", "title": "A fairly long message that scrolls for a while", "body": "", "read": False}
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 0, "items": [note]}))
        self.assertEqual(b.mouth_state(), "text")
        b.advance(80.0)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["smile"]).text())    # the scroll is over: the smile is drawn over it
        b.advance(1.0, b.snap("hearing"))
        b.advance(1.0, b.snap("listening", notifications={"count": 1, "unread": 0, "items": [note]}))
        self.assertEqual(b.mouth_bitmap().text(), glyphs.centered(glyphs.ICONS["smile"]).text())

    def test_a_satellite_that_dies_with_an_alarm_ringing_stops_the_faceplate_ringing(self):
        b = Bench()
        b.director.started -= 200                                  # past the start-up grace
        b.advance(2.5, b.snap("listening"))
        b.advance(2.0, b.snap("speaking", alarms=RINGING))
        self.assertEqual(b.mouth_state(), "text")
        b.advance(5.0, b.snap("down", alive=False, alarms=RINGING))
        self.assertNotEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.eyes.color, pack(d.AMBER))
        self.assertLessEqual(b.arduino.eyes.bright, 6)
        self.assertNotEqual(b.arduino.eyes.current_state.value, "animating")

    def test_a_reply_the_satellite_writes_before_it_says_it_is_speaking_is_still_shown(self):
        # Two writes, in this order, with a tick able to land between them.
        reply = {"text": "It's 3:42 PM.", "at": 5.0}
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(0.2, b.snap("listening", last_reply=reply))
        b.advance(0.3, b.snap("speaking", last_reply=reply))
        b.advance(2.0, b.snap("speaking", last_reply=reply))
        self.assertNotEqual(b.mouth_state(), "text")
        b.advance(0.5, b.snap("listening", last_reply=reply))
        self.assertEqual(b.mouth_state(), "text")
        self.assertEqual(b.arduino.mouth.text, "IT'S 3:42 PM.")

    def test_a_reply_that_is_never_spoken_is_shown_after_a_moment(self):
        reply = {"text": "Done.", "at": 5.0}
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.advance(1.0, b.snap("listening", last_reply=reply))
        self.assertNotEqual(b.mouth_state(), "text")
        b.advance(3.0, b.snap("listening", last_reply=reply))
        self.assertEqual(b.mouth_state(), "text")

    def test_the_brightness_clicked_at_night_does_not_become_the_days(self):
        b = Bench(local=datetime(2026, 11, 22, 23, 30))
        b.advance(2.5, b.snap("listening"))
        self.assertEqual(b.arduino.eyes.bright, 4)
        b.director.handle(protocol.BRIGHTNESS, protocol.Event(protocol.BRIGHTNESS, "5"), b.t + 10)
        self.assertEqual((b.director.user_level, b.saved), (30, []))
        b.advance(1.0)
        self.assertEqual(b.arduino.eyes.bright, 4)                 # the night level is put back
        b.local = datetime(2026, 11, 23, 8, 0)
        b.advance(1.0)
        self.assertEqual(b.arduino.eyes.bright, 30)                # and the morning is as bright as it was

    def test_a_weather_card_that_was_up_at_start_up_goes_after_two_minutes(self):
        card = {"kind": "weather", "id": "w", "title": "Here", "body": "", "icon": "rain", "figures": {"temperature": "12"},
                "shown_at": 1.0, "items": []}
        b = Bench()
        b.advance(2.5, b.snap("listening", display={"current": card}))
        self.assertEqual(b.mouth_state(), "icon")
        b.advance(125.0, b.snap("listening", display={"current": card}))
        self.assertEqual(lit(b.mouth()), 0)

    def test_a_picture_is_drawn_again_after_the_faceplates_menu_blanked_it(self):
        b = Bench(mark1={"mouth": {"idle": "clock"}})
        b.advance(2.5, b.snap("listening"))
        self.assertGreater(lit(b.mouth()), 10)
        b.arduino.mouth.reset()                                    # the menu closed and cleared the matrix, saying nothing
        self.assertEqual(lit(b.mouth()), 0)
        b.advance(d.REASSERT_SECONDS + 2)
        self.assertEqual(b.mouth_bitmap().text(), glyphs.time_face(14, 30).text())

    def test_a_failed_reboot_does_not_leave_the_face_dark(self):
        b = Bench()
        b.advance(2.5, b.snap("listening"))
        b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, "reboot"), b.t)
        self.assertEqual(b.arduino.eyes.color, pack(d.GREY))
        b.advance(d.GOODBYE_SECONDS + 3, b.snap("listening"))     # the system is still up
        self.assertEqual(b.eye_colours(), {pack(d.BRAND)})

    def test_odd_identifiers_in_the_document_cannot_stop_the_faceplate(self):
        b = Bench()
        weird = {"id": ["a", "list"], "kind": "info", "title": "Hi", "body": "", "read": False}
        card = {"kind": "text", "id": {"a": 1}, "title": "Card", "body": "x", "shown_at": [1], "items": []}
        b.advance(2.5, b.snap("listening", notifications={"count": 1, "unread": 1, "items": [weird]}, display={"current": card}))
        weird2 = dict(weird, id=["another"])
        b.advance(1.0, b.snap("listening", notifications={"count": 2, "unread": 2, "items": [weird2, weird]}))
        self.assertEqual(b.arduino.mouth.text, "HI")

    def test_the_menu_commands_run_outside_the_daemons_sandbox(self):
        calls = []
        system = d.System()
        system._run = calls.append
        system.run("/usr/local/bin/wifi-setup --ap")
        self.assertEqual(calls[0][:4], ["systemd-run", "--no-block", "--collect", "--quiet"])
        self.assertEqual(calls[0][4:], ["/usr/local/bin/wifi-setup", "--ap"])
        b = Bench(mark1={"menu": {"wifi_command": "unterminated 'quote"}})
        b.director.handle(protocol.MENU, protocol.Event(protocol.MENU, "wifi"), b.t)   # shlex fails; nothing escapes


class ParserRegressions(unittest.TestCase):
    def test_a_boot_banner_is_recognised_wherever_in_the_line_it_is(self):
        p = protocol.LineParser()
        for noisy in ("Command: eyes.colMycroft Mark 1 v1.4.2 - Connected", "\x00\xffMycroft Mark 1 v1.4.2 - Connected\r",
                      "��Mycroft Hardware v0.1.9 - Connected"):
            self.assertEqual(p.parse(noisy).kind, protocol.BOOT, noisy)
        # but our own text, sent in capitals, cannot fake one in an echo
        self.assertEqual(p.parse("Command: mouth.text=MYCROFT MARK 1 V1.4.2 - CONNECTED").kind, protocol.ECHO)


class LinkRegressions(unittest.TestCase):
    def test_a_port_that_opens_and_fails_every_read_is_not_reopened_five_times_a_second(self):
        opens = []

        def opener():
            port = FakePort()
            port.fail_read = True
            opens.append(port)
            return port

        link = linkmod.FaceplateLink(opener, queue.Queue())
        link.start()
        try:
            time.sleep(3.0)
        finally:
            link.stop()
        self.assertLessEqual(len(opens), 4)            # 1, then after 1 s, after 2 s, after 4 s

    def test_a_port_opened_while_stopping_is_closed(self):
        gate = threading.Event()
        ports = []

        def opener():
            gate.wait(2)
            ports.append(FakePort())
            return ports[-1]

        link = linkmod.FaceplateLink(opener, queue.Queue())
        link.start()
        stopper = threading.Thread(target=link.stop)
        stopper.start()
        time.sleep(0.2)
        gate.set()
        stopper.join(5)
        self.assertTrue(wait_for(lambda: not ports or ports[0].closed))

    def test_a_line_longer_than_the_faceplate_hears_is_refused(self):
        link = linkmod.FaceplateLink(FakePort, queue.Queue())
        with self.assertRaises(ValueError):
            link.send("mouth.text=" + "A" * 80)


class StateRegressions(unittest.TestCase):
    def test_numbers_too_big_for_a_float_are_nothing(self):
        snap = state.parse({"state": "listening", "since": 10 ** 400, "volume": {"percent": 10 ** 400},
                            "notifications": {"unread": 10 ** 400}})
        self.assertEqual((snap.state, snap.volume_percent, snap.unread), ("listening", None, 0))

    def test_a_document_that_breaks_the_parser_is_no_information(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice-state.json"
            path.write_text(json.dumps(doc("listening")))
            reader = state.StateReader(path)
            real = state.parse
            state.parse = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("shape nobody foresaw"))
            try:
                with self.assertLogs("thalovant.devices.state", level="WARNING"):
                    snap = reader.poll()
            finally:
                state.parse = real
            self.assertEqual(snap.state, "down")


class SocketRegressions(unittest.TestCase):
    def service(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg, _ = config.validate({})
        svc = Mark1Service(cfg.mark1, Path(self.tmp.name) / "s.json", Path(self.tmp.name) / "c.json",
                           opener=FakePort, socket_path=None, level_path=Path(self.tmp.name) / "l.json")
        self.addCleanup(svc.actions.close)
        return svc

    def test_tool_requests_are_checked(self):
        svc = self.service()
        for bad in ({"cmd": "time", "seconds": float("nan")}, {"cmd": "time", "seconds": float("inf")},
                    {"cmd": "time", "seconds": -1}, {"cmd": "time", "seconds": True}, {"cmd": "time", "seconds": 10 ** 400},
                    {"cmd": "raw", "line": "x" * 61}, {"cmd": "raw", "line": "a\nb"}):
            try:
                answer = svc._command(bad, 0.0)
            except OverflowError:
                answer = {"ok": False}
            self.assertFalse(answer["ok"], bad)
        self.assertTrue(svc._command({"cmd": "time", "seconds": 5}, 0.0)["ok"])

    def test_a_request_the_tool_gave_up_on_is_not_done_late_and_one_that_raises_costs_nothing(self):
        svc = self.service()
        late, fresh, bad = queue.Queue(), queue.Queue(), queue.Queue()
        svc.commands.put(({"cmd": "text", "text": "late"}, late, 5.0))
        svc.commands.put(({"cmd": "text", "text": "fresh"}, fresh, 100.0))
        svc.commands.put(({"cmd": "time", "seconds": 10 ** 400}, bad, 100.0))
        svc.tick(state.parse(doc(), alive=True), 50.0)
        self.assertTrue(late.empty())
        self.assertTrue(fresh.get_nowait()["ok"])
        self.assertFalse(bad.get_nowait()["ok"])


if __name__ == "__main__":
    unittest.main()
