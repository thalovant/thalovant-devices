import queue
import threading
import unittest
from unittest import mock

from tests.fakes import FakePort, wait_for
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


if __name__ == "__main__":
    unittest.main()
