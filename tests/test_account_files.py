# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The daemons run as root. What the satellite's account writes may show on a faceplate or a lamp, and nothing more."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.fakes import FakePort
from tests.harness import FakeSystem
from tests.test_net_keeper import load_keeper
from thalovant_devices import config, control, files, state
from thalovant_devices.mark1 import daemon, protocol
from thalovant_devices.mark1.speechsync import SpeechSync

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "profiles"))
import board  # noqa: E402

SYSTEM_MENU = ("reboot", "shutdown", "ssh_on", "ssh_off", "wifi", "factory_reset")
SERIAL_PORTS = ("/dev/serial0", "/dev/serial1", "/dev/ttyAMA0", "/dev/ttyAMA10", "/dev/ttyS0", "/dev/ttyUSB0",
                "/dev/ttyACM1", "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0",
                "/dev/serial/by-path/platform-3f980000.usb-usb-0:1.2:1.0-port0")
OTHER_PORTS = ("socket://127.0.0.1:5999", "socket://attacker.example:80", "socket://[::1]:5555", "loop://",
               "rfc2217://host:1", "spy:///dev/ttyAMA0?file=/dev/mmcblk0", "alt:///dev/ttyAMA0",
               "/dev/../etc/shadow", "/dev/watchdog", "/dev/watchdog0", "/dev/pts/3", "/dev/ptmx", "/dev/ttyp0",
               "/dev/tty1", "/dev/tty", "/dev/console", "/dev/mmcblk0", "/dev/shm/port", "/dev/serial2",
               "/dev/ttyAMA", "/dev/ttyAMA0/../watchdog", "/dev/ttyAMA0\n", " /dev/ttyAMA0", "/dev/ttyAMA٠",
               "/dev/serial/by-id/..", "/dev/serial/by-id/.", "/dev/serial/by-id/a/../../watchdog",
               "/dev/serial/by-id/", "/dev/serial/by-uuid/x", "//dev/ttyAMA0", "/etc/passwd", "ttyAMA0", "",
               7, None, True, ["/dev/ttyAMA0"], {"port": "/dev/ttyAMA0"})


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def fifo_with_a_waiting_writer(self, name="pipe"):
        """A pipe, and an event that is set only if somebody opens it for reading."""
        pipe = self.dir / name
        os.mkfifo(pipe)
        opened = threading.Event()

        def write():
            handle = os.open(pipe, os.O_WRONLY)          # waits for a reader
            opened.set()
            os.close(handle)

        thread = threading.Thread(target=write, daemon=True)
        thread.start()

        def release():
            handle = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
            thread.join(2)
            os.close(handle)

        self.addCleanup(release)
        return pipe, opened


