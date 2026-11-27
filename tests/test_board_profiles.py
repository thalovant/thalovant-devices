"""profiles/board.py against a board made of a temporary directory and scripted commands."""

import importlib.util
import json
import pwd
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("board", REPO / "profiles" / "board.py")
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)

BOARDS = ("aiy-v1", "aiy-v2", "mark1")
STOCK_CONFIG = """# For more options and information see
dtparam=audio=on
camera_auto_detect=1
display_auto_detect=1
dtoverlay=vc4-kms-v3d
max_framebuffers=2
disable_fw_kms_setup=1
arm_64bit=1

[cm5]
dtoverlay=dwc2,dr_mode=host

[all]
enable_uart=1
"""
STOCK_CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=1234-02 rootfstype=ext4 rootwait\n"


class FakeBoard:
    """The commands board.py runs, answered from a small model of a board that starts bare."""

    def __init__(self, profile, root):
        self.profile, self.root = profile, Path(root)
        self.packages, self.units, self.user_units, self.calls = set(), {}, {}, []
        self.volumes = {"@DEFAULT_AUDIO_SOURCE@": 1.0, "@DEFAULT_AUDIO_SINK@": 0.4}
        self.mixer = {}
        self.driver = False
        self.report = None
        self.tools = "0.1.11"
        self.satellite = "0.12.68"
        self.refuses = False
        self.kernel = "6.18.60+rpt-rpi-v8"
        self.driver_kernel = None
        self.absent = set()

    def __call__(self, command, user=None, timeout=None):
        self.calls.append((list(command), user.name if user else None))
        if command[0] == "env":
            command = command[2:]
        tool = command[0]
        if tool == "uname":
            return 0, self.kernel + "\n"
        if tool == "dpkg-query":
            return (0, "install ok installed") if command[-1] in self.packages else (1, "")
        if tool == "apt-get":
            if command[1] == "install":
                self.packages.update(a for a in command[2:] if not a.startswith("-"))
            return 0, ""
        if tool == "dkms":
            here = self.driver and command[-1] == self.driver_kernel
            return 0, "aiy-voicebonnet/1.0, %s, aarch64: installed" % command[-1] if here else ""
        if tool == "sh":
            self.driver, self.driver_kernel = True, self.kernel
            for unit in self.profile["drivers"]["services"]:
                self.units[unit] = "enabled"
            return 0, ""
        if tool == "systemctl":
            units = self.user_units if "--user" in command else self.units
            words = [w for w in command[1:] if not w.startswith("-")]
            verb, names = words[0], words[1:]
            if verb == "is-enabled":
                state = units.get(names[0], "disabled")
                return (0 if state == "enabled" else 1), state + "\n"
            for name in names:
                if verb in ("enable", "disable", "mask"):
                    units[name] = {"enable": "enabled", "disable": "disabled", "mask": "masked"}[verb]
            return 0, ""
        if tool == "loginctl":
            path = self.root / "var/lib/systemd/linger" / command[-1]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            return 0, ""
        if tool == "wpctl":
            if command[1] == "get-volume":
                return 0, "Volume: %.2f\n" % self.volumes[command[2]]
            self.volumes[command[2]] = float(command[3])
            return 0, ""
        if tool == "amixer":
            if "cget" in command:
                value = self.mixer.get(command[-1][len("name="):])
                return (0, "numid=1\n  : values=%s\n" % value) if value else (0, "")
            self.mixer[command[-2][len("name="):]] = command[-1]
            return 0, ""
        if tool == "pw-cli":
            names = [(self.profile.get("vars") or {}).get("ECHO_SOURCE")] + self.profile["audio"].get("nodes", [])
            return 0, "".join('node.name = "%s"\n' % n for n in names if n and n not in self.absent)
        if tool == "alsactl":
            return 0, ""
        if tool.endswith("thalovant-voice-tools"):
            return 0, json.dumps({"event": "step", "step": "quiet"}) + "\n" + json.dumps(self.report) + "\n"
        if tool.endswith("/python"):
            if "-c" not in command:
                return 0, ""
            code = command[command.index("-c") + 1]
            if code == board.TRY_VOICE:
                self.tried = (self.root / command[-1].lstrip("/")).read_text()
                return (1, "ConfigError: voice.yaml: unknown settings under 'speech': keep_seconds") if self.refuses else (0, "")
            return 0, (self.tools if "thalovant_voice_tools" in code else self.satellite) + "\n"
        raise AssertionError("unexpected command %r" % command)


