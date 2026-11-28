# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
import io
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError

from tests.fakes import wait_for
from tests.harness import doc

RINGING = {"ringing": {"kind": "alarm", "id": "a", "label": "", "due": 1, "repeat": None, "state": "ringing"},
           "next": None, "paused": False}
from thalovant_devices import config, control, state


class Mono:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "voice-state.json"
        self.mono = Mono()
        self.wall = Mono()
        self.wall.t = 5000.0
        self.reader = state.StateReader(self.path, monotonic=self.mono, wall=self.wall)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, document):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(document))
        os.replace(tmp, self.path)

    def test_no_file_is_down(self):
        snap = self.reader.poll()
        self.assertFalse(snap.alive)
        self.assertEqual(snap.state, "down")

    def test_a_live_file_is_read(self):
        self.write(doc("hearing", volume={"level": 40, "muted": False, "percent": 40}))
        os.utime(self.path, (self.wall.t, self.wall.t))
        snap = self.reader.poll()
        self.assertTrue(snap.alive)
        self.assertEqual((snap.state, snap.volume_percent, snap.hub_connected), ("hearing", 40, True))

    def test_a_file_that_stops_changing_is_a_dead_satellite(self):
        self.write(doc())
        os.utime(self.path, (self.wall.t, self.wall.t))
        self.assertTrue(self.reader.poll().alive)
        self.mono.t += state.FRESH_SECONDS - 1
        self.assertTrue(self.reader.poll().alive)
        self.mono.t += 2
        snap = self.reader.poll()
        self.assertFalse(snap.alive)
        self.assertEqual(snap.state, "down")
        self.write(doc("speaking"))                      # the heartbeat comes back
        self.assertTrue(self.reader.poll().alive)

    def test_a_wall_clock_with_no_idea_of_the_date_does_not_make_a_live_satellite_dead(self):
        # A Mark 1 has no battery clock: it boots in the past, and the file's mtime is "from the future".
        self.write(doc())
        os.utime(self.path, (self.wall.t + 10 * 86400, self.wall.t + 10 * 86400))
        self.assertTrue(self.reader.poll().alive)

    def test_a_file_left_behind_long_ago_is_dead_at_first_sight(self):
        for age in (3600, 400 * 86400):                    # an hour, and a year
            self.write(doc("hearing", alarms=RINGING))
            os.utime(self.path, (self.wall.t - age, self.wall.t - age))
            reader = state.StateReader(self.path, monotonic=self.mono, wall=self.wall)
            snap = reader.poll()
            self.assertFalse(snap.alive)
            self.assertEqual(snap.state, "down")

    def test_a_dead_or_stopping_satellite_is_ringing_nothing(self):
        # It died (or stopped: `close()` writes state=down) with an alarm ringing.
        self.write(doc("speaking", alarms=RINGING, display={"current": {"kind": "text", "title": "x"}},
                       notifications={"count": 1, "unread": 1, "items": [{"id": "n"}]}))
        os.utime(self.path, (self.wall.t, self.wall.t))
        self.assertIsNotNone(self.reader.poll().alarm_ringing)
        self.mono.t += state.FRESH_SECONDS + 5
        snap = self.reader.poll()
        self.assertEqual((snap.state, snap.alarm_ringing, snap.card, snap.unread, snap.notifications), ("down", None, None, 0, ()))
        self.write(doc("down", alarms=RINGING))
        snap = self.reader.poll()
        self.assertTrue(snap.alive)
        self.assertEqual((snap.state, snap.alarm_ringing), ("down", None))

    def test_a_document_nested_far_too_deep_is_nothing_not_an_exception(self):
        self.path.write_text("[" * 200000 + "]" * 200000)
        self.assertEqual(self.reader.poll().state, "down")
        self.assertEqual(self.reader.poll().state, "down")

    def test_an_unreadable_file_is_not_read_again_until_it_changes(self):
        self.path.write_text("{broken")
        reads = []
        real = self.reader._read
        self.reader._read = lambda p, i: (reads.append(1), real(p, i))[1]
        for _ in range(5):
            self.reader.poll()
        self.assertEqual(len(reads), 1)

    def test_a_fifo_is_not_a_state_file(self):
        fifo = Path(self.tmp.name) / "fifo.json"
        os.mkfifo(fifo)
        reader = state.StateReader(fifo, monotonic=self.mono, wall=self.wall)
        self.assertEqual(reader.poll().state, "down")             # and it does not block

    def test_the_reader_follows_a_path_that_moves(self):
        other = Path(self.tmp.name) / "other.json"
        where = [self.path]
        reader = state.StateReader(lambda: where[0], monotonic=self.mono, wall=self.wall)
        self.assertEqual(reader.poll().state, "down")
        other.write_text(json.dumps(doc("thinking")))
        os.utime(other, (self.wall.t, self.wall.t))
        where[0] = other
        self.assertEqual(reader.poll().state, "thinking")

    def test_a_damaged_file_keeps_what_was_known_and_never_raises(self):
        self.write(doc("thinking"))
        os.utime(self.path, (self.wall.t, self.wall.t))
        self.assertEqual(self.reader.poll().state, "thinking")
        for junk in ("{not json", "[]", "null", "", '{"state": 7}'):
            time.sleep(0.01)
            self.path.write_text(junk)
            snap = self.reader.poll()
            self.assertIn(snap.state, state.STATES)

    def test_the_wrong_types_are_absent_not_errors(self):
        self.write({"state": "listening", "hub": "x", "volume": {"percent": "loud"}, "alarms": [], "display": 3,
                    "notifications": {"items": "no", "unread": -4}, "languages": "en", "clock": "weird"})
        os.utime(self.path, (self.wall.t, self.wall.t))
        snap = self.reader.poll()
        self.assertEqual(snap.state, "listening")
        self.assertIsNone(snap.volume_percent)
        self.assertIsNone(snap.card)
        self.assertEqual((snap.unread, snap.languages, snap.clock, snap.notifications), (0, (), None, ()))

    def test_an_unknown_state_is_down_and_volume_is_clamped(self):
        self.assertEqual(state.parse({"state": "dancing"}).state, "down")
        self.assertEqual(state.parse({"state": "listening", "volume": {"percent": 250}}).volume_percent, 100)

    def test_the_serial_moves_only_when_the_state_does(self):
        self.write(doc("listening"))
        os.utime(self.path, (self.wall.t, self.wall.t))
        first = self.reader.poll().state_serial
        self.assertEqual(self.reader.poll().state_serial, first)
        time.sleep(0.01)
        self.write(doc("listening", turns=1))
        self.assertEqual(self.reader.poll().state_serial, first)
        time.sleep(0.01)
        self.write(doc("hearing"))
        self.assertEqual(self.reader.poll().state_serial, first + 1)

    def test_a_huge_file_is_not_read(self):
        self.path.write_text(json.dumps({"state": "listening", "pad": "x" * (state.MAX_BYTES + 10)}))
        snap = self.reader.poll()
        self.assertEqual(snap.state, "down")


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg, problems = config.validate(None)
        self.assertEqual(problems, [])
        self.assertEqual(cfg.mark1.port, "/dev/ttyAMA0")
        self.assertEqual(cfg.mark1.eyes.color, (125, 143, 255))
        self.assertEqual(cfg.mark1.messages.replies, "short")
        self.assertEqual(cfg.aiy.button_gpio, 23)
        self.assertIsNone(cfg.led.gpio)
        self.assertEqual(cfg.mark1.mouth.idle, "blank")

    def test_values_are_taken_and_wrong_ones_are_named_and_defaulted(self):
        cfg, problems = config.validate({
            "mark1": {"port": "/dev/ttyUSB0", "rate": "fast", "eyes": {"color": "#ff0000", "level": 99},
                      "night": {"start": "25:00"}, "mouth": {"idle": "clock"}, "bogus": 1},
            "led": {"gpio": 17, "pulse": "yes"},
            "aiy": {"color": "purple", "brightness": 2.5},
        })
        self.assertEqual(cfg.mark1.port, "/dev/ttyUSB0")
        self.assertEqual(cfg.mark1.rate, 9600)
        self.assertEqual(cfg.mark1.eyes.color, (255, 0, 0))
        self.assertEqual(cfg.mark1.eyes.level, 30)
        self.assertEqual(cfg.mark1.night.start, "22:00")
        self.assertEqual(cfg.mark1.mouth.idle, "clock")
        self.assertEqual(cfg.led.gpio, 17)
        self.assertTrue(cfg.led.pulse)
        self.assertEqual(cfg.aiy.color, (255, 0, 255))
        self.assertEqual(cfg.aiy.brightness, 1.0)
        text = "\n".join(problems)
        for name in ("mark1.rate", "mark1.eyes.level", "mark1.night.start", "mark1.bogus", "led.pulse", "aiy.brightness"):
            self.assertIn(name, text)

    def test_yaml_booleans_and_sexagesimal_times_are_understood(self):
        # Unquoted `false` and `22:30` are not strings in YAML 1.1.
        import yaml
        raw = yaml.safe_load("mark1:\n  enabled: false\n  night:\n    start: 22:30\n    end: 6:00\naiy:\n  enabled: true\n")
        cfg, problems = config.validate(raw)
        self.assertEqual(problems, [])
        self.assertEqual((cfg.mark1.enabled, cfg.aiy.enabled, cfg.mark1.night.start, cfg.mark1.night.end), ("false", "true", "22:30", "06:00"))

    def test_a_section_with_every_line_commented_out_does_not_wipe_the_ovos_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "pi"
            (home / ".config" / "OpenVoiceOS").mkdir(parents=True)
            (home / ".config" / "OpenVoiceOS" / "ovos-phal-plugin-ww-led.json").write_text(json.dumps({"gpio_pin": 25, "pulse": False}))
            path = Path(tmp) / "devices.yaml"
            path.write_text("user: pi\nled:\n  # gpio: 25\nmark1:\n")        # `led:` and `mark1:` are null
            cfg, problems = config.load(path, home_lookup=lambda u: home)
            self.assertEqual((problems, cfg.led.gpio, cfg.led.pulse), ([], 25, False))

    def test_a_user_that_cannot_exist_is_not_an_exception(self):
        self.assertIsNone(config._home_of("bad\x00name"))
        self.assertIsNone(config._home_of("no-such-account-here"))

    def test_the_locator_finds_a_satellite_that_appears_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "a"
            found = []
            clock = Mono()
            cfg, _ = config.validate({})
            where = config.Locator(cfg, monotonic=clock, discover=lambda: found[0] if found else None)
            self.assertEqual(where.state_path().parent, Path("/var/lib/thalovant/state/thalovant"))
            first.mkdir()
            (first / "voice-state.json").write_text("{}")
            found.append(first)
            self.assertNotEqual(where.state_path().parent, first)           # not looked for again at once
            clock.t += config.Locator.RETRY_SECONDS + 1
            self.assertEqual(where.state_path().parent, first)
            self.assertEqual(where.control_path(), first / "control.json")

    def test_a_section_of_the_wrong_kind_is_reported(self):
        cfg, problems = config.validate({"mark1": "yes", "led": [1]})
        self.assertEqual(cfg.mark1.port, "/dev/ttyAMA0")
        self.assertEqual(len(problems), 2)
        cfg, problems = config.validate(["not", "a", "mapping"])
        self.assertEqual(cfg.mark1.rate, 9600)
        self.assertTrue(problems)

    def test_colours(self):
        self.assertEqual(config.parse_colour("GREEN"), (0, 255, 0))
        self.assertEqual(config.parse_colour("#0a0B0c"), (10, 11, 12))
        self.assertEqual(config.parse_colour([1, 2, 3]), (1, 2, 3))
        for bad in ("#12", "nothing", [1, 2], [1, 2, 300], 7, True, "eval('x')"):
            with self.assertRaises(ValueError):
                config.parse_colour(bad)

    def test_load_reads_yaml_and_survives_a_broken_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "devices.yaml"
            path.write_text("mark1:\n  mouth:\n    idle: clock\nled:\n  gpio: 18\n")
            cfg, problems = config.load(path, home_lookup=lambda u: None)
            self.assertEqual((cfg.mark1.mouth.idle, cfg.led.gpio, problems), ("clock", 18, []))
            path.write_text("mark1: [unclosed\n")
            cfg, problems = config.load(path, home_lookup=lambda u: None)
            self.assertEqual(cfg.mark1.mouth.idle, "blank")
            self.assertTrue(problems)
            path.write_text("- just\n- a list\n")
            cfg, problems = config.load(path, home_lookup=lambda u: None)
            self.assertTrue(problems)
            cfg, problems = config.load(Path(tmp) / "absent.yaml", home_lookup=lambda u: None)
            self.assertEqual(problems, [])

    def test_the_ovos_plugins_settings_are_picked_up_and_the_yaml_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "pi"
            ovos = home / ".config" / "OpenVoiceOS"
            ovos.mkdir(parents=True)
            (ovos / "ovos-phal-plugin-aiy-v2.json").write_text(json.dumps(
                {"color": "blue", "wakeword_only": True, "pulse": False, "button_event": "mycroft.stop"}))
            (ovos / "ovos-phal-plugin-ww-led.json").write_text(json.dumps({"gpio_pin": 25, "wakeword_only": True, "pulse": True}))
            (home / ".config" / "mycroft").mkdir(parents=True)
            (home / ".config" / "mycroft" / "mycroft.conf").write_text(json.dumps(
                {"PHAL": {"ovos-phal-mk1": {"port": "socket://127.0.0.1:5555"}}}))
            path = Path(tmp) / "devices.yaml"
            path.write_text("user: pi\naiy:\n  color: red\n")
            cfg, problems = config.load(path, home_lookup=lambda u: home if u == "pi" else None)
            self.assertEqual(problems, [])
            self.assertEqual(cfg.aiy.color, (255, 0, 0))                    # the YAML says red
            self.assertEqual((cfg.aiy.wakeword_only, cfg.aiy.pulse, cfg.aiy.button), (True, False, "stop"))
            self.assertEqual((cfg.led.gpio, cfg.led.wakeword_only), (25, True))
            self.assertEqual(cfg.mark1.port, "socket://127.0.0.1:5555")

    def test_the_old_softwares_port_is_a_device_or_a_plain_socket_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "pi"
            (home / ".config" / "mycroft").mkdir(parents=True)
            old = home / ".config" / "mycroft" / "mycroft.conf"
            path = Path(tmp) / "devices.yaml"
            path.write_text("user: pi\n")
            for port in ("/dev/ttyUSB0", "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "socket://127.0.0.1:5555",
                         "socket://[::1]:5555"):
                old.write_text(json.dumps({"enclosure": {"port": port, "rate": 19200}}))
                cfg, _ = config.load(path, home_lookup=lambda u: home)
                self.assertEqual((cfg.mark1.port, cfg.mark1.rate), (port, 19200))
            # The daemon is root's: pyserial's other URLs can write files, and the account's own file must not choose one.
            for port in ("spy:///dev/ttyAMA0?file=/dev/mmcblk0", "SPY:///dev/null?file=/proc/x", "alt:///dev/ttyAMA0",
                         "socket://host:1/?logging=debug", "/dev/null?file=x", "/etc/passwd", "ttyAMA0",
                         "/dev/ttyAMA0\n", 7, ["/dev/ttyAMA0"]):
                old.write_text(json.dumps({"enclosure": {"port": port, "rate": 19200}}))
                with self.assertLogs("thalovant.devices.config", level="WARNING"):
                    cfg, _ = config.load(path, home_lookup=lambda u: home)
                self.assertEqual((cfg.mark1.port, cfg.mark1.rate), ("/dev/ttyAMA0", 19200), repr(port))

    def test_state_paths_follow_the_named_user(self):
        cfg, _ = config.validate({"user": "pi"})
        state_path, control_path = config.state_paths(cfg, home_lookup=lambda u: Path("/home/pi"))
        self.assertEqual(state_path, Path("/home/pi/.local/state/thalovant/voice-state.json"))
        self.assertEqual(control_path.name, "control.json")
        cfg, _ = config.validate({"state_dir": "/srv/thalovant"})
        self.assertEqual(config.state_paths(cfg)[0], Path("/srv/thalovant/voice-state.json"))

    def test_the_satellite_is_found_wherever_it_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            system = root / "var" / "thalovant"
            old = root / "home" / "pi" / ".local" / "state" / "thalovant"
            new = root / "home" / "kiosk" / ".local" / "state" / "thalovant"
            for directory in (system, old, new):
                directory.mkdir(parents=True)
            self.assertIsNone(state.discover(system=system, homes=root / "home", root=root / "root"))
            (old / "voice-state.json").write_text("{}")
            self.assertEqual(state.discover(system=system, homes=root / "home", root=root / "root"), old)
            (new / "voice-state.json").write_text("{}")
            os.utime(old / "voice-state.json", (1000, 1000))
            self.assertEqual(state.discover(system=system, homes=root / "home", root=root / "root"), new)    # the live one
            (system / "voice-state.json").write_text("{}")
            self.assertEqual(state.discover(system=system, homes=root / "home", root=root / "root"), system)

    def test_the_packaged_services_directory_is_the_fallback(self):
        cfg, _ = config.validate({})
        self.assertEqual(config.state_paths(cfg, discover=lambda: None)[0],
                         Path("/var/lib/thalovant/state/thalovant/voice-state.json"))


