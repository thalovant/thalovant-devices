# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import queue
import threading
import time
import unittest
from unittest import mock

from tests.fakes import Faceplate15, FakePort, wait_for
from tests.harness import sys  # noqa: F401  (puts src on the path)
from thalovant_devices.mark1 import link as linkmod
from thalovant_devices.mark1 import protocol


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(opener, clock=None):
    events = queue.Queue()
    sleeps = []
    link = linkmod.FaceplateLink(opener, events, monotonic=clock or Clock(), sleep=sleeps.append)
    return link, events, sleeps


def drain(events):
    out = []
    while True:
        try:
            out.append(events.get_nowait())
        except queue.Empty:
            return out


class LinkTests(unittest.TestCase):
    def test_stopping_while_a_read_waits_is_not_reported_as_a_failure(self):
        closed = threading.Event()

        class Port(FakePort):
            def read(self, size=1):
                closed.wait(2)                      # until `stop` closes the port, as a serial read does
                raise TypeError("'NoneType' object cannot be interpreted as an integer")

            def close(self):
                super().close()
                closed.set()

        link, events, sleeps = make(Port)
        with mock.patch.object(linkmod.log, "warning") as warning:        # `assertNoLogs` needs Python 3.10
            link.start()
            self.assertTrue(wait_for(lambda: link.connected))
            link.stop()
        warning.assert_not_called()

    def test_drain_waits_for_the_queue_to_be_written_and_gives_up(self):
        gate = threading.Event()

        class Slow(FakePort):
            def write(self, data):
                gate.wait(5)
                return super().write(data)

        port = Slow()
        link, events, sleeps = make(lambda: port)
        self.assertFalse(link.drain(0.1))                           # no faceplate
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected))
            link.send("eyes.color=1")
            self.assertTrue(wait_for(lambda: link.pending() == 0))
            self.assertFalse(link.drain(0.1))                       # taken from the queue is not on the wire
            link.send("mouth.reset")
            self.assertFalse(link.drain(0.1))
            gate.set()
            self.assertTrue(link.drain(5))
            self.assertEqual(port.written, ["eyes.color=1\n", "mouth.reset\n"])
        finally:
            gate.set()
            link.stop()

    def test_a_probe_holds_the_queue_up_too(self):
        gate, probing = threading.Event(), threading.Event()
        link, events, sleeps = make(FakePort)

        def probe(port):
            probing.set()
            gate.wait(5)

        link._probe = probe
        link.start()
        try:
            self.assertTrue(probing.wait(5))
            self.assertFalse(link.drain(0.1))
            gate.set()
            self.assertTrue(link.drain(5))
        finally:
            gate.set()
            link.stop()

    def test_lines_are_written_in_order_with_a_pause_after_each(self):
        port = FakePort()
        link, events, sleeps = make(lambda: port)
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected))
            for line in ("eyes.color=1", "mouth.text=HELLO", "eyes.blink=b"):
                link.send(line)
            self.assertTrue(wait_for(lambda: len(port.written) == 3))
            self.assertEqual(port.written, ["eyes.color=1\n", "mouth.text=HELLO\n", "eyes.blink=b\n"])
            wait_for(lambda: len(sleeps) == 3)
            self.assertEqual(sleeps, [protocol.settle_seconds(l) for l in ("eyes.color=1", "mouth.text=HELLO", "eyes.blink=b")])
        finally:
            link.stop()

    def test_a_keyed_line_replaces_one_still_waiting(self):
        def never():
            raise OSError("no port yet")
        link, _, _ = make(never)
        link.send("mouth.viseme=1", key="viseme")
        link.send("eyes.blink=b")
        link.send("mouth.viseme=2", key="viseme")
        link.send("mouth.viseme=3", key="viseme")
        self.assertEqual(link.pending(), 2)
        self.assertEqual(link.drop_pending("mouth."), 1)
        self.assertEqual(link.pending(), 1)

    def test_a_line_that_is_two_commands_is_refused(self):
        link, _, _ = make(FakePort)
        for bad in ("eyes.blink=b\nsystem.reset", "a\rb"):
            with self.assertRaises(ValueError):
                link.send(bad)

    def test_the_queue_is_bounded(self):
        def never():
            raise OSError
        link, _, _ = make(never)
        for index in range(500):
            link.send("eyes.level=%d" % (index % 30 + 1))
        self.assertEqual(link.pending(), linkmod.MAX_PENDING)

    def test_the_buttons_come_through_but_an_echo_of_a_button_does_not(self):
        port = FakePort()
        link, events, _ = make(lambda: port)
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected))
            port.feed(b"Command: mouth.text=mycroft.stop\r\nCommand: volume.up\r\n")
            port.feed(b"mycroft.stop\r\nvolume.down\r\nunit.reboot\r\n")
            self.assertTrue(wait_for(lambda: events.qsize() >= 4))
            kinds = [kind for kind, _ in drain(events)]
            self.assertEqual(kinds, ["connect", protocol.BUTTON, protocol.VOLUME_DOWN, protocol.MENU])
        finally:
            link.stop()

    def test_a_line_split_across_reads_is_whole_when_it_arrives(self):
        port = FakePort()
        link, events, _ = make(lambda: port)
        link.start()
        try:
            wait_for(lambda: link.connected)
            port.feed(b"mycroft.st")
            port.feed(b"op\r")
            port.feed(b"\n")
            self.assertTrue(wait_for(lambda: any(k == protocol.BUTTON for k, _ in list(events.queue))))
        finally:
            link.stop()

    def test_a_banner_is_a_boot_and_remembers_the_firmware(self):
        port = FakePort()
        link, events, _ = make(lambda: port)
        link.start()
        try:
            wait_for(lambda: link.connected)
            port.feed(b"Mycroft Mark 1 v1.4.2 - Connected\r\n")
            self.assertTrue(wait_for(lambda: link.firmware == "1.4.2"))
            self.assertIn(protocol.BOOT, [k for k, _ in drain(events)])
        finally:
            link.stop()

    def test_a_port_that_dies_is_reopened_and_the_owner_is_told_each_time(self):
        ports = []

        def opener():
            port = FakePort()
            ports.append(port)
            return port

        link, events, _ = make(opener)
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected))
            ports[0].fail_read = True
            self.assertTrue(wait_for(lambda: len(ports) == 2 and link.connected, timeout=5.0))
            kinds = [k for k, _ in drain(events)]
            self.assertEqual(kinds.count("connect"), 2)
            self.assertIn("disconnect", kinds)
            link.send("eyes.blink=b")
            self.assertTrue(wait_for(lambda: ports[1].written == ["eyes.blink=b\n"]))
            self.assertTrue(ports[0].closed)
        finally:
            link.stop()

    def test_lines_queued_for_a_faceplate_that_has_gone_are_not_sent_to_the_next_one(self):
        calls = []

        def opener():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("not there yet")
            return FakePort()

        link, events, _ = make(opener)
        link.send("eyes.color=1")                    # queued before the port exists
        link.start()
        try:
            self.assertTrue(wait_for(lambda: link.connected, timeout=5.0))
            self.assertEqual(link.pending(), 0)
        finally:
            link.stop()

    def test_a_write_that_fails_drops_the_port(self):
        ports = []

        def opener():
            ports.append(FakePort())
            return ports[-1]

        link, events, _ = make(opener)
        link.start()
        try:
            wait_for(lambda: link.connected)
            ports[0].fail_write = True
            link.send("eyes.blink=b")
            self.assertTrue(wait_for(lambda: len(ports) == 2, timeout=5.0))
        finally:
            link.stop()

    def test_garbage_without_an_end_is_dropped_not_kept_for_ever(self):
        port = FakePort()
        link, events, _ = make(lambda: port)
        link.start()
        try:
            wait_for(lambda: link.connected)
            port.feed(b"\xff" * 3000)
            wait_for(lambda: port.in_waiting == 0)
            port.feed(b"\nmycroft.stop\n")          # the garbage ends at its first newline; the next line is clean
            self.assertTrue(wait_for(lambda: any(k == protocol.BUTTON for k, _ in list(events.queue))))
        finally:
            link.stop()

    def test_a_silent_faceplate_is_pinged_and_then_reported_once(self):
        clock = Clock()
        port = FakePort()
        link, events, _ = make(lambda: port, clock)
        link.start()
        try:
            wait_for(lambda: link.connected)
            drain(events)
            clock.t += linkmod.PING_AFTER + 1
            self.assertTrue(wait_for(lambda: "system.version\n" in port.written, timeout=4.0))
            clock.t += linkmod.SILENT_AFTER
            self.assertTrue(wait_for(lambda: any(k == "silent" for k, _ in list(events.queue)), timeout=4.0))
            clock.t += 5
            import time
            time.sleep(1.3)
            silent = [k for k, _ in drain(events) if k == "silent"]
            self.assertEqual(len(silent), 1)              # not again for five minutes
        finally:
            link.stop()

    def test_stop_returns_promptly(self):
        import time
        link, _, _ = make(FakePort)
        link.start()
        wait_for(lambda: link.connected)
        started = time.monotonic()
        link.stop()
        self.assertLess(time.monotonic() - started, 3.0)