class Bench(unittest.TestCase):
    name = "aiy-v1"

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        me = pwd.getpwuid(os.getuid())
        self.user = board.User("pi", me.pw_uid, me.pw_gid, "/home/pi")
        self.profile = board.load_profile(self.name)
        self.fake = FakeBoard(self.profile, self.root)
        self.said = []
        match = self.profile["match"]
        self.put("proc/device-tree/model", match["model"] + " Rev 1\0")
        if "hat" in match:
            self.put("proc/device-tree/hat/product", "Google " + match["hat"] + " Board\0")
        self.put("boot/firmware/config.txt", STOCK_CONFIG)
        self.put("boot/firmware/cmdline.txt", STOCK_CMDLINE)
        self.put("proc/sys/kernel/random/boot_id", "boot-1\n")
        (self.root / "home/pi").mkdir(parents=True)
        self.boots = 1

    def put(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def text(self, path):
        return (self.root / path).read_text()

    def board(self, **kwargs):
        return board.Board(self.profile, self.user, root=str(self.root), run=self.fake, say=self.said.append,
                           sleep=lambda seconds: None, **kwargs)

    def reboot(self):
        self.boots += 1
        self.put("proc/sys/kernel/random/boot_id", "boot-%d\n" % self.boots)

    def voice_yaml(self):
        return yaml.safe_load(self.text("home/pi/.config/thalovant/voice.yaml"))

    def pair(self, extra=""):
        self.put("home/pi/.config/thalovant/voice.yaml",
                 "# Managed by Thalovant Voice\nversion: 1\nidentity: /home/pi/id.json\n" + extra)
        self.put("home/pi/.config/systemd/user/thalovant-voice.service",
                 '[Service]\nExecStart="/home/pi/venv/bin/thalovant-voice" "run"\n')
        self.fake.user_units["thalovant-voice.service"] = "enabled"
        self.fake.user_units["thalovant-voice-tts.service"] = "enabled"
        self.put("home/pi/.local/state/thalovant/voice-state.json", '{"state": "listening"}')

    def set_up(self, **kwargs):
        """The two runs a new board needs: before and after the reboot."""
        self.fake.packages.add("thalovant-devices")
        self.assertEqual(self.board().apply(calibrate=False, **kwargs), 3)
        self.reboot()
        return self.board().apply(calibrate=False, **kwargs)


class Profiles(unittest.TestCase):
    def test_every_profile_names_files_that_exist_and_fills_every_variable(self):
        self.assertEqual(board.profile_names(), sorted(BOARDS))
        for name in BOARDS:
            profile = board.load_profile(name)
            work = board.Board(profile, board.User("pi", 1000, 1000, "/home/pi"))
            for item in profile["files"]:
                self.assertNotIn("{{", work.wanted_file(item), item["src"])
                self.assertNotIn("{{", work.fill(item["dest"]))
            if "drivers" in profile:
                self.assertTrue((REPO / profile["drivers"]["script"]).is_file())

    def test_no_profile_carries_a_secret_a_server_or_a_person(self):
        for path in (REPO / "profiles").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                text = path.read_text().lower()
                for word in ("goldyfruit", "smartgic", "k8s.home", "identity:", "access_key", "latitude", "psk"):
                    self.assertNotIn(word, text, "%s in %s" % (word, path.name))

    def test_a_profile_name_cannot_leave_the_directory(self):
        for name in ("../drivers", "aiy-v1/..", "", "nothing"):
            with self.assertRaises(board.Problem):
                board.load_profile(name)


class BootFiles(unittest.TestCase):
    def test_lines_in_the_way_are_commented_and_the_rest_is_added_once(self):
        wanted = ["dtparam=audio=off", "gpu_mem=16", "dtoverlay=disable-bt"]
        new = board.boot_edit(STOCK_CONFIG, wanted, ["dtoverlay=vc4-kms-v3d"])
        self.assertIn(board.OFF_MARK + "dtparam=audio=on", new)
        self.assertIn(board.OFF_MARK + "dtoverlay=vc4-kms-v3d", new)
        self.assertIn("[cm5]\ndtoverlay=dwc2,dr_mode=host", new)          # another model's lines are not ours
        block = new[new.index(board.BEGIN):]
        self.assertLess(block.index("dtparam=audio=off"), block.index("dtoverlay=disable-bt"))
        self.assertEqual(board.boot_edit(new, wanted, ["dtoverlay=vc4-kms-v3d"]), new)
        self.assertTrue(all(f.status == board.OK for f in board.boot_findings(new, wanted, ["dtoverlay=vc4-kms-v3d"])))

    def test_a_second_profile_run_with_more_lines_keeps_one_block(self):
        first = board.boot_edit(STOCK_CONFIG, ["gpu_mem=16"], [])
        second = board.boot_edit(first, ["gpu_mem=16", "arm_freq=1200"], [])
        self.assertEqual(second.count(board.BEGIN), 1)
        self.assertEqual(second.count("gpu_mem=16"), 1)
        self.assertIn("arm_freq=1200", second)

    def test_a_line_under_another_filter_does_not_count(self):
        text = "[pi5]\ngpu_mem=16\n"
        self.assertEqual(board.boot_findings(text, ["gpu_mem=16"], [])[0].status, board.MISSING)

    def test_cmdline_keeps_one_line_and_its_root(self):
        new = board.cmdline_edit(STOCK_CMDLINE, ["fw_devlink=permissive"], ["console=serial0,115200"])
        self.assertEqual(new.count("\n"), 1)
        self.assertIn("root=PARTUUID=1234-02", new)
        self.assertNotIn("serial0", new)
        self.assertTrue(new.rstrip().endswith("fw_devlink=permissive"))
        self.assertEqual(board.cmdline_edit(new, ["fw_devlink=permissive"], ["console=serial0,115200"]), new)
        with self.assertRaises(board.Problem):
            board.cmdline_edit("quiet\n", ["a=b"], [])


class Apply(Bench):
    def test_a_bare_board_reaches_its_profile_in_two_runs_and_checks_clean(self):
        for name in BOARDS:
            with self.subTest(name):
                self.name = name
                self.setUp()
                self.pair("speech:\n  asr: remote\n  tts_url: https://speech.example/tts\n")
                self.assertEqual(self.set_up(), 0)
                findings = self.board().check()
                bad = [f for f in findings if f.status != board.OK]
                self.assertEqual(bad, [])

    def test_a_third_run_changes_and_restarts_nothing(self):
        self.pair()
        self.set_up()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.fake.calls.clear()
        self.assertEqual(self.board().apply(calibrate=False), 0)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        changing = [c for c, _ in self.fake.calls
                    if c[0] in ("apt-get", "sh", "alsactl") or "restart" in c or "set-volume" in c or "cset" in c
                    or (c[0] == "systemctl" and ("enable" in c or "disable" in c or "mask" in c))]
        self.assertEqual(changing, [])

    def test_a_dry_run_writes_and_changes_nothing(self):
        self.pair()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.board(dry_run=True).apply()
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        verbs = [c for c, _ in self.fake.calls if c[0] not in ("dpkg-query", "dkms", "wpctl", "amixer")
                 and "is-enabled" not in c]
        self.assertEqual(verbs, [])

    def test_another_board_is_refused_unless_forced(self):
        self.put("proc/device-tree/model", "Raspberry Pi 3 Model B\0")
        with self.assertRaises(board.Problem):
            self.board().apply()
        self.assertEqual(self.text("boot/firmware/config.txt"), STOCK_CONFIG)

    def test_what_is_replaced_is_kept(self):
        self.board(stamp="first").apply(calibrate=False)
        kept = self.root / board.BACKUPS.lstrip("/") / "first/boot/firmware/config.txt"
        self.assertEqual(kept.read_text(), STOCK_CONFIG)

    def test_voice_yaml_keeps_its_owner_comment_identity_and_own_values(self):
        self.pair("speech:\n  rms_threshold: 400\n  asr: remote\n")
        self.set_up()
        text = self.text("home/pi/.config/thalovant/voice.yaml")
        self.assertTrue(text.startswith("# Managed by Thalovant Voice\n"))
        data = yaml.safe_load(text)
        self.assertEqual(data["identity"], "/home/pi/id.json")
        self.assertEqual(data["speech"]["rms_threshold"], 400)       # this unit's own value stays
        self.assertEqual(data["speech"]["asr"], "remote")
        self.assertEqual(data["audio"]["input"], "aiy_echo_source")
        self.assertEqual(data["wake"]["follow_up_settle_ms"], 1500)   # nothing there: the starting value

    def test_an_unpaired_board_gets_everything_but_voice_yaml(self):
        self.assertEqual(self.set_up(), 2)                               # the satellite's settings wait for pairing
        self.assertFalse((self.root / "home/pi/.config/thalovant/voice.yaml").exists())
        self.assertEqual(self.fake.volumes["@DEFAULT_AUDIO_SOURCE@"], 2.0)
        self.assertEqual(self.fake.volumes["@DEFAULT_AUDIO_SINK@"], 0.4)       # nobody knows yet whose volume it is

    def test_a_link_where_a_file_goes_is_not_followed(self):
        victim = self.root / "etc/victim"
        self.put("etc/victim", "keep\n")
        target = self.root / "home/pi/.local/bin/aiy-wait-echo-source"
        target.parent.mkdir(parents=True)
        target.symlink_to(victim)
        with self.assertRaises(board.Problem):
            self.board().apply(calibrate=False)
        self.assertEqual(victim.read_text(), "keep\n")

    def test_as_root_every_write_in_the_home_is_made_as_the_account(self):
        """Root is pretended: what matters is who root says it is at the moment of each write."""
        self.pair()
        self.fake.packages.add("thalovant-devices")
        current = {"euid": 0}
        written = []
        real_replace = os.replace

        def replace(source, target):
            written.append((Path(target), current["euid"]))
            real_replace(source, target)

        self.user = board.User("pi", 4242, 4242, "/home/pi")
        with mock.patch.object(board.os, "geteuid", lambda: current["euid"]), \
                mock.patch.object(board.os, "seteuid", lambda uid: current.update(euid=uid)), \
                mock.patch.object(board.os, "setegid", lambda gid: None), \
                mock.patch.object(board.os, "setgroups", lambda groups: None), \
                mock.patch.object(board.os, "getgroups", lambda: [0]), \
                mock.patch.object(board.os, "getgrouplist", lambda name, gid: [gid]), \
                mock.patch.object(board.os, "replace", replace):
            self.board().apply(calibrate=False)
            self.board().apply(calibrate=False)
        home = [who for path, who in written if "home/pi" in str(path)]
        system = [who for path, who in written if "home/pi" not in str(path)]
        self.assertGreater(len(home), 5)
        self.assertGreater(len(system), 5)
        self.assertEqual(set(home), {4242})
        self.assertEqual(set(system), {0})
        self.assertEqual(current["euid"], 0)

    def test_user_commands_run_as_the_account_and_system_ones_do_not(self):
        self.pair()
        self.set_up()
        for command, who in self.fake.calls:
            if "--user" in command or command[0] == "wpctl":
                self.assertEqual(who, "pi", command)
            if command[0] in ("apt-get", "alsactl", "loginctl"):
                self.assertIsNone(who, command)


def report(floor=20, delay=180, own=0.01, settle=900):
    return {"event": "report", "room": {"floor": floor, "delay_ms": delay, "speech_tail_ms": 300, "self_wake_peak": own},
            "voice": None, "settings": {"speech_rms": max(500, 2 * floor), "follow_up_settle_ms": settle,
                                        "barge_in_threshold": round(min(0.95, max(0.7, own + 0.2)), 2)}}


class NewCard(Bench):
    """What the independent review of 2026-11-27 found would break a board set up from nothing."""

    def tts_drop_in(self):
        return self.root / "home/pi/.config/systemd/user/thalovant-voice-tts.service.d/remote-speech.conf"

    def test_settings_an_older_satellite_would_refuse_are_not_written(self):
        self.pair()
        self.fake.satellite = "0.12.55"
        before = self.text("home/pi/.config/thalovant/voice.yaml")
        self.assertEqual(self.set_up(), 2)
        self.put("home/pi/venv/bin/thalovant-voice-tools", "")
        self.assertEqual(self.board().apply(), 2)                        # and nothing is measured on a half set up board
        self.assertEqual([c for c, _ in self.fake.calls if c[0].endswith("thalovant-voice-tools")], [])
        self.assertEqual(self.text("home/pi/.config/thalovant/voice.yaml"), before)
        self.assertTrue(any("0.12.67 or newer" in line for line in self.said))
        self.assertTrue(any(f.what == "the satellite" for f in self.board().check()))

    def test_what_the_satellites_own_loader_refuses_never_replaces_voice_yaml(self):
        self.pair()
        self.fake.refuses = True
        before = self.text("home/pi/.config/thalovant/voice.yaml")
        self.assertEqual(self.set_up(), 2)
        self.assertEqual(self.text("home/pi/.config/thalovant/voice.yaml"), before)
        self.assertIn("keep_seconds", self.fake.tried)
        self.assertEqual(list((self.root / "home/pi/.config/thalovant").glob(".thalovant*")), [])

    def test_the_synthesiser_on_the_board_is_not_switched_off_without_another(self):
        for extra in ("", "speech:\n  tts_url: http://127.0.0.1:8182\n"):
            with self.subTest(extra):
                self.setUp()
                self.pair(extra)
                self.set_up()
                self.assertFalse(self.tts_drop_in().exists())
                self.assertEqual([f for f in self.board().check() if f.status != board.OK], [])

    def test_the_synthesiser_is_switched_off_for_a_remote_one_and_back_again(self):
        self.pair("speech:\n  tts_url: https://speech.example/tts\n")
        self.set_up()
        self.assertTrue(self.tts_drop_in().exists())
        data = self.voice_yaml()
        del data["speech"]["tts_url"]
        self.put("home/pi/.config/thalovant/voice.yaml", yaml.safe_dump(data))
        bad = [f for f in self.board().check() if f.status != board.OK]
        self.assertIn("switches the board's own synthesiser off", bad[0].detail)
        self.fake.calls.clear()
        self.board().apply(calibrate=False)
        self.assertFalse(self.tts_drop_in().exists())
        self.assertIn(["systemctl", "--user", "restart", "thalovant-voice-tts.service"], [c for c, _ in self.fake.calls])

    def test_a_speaker_that_is_the_volume_is_left_where_it_is(self):
        self.pair("audio:\n  master_volume: true\n")
        self.fake.volumes["@DEFAULT_AUDIO_SINK@"] = 0.25
        self.set_up()
        self.assertEqual(self.fake.volumes["@DEFAULT_AUDIO_SINK@"], 0.25)

    def test_somebodys_own_devices_yaml_is_kept_and_what_is_missing_is_said(self):
        own = "user: pi\nmark1:\n  enabled: \"true\"\n  buttons: {enabled: false}\n"
        self.name = "mark1"
        self.setUp()
        self.put("etc/thalovant/devices.yaml", own)
        self.set_up()
        self.assertEqual(self.text("etc/thalovant/devices.yaml"), own)
        self.assertEqual([f for f in self.board().check() if f.what == "/etc/thalovant/devices.yaml"][0].status, board.OK)
        self.put("etc/thalovant/devices.yaml", "mark1:\n  eyes: {level: 5}\n")
        self.said.clear()
        self.board().apply(calibrate=False)
        self.assertEqual(self.text("etc/thalovant/devices.yaml"), "mark1:\n  eyes: {level: 5}\n")
        self.assertTrue(any("Add to it: user: pi; mark1.enabled: true" in line for line in self.said))

    def test_the_packaged_devices_yaml_is_replaced_and_its_service_restarted(self):
        self.put("etc/thalovant/devices.yaml", (REPO / "packaging/devices.yaml").read_text())
        self.set_up()
        self.assertIn("led_gpio: 25", self.text("etc/thalovant/devices.yaml"))
        shipped = dict(board.leaves(yaml.safe_load((REPO / "packaging/devices.yaml").read_text())))
        self.assertEqual({k: v for k, v in shipped.items() if v is not None}, board.PACKAGED_DEVICES)
        self.put("etc/thalovant/devices.yaml", (REPO / "packaging/devices.yaml").read_text())
        self.fake.calls.clear()
        self.board().apply(calibrate=False)
        self.assertIn(["systemctl", "restart", "thalovant-aiy.service"], [c for c, _ in self.fake.calls])

    def test_a_reboot_is_remembered_until_there_has_been_one(self):
        self.pair()
        self.fake.packages.add("thalovant-devices")
        self.assertEqual(self.board().apply(), 3)
        self.assertEqual(self.board().apply(), 3)                        # run again without rebooting
        self.assertEqual(self.fake.volumes["@DEFAULT_AUDIO_SOURCE@"], 1.0)
        self.assertEqual(self.board().check()[1].what, "a reboot is waiting")
        self.reboot()
        self.assertEqual(self.board().apply(calibrate=False), 0)

    def test_a_run_that_fails_half_way_still_asks_for_the_reboot(self):
        self.fake.packages.add("thalovant-devices")
        working = self.fake.__class__.__call__

        def fails(fake, command, user=None, timeout=None):
            if command[:3] == ["systemctl", "--user", "daemon-reload"]:
                return 1, "Failed to connect to bus"
            return working(fake, command, user, timeout)

        with mock.patch.object(FakeBoard, "__call__", fails):
            with self.assertRaises(board.Problem):
                self.board().apply()
        self.assertEqual(self.board().apply(), 3)

    def test_the_installers_values_give_way_to_the_measured_ones_once(self):
        self.name = "mark1"
        self.setUp()
        self.pair("speech:\n  rms_threshold: 500\nwake:\n  barge_in_threshold: 0.7\n  follow_up_settle_ms: 1500\n")
        self.set_up()
        data = self.voice_yaml()
        self.assertEqual((data["speech"]["rms_threshold"], data["wake"]["barge_in_threshold"]), (250, 0.85))
        data["speech"]["rms_threshold"] = 500                              # now somebody chooses it
        self.put("home/pi/.config/thalovant/voice.yaml", yaml.safe_dump(data))
        self.board().apply(calibrate=False)
        self.assertEqual(self.voice_yaml()["speech"]["rms_threshold"], 500)

    def test_a_driver_for_another_kernel_is_not_a_driver(self):
        self.name = "aiy-v2"
        self.setUp()
        self.set_up()
        self.fake.kernel = "6.18.99+rpt-rpi-v8"
        self.assertIn(("missing", "driver aiy-voicebonnet"), [(f.status, f.what) for f in self.board().check()])


class SecondReview(Bench):
    def test_restarts_owed_by_a_run_that_failed_are_made_by_the_next(self):
        self.pair("speech:\n  tts_url: https://speech.example/tts\n")
        self.set_up()
        self.board().apply(calibrate=False)
        self.put("home/pi/.config/pipewire/pipewire.conf.d/60-aiy-echo-cancel.conf", "# old\nx = 1\n")
        self.put("etc/thalovant/devices.yaml", (REPO / "packaging/devices.yaml").read_text())
        working = FakeBoard.__call__

        def fails(fake, command, user=None, timeout=None):
            if command[:3] == ["systemctl", "--user", "daemon-reload"]:
                return 1, "Failed to connect to bus"
            return working(fake, command, user, timeout)

        with mock.patch.object(FakeBoard, "__call__", fails):
            with self.assertRaises(board.Problem):
                self.board().apply(calibrate=False)
        self.fake.calls.clear()
        self.assertEqual(self.board().apply(calibrate=False), 0)
        made = [c for c, _ in self.fake.calls if "restart" in c]
        for command in (["systemctl", "restart", "thalovant-aiy.service"],
                        ["systemctl", "--user", "restart", "pipewire.service", "wireplumber.service"],
                        ["systemctl", "--user", "restart", "thalovant-voice.service"]):
            self.assertIn(command, made)
        self.fake.calls.clear()
        self.board().apply(calibrate=False)
        self.assertEqual([c for c, _ in self.fake.calls if "restart" in c], [])

    def test_an_empty_reboot_mark_does_not_ask_for_ever(self):
        self.put(board.REBOOT_MARK.lstrip("/"), "")
        self.assertFalse(self.board().reboot_pending())
        self.assertFalse((self.root / board.REBOOT_MARK.lstrip("/")).exists())

    def test_a_calibration_waits_for_the_reboot_and_for_a_living_satellite(self):
        self.pair()
        self.put("home/pi/venv/bin/thalovant-voice-tools", "")
        self.put(board.REBOOT_MARK.lstrip("/"), "boot-1\n")
        self.assertFalse(self.board().calibrate())
        self.assertIn("reboot", self.said[-1])
        self.reboot()
        self.put("home/pi/.local/state/thalovant/voice-state.json", '{"state": "listening", "pid": 4321}')
        self.assertFalse(self.board().calibrate())
        self.assertIn("not listening", self.said[-1])
        self.put("proc/4321/stat", "")
        self.fake.report = report()
        self.assertTrue(self.board().calibrate())

    def test_this_computer_by_any_name_is_not_another(self):
        import socket
        for url, remote in (("http://[::1]:8182", False), ("http://0.0.0.0:8182", False), ("http://127.0.1.1/tts", False),
                            ("localhost:8182", False), ("http://%s.local:8182" % socket.gethostname(), False),
                            ("https://speech.example/tts", True), ("http://10.0.0.9:9666", True)):
            self.put("home/pi/.config/thalovant/voice.yaml", yaml.safe_dump({"speech": {"tts_url": url}}))
            self.assertEqual(self.board().remote_tts(), remote, url)

    def test_a_value_chosen_before_stays_chosen_even_if_it_becomes_the_installers(self):
        self.name = "mark1"
        self.setUp()
        self.pair("wake:\n  barge_in_threshold: 0.45\n")
        self.set_up()
        data = self.voice_yaml()
        data["wake"]["barge_in_threshold"] = 0.7
        self.put("home/pi/.config/thalovant/voice.yaml", yaml.safe_dump(data))
        self.board().apply(calibrate=False)
        self.assertEqual(self.voice_yaml()["wake"]["barge_in_threshold"], 0.7)

    def test_an_unquoted_true_and_a_chosen_button_are_not_differences(self):
        self.put("etc/thalovant/devices.yaml", "user: pi\naiy:\n  enabled: true\n  button: listen\n  button_gpio: 23\n  led_gpio: 25\n")
        self.set_up()
        found = [f for f in self.board().check() if f.what == "/etc/thalovant/devices.yaml"]
        self.assertEqual(found[0].status, board.OK, found)

    def test_a_file_the_tool_wrote_is_updated_when_the_profile_changes(self):
        self.set_up()
        item = [i for i in self.profile["files"] if i.get("yaml")][0]
        newer = self.board()
        have = self.text("etc/thalovant/devices.yaml")
        with mock.patch.object(board.Board, "wanted_file", lambda s, i: have.replace("led_gpio: 25", "led_gpio: 26")):
            unmet, untouched = newer.settings_wanted(item, have)
        self.assertTrue(unmet and untouched)

    def test_the_card_under_the_canceller_must_be_there(self):
        self.pair()
        self.set_up()
        self.fake.absent = {"alsa_input.platform-soc_sound.stereo-fallback"}
        with self.assertRaises(board.Problem):
            self.board().apply(calibrate=False)


class MoreBoot(unittest.TestCase):
    def test_a_filter_for_this_model_counts(self):
        text = "[pi4]\ndtoverlay=vc4-kms-v3d\ndtparam=audio=on\n"
        found = board.boot_findings(text, [], ["dtoverlay=vc4-kms-v3d", "dtparam=audio"], ("pi4",))
        self.assertEqual([f.status for f in found], [board.DIFFERS, board.DIFFERS])
        new = board.boot_edit(text, [], ["dtoverlay=vc4-kms-v3d", "dtparam=audio"], ("pi4",))
        self.assertTrue(all(f.status == board.OK for f in
                            board.boot_findings(new, [], ["dtoverlay=vc4-kms-v3d", "dtparam=audio"], ("pi4",))))

    def test_one_setting_of_several_on_a_line_is_taken_alone(self):
        new = board.boot_edit("dtparam=audio=on,spi=on\n", ["dtparam=audio=off"], [])
        active = [setting for _, setting, _ in board.applying(new.splitlines())]
        self.assertIn("dtparam=spi=on", active)
        self.assertIn("dtparam=audio=off", active)
        self.assertNotIn("dtparam=audio=on", active)

    def test_removing_an_overlay_leaves_the_lines_after_it(self):
        new = board.boot_edit("dtoverlay=vc4-kms-v3d\ndtparam=spi=on\ndtparam=i2c_arm=on\n", [], ["dtoverlay=vc4-kms-v3d"])
        active = [setting for _, setting, _ in board.applying(new.splitlines())]
        self.assertEqual(active, ["dtparam=spi=on", "dtparam=i2c_arm=on"])

    def test_every_filter_of_each_model_counts(self):
        for name, sections in (("aiy-v1", ["pi4"]), ("aiy-v2", ["pi02", "pi0", "pi0w"]), ("mark1", ["pi3", "pi3+"])):
            profile = board.load_profile(name)
            for section in sections:
                found = board.boot_findings("[%s]\ngpu_mem=256\n" % section, ["gpu_mem=16"], [],
                                            tuple(profile["boot"]["filters"]))
                self.assertEqual(found[0].status, board.DIFFERS, (name, section))

    def test_lines_added_in_or_after_the_block_stay_and_so_does_the_overclock(self):
        first = board.boot_edit("[pi5]\nx=1\n", ["gpu_mem=16", "arm_freq=1200"], [])
        mine = first.replace(board.END, "hdmi_blanking=2\n" + board.END) + "max_usb_current=1\n"
        again = board.boot_edit(mine, ["gpu_mem=16", "start_x=0"], [])
        for line in ("hdmi_blanking=2", "arm_freq=1200", "max_usb_current=1", "start_x=0"):
            self.assertIn(line, [setting for _, setting, _ in board.applying(again.splitlines())], line)
        self.assertEqual(again.count(board.BEGIN), 1)

    def test_a_damaged_block_is_left_to_a_person(self):
        damaged = board.boot_edit("a=1\n", ["gpu_mem=16"], []).replace(board.END + "\n", "") + "mine=1\n"
        with self.assertRaises(board.Problem):
            board.boot_edit(damaged, ["gpu_mem=32"], [])

    def test_an_included_file_is_not_called_fine(self):
        bench = Apply("test_what_is_replaced_is_kept")
        bench.setUp()
        self.addCleanup(bench.doCleanups)
        bench.put("boot/firmware/config.txt", "include extra.txt\n")
        self.assertIn("config.txt include extra.txt", [f.what for f in bench.board().check() if f.status != board.OK])


class Calibration(Bench):
    START = {("speech", "rms_threshold"): 250, ("wake", "barge_in_threshold"): 0.45, ("wake", "follow_up_settle_ms"): 1500}
    TUNED = {"speech": {"rms_threshold": 250}, "wake": {"barge_in_threshold": 0.45, "threshold": 0.4,
                                                        "follow_up_settle_ms": 1500}}

    def decide(self, voice=None, written=None, **measured):
        return board.unattended(report(**measured), voice or self.TUNED, self.START, written or {})

    def test_a_quiet_room_changes_nothing_and_shortens_nothing(self):
        self.assertEqual(self.decide(settle=600)[0], {})

    def test_what_the_room_asks_for_is_written(self):
        changes, _ = self.decide(floor=300, own=0.62, settle=2100)
        self.assertEqual(changes, {("speech", "rms_threshold"): 600, ("wake", "barge_in_threshold"): 0.82,
                                   ("wake", "follow_up_settle_ms"): 2100})

    def test_one_noisy_day_does_not_stay(self):
        noisy = {"speech": {"rms_threshold": 600}, "wake": {"barge_in_threshold": 0.82, "follow_up_settle_ms": 2100}}
        written = {"speech.rms_threshold": 600, "wake.barge_in_threshold": 0.82, "wake.follow_up_settle_ms": 2100}
        changes, _ = self.decide(noisy, written)
        self.assertEqual(changes, {("speech", "rms_threshold"): 250, ("wake", "barge_in_threshold"): 0.45,
                                   ("wake", "follow_up_settle_ms"): 1500})

    def test_a_very_loud_room_and_a_very_loud_speaker_stay_within_bounds(self):
        changes, notes = self.decide(floor=12000, own=0.99, settle=60000)
        self.assertNotIn(("speech", "rms_threshold"), changes)
        self.assertEqual(changes[("wake", "barge_in_threshold")], 0.9)
        self.assertEqual(changes[("wake", "follow_up_settle_ms")], 5000)
        self.assertIn("too loud to judge", notes[0])

    def test_a_value_somebody_chose_is_left_alone(self):
        chosen = {"speech": {"rms_threshold": 333}, "wake": {"barge_in_threshold": 0.6}}
        changes, notes = self.decide(chosen, floor=300, own=0.62)
        self.assertEqual(changes, {("wake", "follow_up_settle_ms"): 1500})
        self.assertEqual(sum("somebody chose it" in n for n in notes), 2)

    def test_a_speaker_that_was_not_heard_changes_no_settle_time(self):
        changes, notes = self.decide(delay=None, settle=3000)
        self.assertNotIn(("wake", "follow_up_settle_ms"), changes)
        self.assertIn("did not hear", notes[0])

    def paired_and_ready(self):
        self.pair("speech:\n  tts_url: https://speech.example/tts\n")
        self.put("home/pi/venv/bin/thalovant-voice-tools", "")
        self.fake.report = report(settle=1900)
        self.fake.packages.add("thalovant-devices")
        self.board().apply()
        self.reboot()

    def test_apply_runs_the_calibration_and_writes_what_it_may(self):
        self.paired_and_ready()
        self.fake.calls.clear()
        self.assertEqual(self.board().apply(), 0)
        tool = [c for c, who in self.fake.calls if c[0].endswith("thalovant-voice-tools")]
        self.assertEqual(tool[0][1:], ["--config", "/home/pi/.config/thalovant/voice.yaml", "calibrate", "--json",
                                       "--room-only", "--no-prompt"])
        self.assertEqual(self.voice_yaml()["wake"]["follow_up_settle_ms"], 1900)
        self.assertEqual(self.voice_yaml()["speech"]["rms_threshold"], 250)
        self.fake.report = report(settle=1000)                               # a later, better measurement
        self.board().apply()
        self.assertEqual(self.voice_yaml()["wake"]["follow_up_settle_ms"], 1500)

    def test_a_satellite_that_is_not_listening_is_not_measured(self):
        self.paired_and_ready()
        self.put("home/pi/.local/state/thalovant/voice-state.json", '{"state": "starting"}')
        self.assertEqual(self.board().apply(), 4)
        self.assertEqual([c for c, _ in self.fake.calls if c[0].endswith("thalovant-voice-tools")], [])
        self.assertIn("not listening", self.said[-1])

    def test_a_tool_that_would_play_at_full_strength_is_not_run(self):
        self.pair()
        self.put("home/pi/venv/bin/thalovant-voice-tools", "")
        for version in ("0.1.10", "garbage"):
            self.fake.tools = version
            self.assertFalse(self.board().calibrate())
        self.assertEqual([c for c, _ in self.fake.calls if c[0].endswith("thalovant-voice-tools")], [])
        self.assertIn("0.1.11 or newer", self.said[-1])

    def test_an_old_wheel_is_not_installed(self):
        self.pair()
        self.board().install_tools("/tmp/x/thalovant_voice_tools-0.1.10-py3-none-any.whl")
        self.assertEqual([c for c, _ in self.fake.calls if "pip" in c], [])
        self.board().install_tools("/tmp/x/thalovant_voice_tools-0.1.11-py3-none-any.whl")
        self.assertEqual(len([c for c, _ in self.fake.calls if "pip" in c]), 1)

    def test_without_the_tool_apply_says_so(self):
        self.pair()
        self.assertFalse(self.board().calibrate())
        self.assertIn("not installed", self.said[-1])


if __name__ == "__main__":
    unittest.main()