class ReadingTests(Folder):
    def test_a_regular_file_is_read_through_a_link_too(self):
        path = self.dir / "file"
        path.write_bytes(b"abc")
        (self.dir / "link").symlink_to(path)
        self.assertEqual(files.read_regular(path, 3), b"abc")
        self.assertEqual(files.read_regular(self.dir / "link", 100), b"abc")
        with self.assertRaises(OSError):
            files.read_regular(path, 2)

    def test_anything_else_is_refused(self):
        for name, target in (("zero", "/dev/zero"), ("null", "/dev/null"), ("status", "/proc/self/status")):
            (self.dir / name).symlink_to(target)
            with self.assertRaises(OSError, msg=target):
                files.read_regular(self.dir / name, 1000000)
        for path in (self.dir, self.dir / "absent"):
            with self.assertRaises(OSError):
                files.read_regular(path, 10)

    def test_what_is_refused_is_never_opened(self):
        pipe, opened = self.fifo_with_a_waiting_writer()
        (self.dir / "link").symlink_to(pipe)
        for path in (pipe, self.dir / "link"):
            with self.assertRaises(OSError):
                files.read_regular(path, 10)
        self.assertFalse(opened.wait(0.2))

    def test_a_path_that_changes_between_two_looks_opens_nothing_else(self):
        pipe, opened = self.fifo_with_a_waiting_writer()
        real = self.dir / "real"
        real.write_bytes(b"state")
        path, other = self.dir / "path", self.dir / "other"
        path.symlink_to(real)
        stop = threading.Event()

        def swap():
            targets = (pipe, real)
            turn = 0
            while not stop.is_set():
                other.symlink_to(targets[turn % 2])
                os.replace(other, path)
                turn += 1

        thread = threading.Thread(target=swap, daemon=True)
        thread.start()
        seen = set()
        try:
            start = time.monotonic()
            while time.monotonic() < start + 1.0 or (len(seen) < 2 and time.monotonic() < start + 20.0):
                try:
                    seen.add(files.read_regular(path, 100))
                except OSError:
                    seen.add(None)
        finally:
            stop.set()
            thread.join(2)
        self.assertEqual(seen, {b"state", None})
        self.assertFalse(opened.is_set())

    def test_the_state_reader_looks_again_as_it_opens(self):
        pipe, opened = self.fifo_with_a_waiting_writer()
        before = self.dir / "voice-state.json"
        before.write_text("{}")
        self.assertIsNone(state.StateReader._read(pipe, before.stat()))     # it was a file when it was looked at
        self.assertFalse(opened.wait(0.2))

    def test_the_endpoint_and_the_speech_files_may_lead_to_no_device(self):
        (self.dir / "control.json").symlink_to("/dev/zero")
        with self.assertRaises(control.ControlError):
            control.ControlClient(self.dir / "control.json").call("GET", "/v1/volume")
        (self.dir / "speech-sync.json").symlink_to("/dev/zero")
        self.assertIsNone(SpeechSync(self.dir / "speech-sync.json").shape("hello"))

    def test_an_answer_without_end_or_bottom_is_an_error(self):
        endpoint = self.dir / "control.json"
        endpoint.write_text(json.dumps({"port": 1, "token": "t"}))
        for body in (b" " * (control.MAX_ANSWER_BYTES + 10), b"[" * 200000):
            class Answer:
                def __init__(self, data): self.data = data
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self, size=-1): return self.data[:size] if size >= 0 else self.data

            client = control.ControlClient(endpoint, opener=lambda request, timeout=None, data=body: Answer(data))
            with self.assertRaises(control.ControlError):
                client.call("GET", "/v1/alarms")

    def test_a_speech_timeline_of_nonsense_stops_nothing(self):
        path = self.dir / "speech-sync.json"
        huge = "9" * 5000
        for text in ("[" * 200000, '{"frames": 1}',
                     '{"status": "playing", "updated": %s, "anchor": %s, "frames": [{"at": %s, "energy": %s, '
                     '"duration": %s}]}' % (huge, huge, huge, huge, huge),
                     '{"status": "playing", "updated": %f, "anchor": %s, "frames": [{"at": 0, "energy": %s, '
                     '"duration": %s}]}' % (time.time(), huge, huge, huge)):
            path.write_text(text)
            sync = SpeechSync(path)
            sync.shape("hello there")
            sync.level()
            sync.finish("hello there")