class FastLinkTests(unittest.TestCase):
    def start(self, face, **kw):
        events = queue.Queue()
        self.sleeps = []
        kw.setdefault("allow_fast", True)
        kw.setdefault("revert_seconds", 0.3)
        link = linkmod.FaceplateLink(lambda: face, events, sleep=self.sleeps.append, ack_timeout=0.15,
                                     probe_seconds=0.15, **kw)
        link.start()
        self.addCleanup(link.stop)
        return link, events

    def fast(self, revert=None, **kw):
        if revert is not None:
            kw["revert_seconds"] = revert
        face = Faceplate15()
        link, events = self.start(face, **kw)
        self.assertTrue(wait_for(lambda: link.fast), face.heard)
        return face, link, events

    def test_new_firmware_is_moved_to_the_fast_line_and_not_waited_for_by_guess(self):
        face, link, _ = self.fast()
        self.assertEqual((face.rate, face.baudrate, face.echo), (protocol.FAST_BAUD, protocol.FAST_BAUD, False))
        del self.sleeps[:]
        lines = ["eyes.color=%d" % n for n in range(20)]
        for line in lines:
            link.send(line)
        self.assertTrue(wait_for(lambda: face.heard[-1] == lines[-1]))
        self.assertEqual([l for l in face.heard if l.startswith("eyes.")], lines)
        self.assertEqual((self.sleeps, link.resends), ([], 0))

    def test_stock_firmware_stays_as_it_was(self):
        face = Faceplate15(version="1.4.3")
        link, events = self.start(face)
        link.send("eyes.color=1")
        self.assertTrue(wait_for(lambda: "eyes.color=1" in face.heard))
        time.sleep(0.4)
        self.assertFalse(link.fast)
        self.assertEqual([l for l in face.heard if l.startswith(("system.echo", "system.baud"))], [])
        self.assertTrue(wait_for(lambda: protocol.settle_seconds("eyes.color=1") in self.sleeps), self.sleeps)

    def test_the_fast_line_can_be_refused_by_the_settings(self):
        face = Faceplate15()
        link, _ = self.start(face, allow_fast=False)
        link.send("system.version")
        self.assertTrue(wait_for(lambda: face.heard == ["system.version"]))
        time.sleep(0.3)
        self.assertEqual((link.fast, face.heard), (False, ["system.version"]))

    def test_a_lost_or_cut_command_is_sent_again(self):
        face, link, _ = self.fast()
        face.lose.append("eyes.color=5")
        face.miscount.append("mouth.text=HELLO")
        link.send("eyes.color=5")
        link.send("mouth.text=HELLO")
        link.send("eyes.color=6")
        self.assertTrue(wait_for(lambda: "eyes.color=6" in face.heard))
        self.assertEqual([l for l in face.heard if not l.startswith("system.")], ["eyes.color=5", "mouth.text=HELLO", "mouth.text=HELLO", "eyes.color=6"])
        self.assertEqual((link.resends, link.fallbacks, link.fast), (2, 0, True))

    def test_a_faceplate_that_restarted_is_found_again_and_drawn_again(self):
        face, link, events = self.fast()
        drain(events)
        face.restart()                              # its banner is noise to a port at 38400
        link.send("eyes.color=7")
        self.assertTrue(wait_for(lambda: link.fallbacks == 1 and link.fast, 4.0), face.heard)
        self.assertIn("connect", [kind for kind, _ in drain(events)])
        self.assertGreaterEqual(link.lost, 1)
        link.send("eyes.color=8")
        self.assertTrue(wait_for(lambda: "eyes.color=8" in face.heard))

    def test_a_deaf_faceplate_is_left_to_give_the_line_up(self):
        face, link, events = self.fast()
        drain(events)
        face.deaf = True
        link.send("eyes.color=9")
        self.assertTrue(wait_for(lambda: link.fallbacks == 1, 4.0))
        face.restart()
        self.assertTrue(wait_for(lambda: "connect" in [kind for kind, _ in list(events.queue)], 4.0))
        link.send("system.version")                    # what the owner does when it draws again
        self.assertTrue(wait_for(lambda: link.fast and face.rate == protocol.FAST_BAUD, 4.0), face.heard)

    def test_a_faceplate_left_on_the_fast_line_is_found_there(self):
        face = Faceplate15()
        face.rate, face.echo = protocol.FAST_BAUD, False
        link, events = self.start(face)
        self.assertTrue(wait_for(lambda: link.fast), face.heard)
        self.assertTrue(wait_for(lambda: link.firmware == "1.5.0"))
        self.assertNotIn("system.echo=0", face.heard)

    def test_a_killed_daemons_faceplate_is_found_despite_the_rubbish_in_its_line(self):
        face = Faceplate15()
        face.rate, face.echo = protocol.FAST_BAUD, False
        link, events = self.start(face)                 # the question at 9600 leaves rubbish in the faceplate's line
        self.assertTrue(wait_for(lambda: link.fast and link.firmware == "1.5.0"), face.heard)
        self.assertEqual(link.fallbacks, 0)

    def test_a_restarted_faceplate_is_heard_without_waiting_for_it_to_give_up(self):
        face, link, events = self.fast(revert=30.0)     # waiting that long would fail the test
        drain(events)
        face.restart()
        link.send("eyes.color=7")
        self.assertTrue(wait_for(lambda: link.fallbacks == 1 and link.fast, 5.0), face.heard)

    def test_a_command_given_up_on_has_everything_drawn_again(self):
        face, link, events = self.fast()
        drain(events)
        face.lose.extend(["eyes.color=3", "eyes.color=3"])
        link.send("eyes.color=3")
        self.assertTrue(wait_for(lambda: "redraw" in [kind for kind, _ in list(events.queue)], 4.0))
        self.assertEqual((link.fast, link.fallbacks), (True, 0))
        self.assertEqual(link.lost, 1)                           # counted, for whoever waits for it to be shown

    def test_a_late_answer_is_not_taken_for_the_next_commands(self):
        face, link, _ = self.fast()
        face.late.append("eyes.color=1")                # answered only when the line is sent again
        link.send("eyes.color=1")
        self.assertTrue(wait_for(lambda: link.resends == 1))
        face.lose.append("eyes.color=2")                # the same length: a stray answer would hide the loss
        link.send("eyes.color=2")
        self.assertTrue(wait_for(lambda: "eyes.color=2" in face.heard, 4.0), face.heard)
        self.assertEqual(link.resends, 2)

    def test_the_fast_line_is_tried_again_by_itself(self):
        was = linkmod.UPGRADE_RETRY, linkmod.UPGRADE_CHECK
        linkmod.UPGRADE_RETRY, linkmod.UPGRADE_CHECK = 0.3, 0.3
        self.addCleanup(lambda: (setattr(linkmod, "UPGRADE_RETRY", was[0]), setattr(linkmod, "UPGRADE_CHECK", was[1])))
        face = Faceplate15()
        face.lose.append("system.echo=0")               # busy (its factory test, say) at the first try
        link, events = self.start(face)
        self.assertTrue(wait_for(lambda: link.fast, 5.0), face.heard)
        self.assertIn("redraw", [kind for kind, _ in drain(events)])

    def test_stopping_puts_the_faceplate_back_on_the_usual_line(self):
        face, link, _ = self.fast()
        link.stop()
        self.assertEqual((face.rate, face.echo), (9600, True))

    def test_a_quiet_fast_line_is_spoken_to(self):
        was, linkmod.FAST_PING = linkmod.FAST_PING, 0.5
        self.addCleanup(setattr, linkmod, "FAST_PING", was)
        face, link, _ = self.fast()
        before = face.heard.count("system.ping")
        self.assertTrue(wait_for(lambda: face.heard.count("system.ping") > before, 4.0))

    def test_a_mouth_brightness_waiting_is_not_dropped_with_the_pictures(self):
        link = linkmod.FaceplateLink(FakePort, queue.Queue())
        for line in ("mouth.level=3", "mouth.speed=110", "mouth.text=OLD", "weather.display=1,x=2,AA"):
            link.send(line)
        link.drop_pending("mouth.")
        self.assertEqual([item[1] for item in link._pending], ["mouth.level=3", "mouth.speed=110", "weather.display=1,x=2,AA"])


if __name__ == "__main__":
    unittest.main()
