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

    def __call__(self, command, user=None, timeout=None):
        self.calls.append((list(command), user.name if user else None))
        tool = command[0]
        if tool == "dpkg-query":
            return (0, "install ok installed") if command[-1] in self.packages else (1, "")
        if tool == "apt-get":
            self.packages.update(a for a in command[3:] if not a.startswith("-"))
            return 0, ""
        if tool == "dkms":
            return 0, "aiy-voicebonnet/1.0, 6.18, aarch64: installed" if self.driver else ""
        if tool == "sh":
            self.driver = True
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
            return 0, (self.profile.get("vars") or {}).get("ECHO_SOURCE", "")
        if tool == "alsactl":
            return 0, ""
        if tool.endswith("thalovant-voice-tools"):
            return 0, json.dumps({"event": "step", "step": "quiet"}) + "\n" + json.dumps(self.report) + "\n"
        if tool.endswith("/python"):
            return (0, self.tools + "\n") if "-c" in command else (0, "")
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
        (self.root / "home/pi").mkdir(parents=True)

    def put(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def text(self, path):
        return (self.root / path).read_text()

    def board(self, **kwargs):
        return board.Board(self.profile, self.user, root=str(self.root), run=self.fake, say=self.said.append, **kwargs)

    def pair(self, extra=""):
        self.put("home/pi/.config/thalovant/voice.yaml",
                 "# Managed by Thalovant Voice\nversion: 1\nidentity: /home/pi/id.json\n" + extra)
        self.put("home/pi/.config/systemd/user/thalovant-voice.service",
                 '[Service]\nExecStart="/home/pi/venv/bin/thalovant-voice" "run"\n')
        self.fake.user_units["thalovant-voice.service"] = "enabled"

    def set_up(self, **kwargs):
        """The two runs a new board needs: before and after the reboot."""
        self.fake.packages.add("thalovant-devices")
        self.assertFalse(self.board().apply(calibrate=False, **kwargs))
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
                self.pair()
                self.assertTrue(self.set_up())
                findings = self.board().check()
                bad = [f for f in findings if f.status != board.OK]
                self.assertEqual(bad, [])

    def test_a_third_run_changes_and_restarts_nothing(self):
        self.pair()
        self.set_up()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.fake.calls.clear()
        self.assertTrue(self.board().apply(calibrate=False))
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
        self.assertTrue(self.set_up())
        self.assertFalse((self.root / "home/pi/.config/thalovant/voice.yaml").exists())
        self.assertEqual(self.fake.volumes["@DEFAULT_AUDIO_SOURCE@"], 2.0)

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


class Calibration(Bench):
    TUNED = {"speech": {"rms_threshold": 250}, "wake": {"barge_in_threshold": 0.45, "threshold": 0.4}}

    def test_a_quiet_room_does_not_make_a_tuned_board_deafer(self):
        changes, notes = board.unattended(report(), self.TUNED)
        self.assertEqual(changes, {("wake", "follow_up_settle_ms"): 900})
        self.assertEqual(len(notes), 2)

    def test_a_loud_floor_and_a_self_waking_board_are_corrected(self):
        changes, _ = board.unattended(report(floor=300, own=0.62), self.TUNED)
        self.assertEqual(changes[("speech", "rms_threshold")], 600)
        self.assertEqual(changes[("wake", "barge_in_threshold")], 0.82)
        self.assertNotIn(("wake", "threshold"), changes)

    def test_a_speaker_that_was_not_heard_changes_no_settle_time(self):
        changes, notes = board.unattended(report(delay=None), self.TUNED)
        self.assertNotIn(("wake", "follow_up_settle_ms"), changes)
        self.assertIn("did not hear", notes[0])

    def test_apply_runs_the_calibration_and_writes_what_it_may(self):
        self.pair()
        self.fake.packages.add("thalovant-devices")
        self.put("home/pi/venv/bin/thalovant-voice-tools", "")
        self.fake.report = report(settle=1200)
        self.board().apply()
        self.fake.calls.clear()
        self.assertTrue(self.board().apply())
        tool = [c for c, who in self.fake.calls if c[0].endswith("thalovant-voice-tools")]
        self.assertEqual(tool[0][1:], ["--config", "/home/pi/.config/thalovant/voice.yaml", "calibrate", "--json",
                                       "--room-only", "--no-prompt"])
        data = yaml.safe_load(self.text("home/pi/.config/thalovant/voice.yaml"))
        self.assertEqual(data["wake"]["follow_up_settle_ms"], 1200)
        self.assertEqual(data["speech"]["rms_threshold"], 250)
        self.assertIn(["systemctl", "--user", "restart", "thalovant-voice.service"], [c for c, _ in self.fake.calls])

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

    def test_without_the_tool_apply_says_so_and_goes_on(self):
        self.pair()
        self.assertFalse(self.board().calibrate())
        self.assertIn("not installed", self.said[-1])


if __name__ == "__main__":
    unittest.main()