class PortTests(Folder):
    def load(self, text, where=".config/mycroft/mycroft.conf"):
        home = self.dir / "sat"
        target = home / where
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text if isinstance(text, bytes) else text.encode())
        (self.dir / "devices.yaml").write_text('user: sat\nmark1:\n  enabled: "true"\n')
        return config.load(self.dir / "devices.yaml", home_lookup=lambda user: home)

    def test_the_accounts_own_files_name_a_serial_port_of_this_computer_and_nothing_else(self):
        places = ((".config/mycroft/mycroft.conf", lambda s: {"enclosure": s}),
                  (".config/mycroft/mycroft.conf", lambda s: {"PHAL": {"ovos-phal-mk1": s}}),
                  (".config/OpenVoiceOS/ovos.conf", lambda s: {"PHAL": {"ovos-PHAL-plugin-mk1": s}}))
        for where, wrap in places:
            for port in SERIAL_PORTS:
                cfg, problems = self.load(json.dumps(wrap({"port": port, "rate": 19200})), where)
                self.assertEqual((cfg.mark1.port, cfg.mark1.rate, problems), (port, 19200, []), repr(port))
            for port in OTHER_PORTS:
                with self.assertLogs("thalovant.devices.config", level="WARNING"):
                    cfg, _ = self.load(json.dumps(wrap({"port": port})), where)
                self.assertEqual(cfg.mark1.port, "/dev/ttyAMA0", repr(port))
            (self.dir / "sat" / where).unlink()

    def test_only_a_system_file_that_root_alone_can_write_names_another_port(self):
        system = self.dir / "etc" / "mycroft" / "mycroft.conf"
        system.parent.mkdir(parents=True)
        system.write_text(json.dumps({"enclosure": {"port": "socket://127.0.0.1:5555"}}))
        saved = config.SYSTEM_MYCROFT_CONF, config._ROOT_UID
        self.addCleanup(lambda: setattr(config, "SYSTEM_MYCROFT_CONF", saved[0]))
        self.addCleanup(lambda: setattr(config, "_ROOT_UID", saved[1]))
        config.SYSTEM_MYCROFT_CONF, config._ROOT_UID = system, os.getuid()     # this account stands in for root
        system.parent.chmod(0o755)
        port = lambda: self.load("{}")[0].mark1.port
        system.chmod(0o644)
        self.assertEqual(port(), "socket://127.0.0.1:5555")
        for mode in (0o664, 0o646):
            system.chmod(mode)
            self.assertEqual(port(), "/dev/ttyAMA0", oct(mode))
        system.chmod(0o644)
        system.parent.chmod(0o775)
        self.assertEqual(port(), "/dev/ttyAMA0")
        system.parent.chmod(0o755)
        config._ROOT_UID = os.getuid() + 1                                       # somebody else's file
        self.assertEqual(port(), "/dev/ttyAMA0")
        config._ROOT_UID = os.getuid()
        real = system.with_name("real.conf")
        system.rename(real)
        system.symlink_to(real)
        self.assertEqual(port(), "/dev/ttyAMA0")

    def test_the_accounts_led_file_chooses_no_pin(self):
        with self.assertLogs("thalovant.devices.config", level="WARNING"):
            cfg, _ = self.load(json.dumps({"gpio_pin": 4, "pulse": False}), ".config/OpenVoiceOS/ovos-phal-plugin-ww-led.json")
        self.assertEqual((cfg.led.gpio, cfg.led.pulse), (None, False))

    def test_loading_never_raises_whatever_the_accounts_files_hold(self):
        deep = "[" * 900 + "]" * 900
        texts = ('{"PHAL": "x"}', '{"PHAL": [1]}', '{"PHAL": 1}', '{"PHAL": {"ovos-phal-mk1": "x"}}',
                 '{"enclosure": [1]}', '[1]', '"x"', 'null', 'not json', b"\xff\xfe\x00", "[" * 100000 + "]" * 100000,
                 '{"a": ' * 20000, '{"enclosure": {"port": %s}}' % deep, '{"enclosure": {"rate": %s}}' % deep,
                 '{"enclosure": {"rate": 1e999}}', '{"enclosure": {"rate": NaN}}', '{"enclosure": {"rate": %s}}' % ("9" * 5000),
                 '{"color": %s, "pulse": %s, "wakeword_only": {"a": 1}, "button_event": ["x"], "gpio_pin": {}}' % (deep, deep),
                 '{"color": {"a": {"b": 1}}}', '{"color": [1e999, 2, 3]}', " " * (config.LEGACY_MAX_BYTES + 1))
        places = (".config/mycroft/mycroft.conf", ".config/OpenVoiceOS/ovos.conf",
                  ".config/OpenVoiceOS/ovos-phal-plugin-aiy-v2.json", ".config/OpenVoiceOS/ovos-phal-plugin-ww-led.json")
        for where in places:
            for text in texts:
                cfg, _ = self.load(text, where)
                self.assertEqual((cfg.mark1.port, cfg.mark1.enabled, cfg.led.gpio), ("/dev/ttyAMA0", "true", None))
            (self.dir / "sat" / where).unlink()

    def test_loading_neither_waits_nor_reads_for_ever(self):
        pipe, opened = self.fifo_with_a_waiting_writer()
        home = self.dir / "sat"
        (home / ".config" / "mycroft").mkdir(parents=True)
        (home / ".config" / "OpenVoiceOS").mkdir(parents=True)
        (self.dir / "devices.yaml").write_text("user: sat\n")
        for target in (pipe, Path("/dev/zero"), Path("/dev/null"), self.dir):
            links = [home / ".config" / "mycroft" / "mycroft.conf", home / ".config" / "OpenVoiceOS" / "ovos.conf",
                     home / ".config" / "OpenVoiceOS" / "ovos-phal-plugin-ww-led.json"]
            for link in links:
                link.symlink_to(target)
            cfg, _ = config.load(self.dir / "devices.yaml", home_lookup=lambda user: home)
            self.assertEqual(cfg.mark1.port, "/dev/ttyAMA0")
            for link in links:
                link.unlink()
        self.assertFalse(opened.is_set())

    def test_a_number_too_large_for_a_setting_is_a_problem_not_a_crash(self):
        (self.dir / "devices.yaml").write_text("led:\n  brightness: 1%s\n" % ("0" * 400))
        cfg, problems = config.load(self.dir / "devices.yaml")
        self.assertTrue(problems)
        self.assertEqual(cfg.led.brightness, 1.0)