class FakeSatellite:
    """The satellite's control port, as far as the auth and the routes go."""

    def __init__(self, token="s3cret"):
        self.token = token
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else None
                outer.requests.append((self.command, self.path, body, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != "Bearer " + outer.token:
                    status, answer = 401, {"ok": False, "kind": "unauthorised"}
                elif self.path == "/v1/volume/step":
                    status, answer = 200, {"ok": True, "level": 60}
                elif self.path in ("/v1/action", "/v1/stop", "/v1/listen"):
                    status, answer = 200, {"ok": True}
                elif self.path == "/v1/volume":
                    status, answer = 200, {"level": 50, "muted": False, "percent": 50}
                else:
                    status, answer = 404, {"ok": False, "kind": "not_found"}
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _go

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def endpoint(self, path):
        path.write_text(json.dumps({"port": self.port, "token": self.token, "pid": 1}))

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.endpoint = Path(self.tmp.name) / "control.json"
        self.sat = FakeSatellite()
        self.sat.endpoint(self.endpoint)
        self.client = control.ControlClient(self.endpoint)
        self.actions = control.Actions(self.client)

    def tearDown(self):
        self.actions.close()
        self.sat.close()
        self.tmp.cleanup()

    def test_a_press_is_one_authenticated_post(self):
        self.actions.press()
        self.assertTrue(self.actions.drain())
        self.assertEqual(self.sat.requests, [("POST", "/v1/action", {}, "Bearer s3cret")])

    def test_quick_clicks_of_the_knob_are_one_step_of_the_summed_size(self):
        for delta in (10, 10, 10, -10, 10):
            self.actions.volume(delta)
        self.assertTrue(self.actions.drain())
        steps = [r for r in self.sat.requests if r[1] == "/v1/volume/step"]
        self.assertEqual(sum(r[2]["delta"] for r in steps), 30)
        self.assertLessEqual(len(steps), 2)

    def test_a_step_is_never_beyond_what_the_satellite_takes(self):
        for _ in range(30):
            self.actions.volume(10)
        self.assertTrue(self.actions.drain())
        self.assertTrue(all(abs(r[2]["delta"]) <= 100 for r in self.sat.requests if r[1] == "/v1/volume/step"))

    def test_zero_is_nothing(self):
        self.actions.volume(0)
        self.assertTrue(self.actions.drain())
        self.assertEqual(self.sat.requests, [])

    def test_a_restarted_satellite_with_a_new_port_and_token_is_found_again(self):
        self.actions.press()
        self.assertTrue(self.actions.drain())
        self.sat.close()
        self.sat = FakeSatellite(token="other")
        self.sat.endpoint(self.endpoint)
        self.actions.press()
        self.assertTrue(self.actions.drain())
        self.assertEqual([r[3] for r in self.sat.requests], ["Bearer other"])

    def test_no_satellite_is_a_logged_failure_not_a_crash(self):
        self.endpoint.unlink()
        with self.assertLogs("thalovant.devices.control", level="WARNING"):
            self.actions.press()
            self.assertTrue(self.actions.drain())
        self.actions.press()                       # and the worker is still alive
        self.assertTrue(self.actions.drain())

    def test_a_refusal_is_reported_and_the_worker_goes_on(self):
        self.sat.token = "changed-after-we-read-it"
        self.actions.listen()
        self.assertTrue(self.actions.drain())
        self.assertTrue(self.actions.drain())

    def test_the_endpoint_file_must_look_like_the_satellites(self):
        for junk in ("{}", "[]", '{"port": 0, "token": "x"}', '{"port": 70000, "token": "x"}', '{"port": 80, "token": ""}', "nope"):
            self.endpoint.write_text(junk)
            with self.assertRaises(control.ControlError):
                control.ControlClient(self.endpoint).call("GET", "/v1/volume")

    def test_the_token_never_goes_through_a_proxy(self):
        seen = []

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
            do_GET = do_POST

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        old = {k: os.environ.get(k) for k in ("http_proxy", "HTTP_PROXY", "no_proxy", "NO_PROXY")}
        os.environ["http_proxy"] = os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % proxy.server_address[1]
        os.environ.pop("no_proxy", None); os.environ.pop("NO_PROXY", None)
        try:
            control.ControlClient(self.endpoint).call("POST", "/v1/action", {})
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            proxy.shutdown(); proxy.server_close()
        self.assertEqual(seen, [])
        self.assertEqual(self.sat.requests[-1][1], "/v1/action")

    def test_a_redirect_is_not_followed_with_the_token(self):
        hits = []

        class Elsewhere(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                hits.append(self.headers.get("Authorization"))
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")

        other = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        threading.Thread(target=other.serve_forever, daemon=True).start()

        class Redirecting(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                self.send_response(307); self.send_header("Location", "http://127.0.0.1:%d/x" % other.server_address[1])
                self.send_header("Content-Length", "0"); self.end_headers()

        bad = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
        threading.Thread(target=bad.serve_forever, daemon=True).start()
        self.endpoint.write_text(json.dumps({"port": bad.server_address[1], "token": "t"}))
        try:
            answer = control.ControlClient(self.endpoint).call("POST", "/v1/action", {})
        finally:
            bad.shutdown(); bad.server_close(); other.shutdown(); other.server_close()
        self.assertEqual(hits, [])
        self.assertEqual(answer.get("kind"), "http_307")

    def test_a_request_that_may_have_been_done_is_not_sent_again(self):
        calls = []

        class Opener:
            def __call__(self, request, timeout=None):
                calls.append(request.full_url)
                raise TimeoutError("timed out")

        client = control.ControlClient(self.endpoint, opener=Opener())
        with self.assertRaises(control.ControlError):
            client.call("POST", "/v1/volume/step", {"delta": 10})
        self.assertEqual(len(calls), 1)                  # a volume step done twice is not a retry

    def test_a_cut_short_answer_is_an_error_not_a_traceback(self):
        import http.client

        class Opener:
            def __call__(self, request, timeout=None):
                raise http.client.BadStatusLine("")

        with self.assertRaises(control.ControlError):
            control.ControlClient(self.endpoint, opener=Opener()).call("GET", "/v1/volume")

    def test_a_call_that_waited_too_long_for_a_silent_satellite_is_not_made_late(self):
        gate, begun = threading.Event(), threading.Event()

        class Slow:
            def __init__(self): self.calls = []
            def call(self, method, route, body=None):
                self.calls.append(route)
                begun.set()
                gate.wait(5)
                return {"ok": True}

        slow = Slow()
        actions = control.Actions(slow)
        try:
            actions.press()                                   # the worker is now stuck in this one
            self.assertTrue(begun.wait(5))                    # (on a busy machine it may take a while to get there)
            actions.stop()                                    # queued behind it
            real = time.monotonic
            control.time.monotonic = lambda: real() + control.STALE_SECONDS + 1     # ...and a long wait goes by
            gate.set()
            actions.drain(2.0)
        finally:
            control.time.monotonic = time.monotonic
            actions.close()
        self.assertEqual(slow.calls, ["/v1/action"])

    def test_an_endpoint_file_that_is_a_fifo_or_huge_is_refused_without_blocking(self):
        fifo = Path(self.tmp.name) / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(control.ControlError):
            control.ControlClient(fifo).call("GET", "/v1/volume")
        big = Path(self.tmp.name) / "big.json"
        big.write_text(json.dumps({"port": 1, "token": "x" * 10000}))
        with self.assertRaises(control.ControlError):
            control.ControlClient(big).call("GET", "/v1/volume")

    def test_get_returns_the_json(self):
        self.assertEqual(self.client.call("GET", "/v1/volume")["percent"], 50)

    def test_an_unknown_route_returns_the_satellites_own_error(self):
        self.assertEqual(self.client.call("POST", "/v1/nothing", {})["kind"], "not_found")


if __name__ == "__main__":
    unittest.main()