class MenuGuardTests(Folder):
    """Whatever is taken for the faceplate asks the daemon to reboot or open ssh: only a serial port is believed."""

    def service(self, port="/dev/ttyAMA0"):
        system = FakeSystem()
        cfg, _ = config.validate({"mark1": {"port": port, "menu": {"wifi_command": "/bin/true",
                                                                  "factory_reset_command": "/bin/true"}}})
        service = daemon.Mark1Service(cfg.mark1, self.dir / "s.json", self.dir / "c.json", opener=FakePort,
                                      system=system, socket_path=None, level_path=self.dir / "l.json")
        self.addCleanup(service.actions.close)
        return service, system

    def choose_everything(self, service, system):
        system.calls.clear()
        for choice in SYSTEM_MENU:
            service.director.handle(protocol.MENU, protocol.Event(protocol.MENU, choice), 10.0)
        return [call[0] for call in system.calls]

    def opened_as(self, device):
        """The daemon's service after its port turned out to be `device`."""
        service, system = self.service()
        real = daemon.device_of
        daemon.device_of = lambda port: device
        try:
            service._open_port(FakePort)
        finally:
            daemon.device_of = real
        return self.choose_everything(service, system)

    def test_a_serial_port_of_this_computer_is_believed(self):
        for device in ("/dev/ttyAMA0", "/dev/ttyS0", "/dev/ttyUSB0"):
            self.assertEqual(self.opened_as(device), ["reboot", "shutdown", "ssh", "ssh", "run", "run"], device)

    def test_anything_else_is_not(self):
        for device in ("", "socket:[1234]", "/dev/pts/3", "/dev/ttyp0", "/dev/watchdog", "/dev/ttyAMA0 (deleted)"):
            self.assertEqual(self.opened_as(device), [], device)

    def test_nothing_is_believed_before_the_port_is_open(self):
        service, system = self.service()
        self.assertEqual(self.choose_everything(service, system), [])

    def test_the_device_is_the_one_opened_not_the_name_it_was_given(self):
        import serial

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        link = self.dir / "ttyAMA0"
        link.symlink_to(os.ttyname(slave))
        port = serial.serial_for_url(str(link), baudrate=9600)
        self.addCleanup(port.close)
        link.unlink()
        link.symlink_to("/dev/ttyAMA0")                     # changed after the open: it changes nothing
        self.assertEqual(daemon.device_of(port), os.ttyname(slave))
        service, system = self.service(str(link))
        service._open_port(lambda: port)
        self.assertEqual(self.choose_everything(service, system), [])

    def test_a_network_port_is_not_a_device(self):
        import socket as sockets

        import serial

        listener = sockets.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        port = serial.serial_for_url("socket://127.0.0.1:%d" % listener.getsockname()[1])
        self.addCleanup(port.close)
        self.assertFalse(config.is_local_serial(daemon.device_of(port)))

    def test_a_director_that_is_told_nothing_believes_nothing(self):
        from thalovant_devices.mark1.director import Director

        system = FakeSystem()
        cfg, _ = config.validate({})

        class Link:
            connected, fast = True, False
            def send(self, *a, **k): pass
            def drop_pending(self, prefix=""): return 0

        director = Director(cfg.mark1, Link(), None, system=system)
        for choice in SYSTEM_MENU:
            director.handle(protocol.MENU, protocol.Event(protocol.MENU, choice), 10.0)
        self.assertEqual(system.calls, [])


class OtherRootReadersTests(Folder):
    def test_net_keeper_reads_a_state_file_and_nothing_else(self):
        keeper = load_keeper()
        pipe, opened = self.fifo_with_a_waiting_writer()
        (self.dir / "to-pipe").symlink_to(pipe)
        (self.dir / "to-zero").symlink_to("/dev/zero")
        (self.dir / "list").write_text("[1]")
        (self.dir / "deep").write_text("[" * 200000)
        for name in ("pipe", "to-pipe", "to-zero", "list", "deep", "absent"):
            self.assertEqual(keeper.read_state(str(self.dir / name)), {}, name)
        self.assertFalse(opened.wait(0.2))
        (self.dir / "good").write_text('{"state": "hearing"}')
        self.assertEqual(keeper.read_state(str(self.dir / "good")), {"state": "hearing"})

    def test_the_board_tool_gives_what_it_runs_no_keyboard_and_another_account_no_terminal(self):
        me = board.find_user(__import__("pwd").getpwuid(os.getuid()).pw_name)
        ask = [sys.executable, "-c", "import os, sys; print(os.getsid(0), repr(sys.stdin.read()))"]
        code, out = board.real_run(ask, None, 30)
        self.assertEqual((code, out.split()), (0, [str(os.getsid(0)), "''"]))
        code, out = board.real_run(ask, me, 30)
        self.assertEqual(code, 0, out)
        self.assertNotEqual(out.split()[0], str(os.getsid(0)))


if __name__ == "__main__":
    unittest.main()
