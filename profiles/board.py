#!/usr/bin/env python3
"""Compare a board with its profile, or set it up from it.

    board.py list
    board.py check BOARD [--user NAME]                  read only: what differs from the profile
    sudo board.py apply BOARD --user NAME [--dry-run]   set the board up; safe to run again
    sudo board.py calibrate BOARD --user NAME           measure the room and keep what is safe to keep

Exit: 0 done; 1 `check` found differences; 2 not (wholly) done, the message says why; 3 reboot, then run it again;
4 set up, but not calibrated.

A profile (`<board>/board.yaml`) holds what the *hardware* needs: packages, boot settings, audio files, services,
mixer levels and the satellite's audio settings. It holds no identity, no pairing, no server address and no wake
word. `apply` writes the satellite's settings only after the installed satellite has accepted them, and values
measured on one unit only where nobody has chosen another.

`apply` keeps a copy of every file it changes under /var/lib/thalovant-devices/board-backups/.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
import pwd
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

import yaml

HERE = Path(__file__).resolve().parent
BACKUPS = "/var/lib/thalovant-devices/board-backups"
#: Set while a change waits for a reboot: holds the id of the boot in which it was made.
REBOOT_MARK = "/var/lib/thalovant-devices/board-reboot"
#: The satellite settings this tool wrote (None: somebody else's value was found there first), so that a value
#: somebody chose is never taken for one of the tool's.
WRITTEN = "/var/lib/thalovant-devices/board-voice.json"
#: Restarts still owed for files already written, and what this tool last wrote to files a person may also edit.
OWED = "/var/lib/thalovant-devices/board-restarts.json"
OURS = "/var/lib/thalovant-devices/board-files.json"
#: What the satellite's installer writes before anybody has measured anything.
INSTALLER_VALUES = {("speech", "rms_threshold"): 500, ("wake", "barge_in_threshold"): 0.7,
                    ("wake", "follow_up_settle_ms"): 1500}
#: What the packaged /etc/thalovant/devices.yaml sets (packaging/devices.yaml); a file that says only this, or what a
#: profile says, is nobody's own.
PACKAGED_DEVICES = {("mark1", "enabled"): "auto", ("mark1", "mouth", "idle"): "blank", ("aiy", "enabled"): "auto"}
#: The satellite's loader, run on a changed voice.yaml before it replaces the real one.
TRY_VOICE = "import sys; from thalovant_voice.config import load; load(sys.argv[1])"
#: The first calibration tool that plays at the satellite's volume and reaches a remote synthesiser. Older ones play
#: their test sound at full strength, whatever the volume is set to.
TOOLS_NEEDED = (0, 1, 11)
BEGIN, END = "# >>> thalovant board profile", "# <<< thalovant board profile"
OFF_MARK = "# thalovant board profile, was: "
OK, DIFFERS, MISSING = "ok", "differs", "missing"
#: Files the running system only reads at boot, or that are not safe to reload under an ssh session.
AT_BOOT = ("/etc/sysctl.d/", "/etc/NetworkManager/", "/etc/systemd/system/user@")


class Problem(RuntimeError):
    """Something that stops the work, said for a person."""


class Finding(NamedTuple):
    status: str
    what: str
    detail: str = ""


class User(NamedTuple):
    name: str
    uid: int
    gid: int
    home: str


Run = Callable[..., Tuple[int, str]]


def real_run(command: List[str], user: Optional[User] = None, timeout: float = 600.0) -> Tuple[int, str]:
    """One command, as `user` (with their session's bus) when that is somebody else."""
    # dkms and friends are in sbin, which an unprivileged ssh session does not search.
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin") + ":/usr/local/sbin:/usr/sbin:/sbin"
    env = dict(os.environ, LC_ALL="C", PATH=path)
    if user is not None:
        session = {"XDG_RUNTIME_DIR": "/run/user/%d" % user.uid, "HOME": user.home, "LC_ALL": "C",
                   "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/%d/bus" % user.uid}
        if os.geteuid() != user.uid:
            command = ["runuser", "-u", user.name, "--", "env"] + ["%s=%s" % pair for pair in session.items()] + command
        else:
            env.update(session)
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 127, str(error)
    return done.returncode, (done.stdout if done.returncode == 0 else done.stdout + done.stderr)


def find_user(name: str) -> User:
    try:
        entry = pwd.getpwnam(name)
    except KeyError as error:
        raise Problem("there is no account %r on this board" % name) from error
    return User(entry.pw_name, entry.pw_uid, entry.pw_gid, entry.pw_dir)


def load_profile(name: str, here: Path = HERE) -> Dict[str, Any]:
    path = here / name / "board.yaml"
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) or not path.is_file():
        raise Problem("no profile %r; there are: %s" % (name, ", ".join(profile_names(here))))
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["name"] = name
    return profile


def profile_names(here: Path = HERE) -> List[str]:
    return sorted(p.parent.name for p in here.glob("*/board.yaml"))


# -- /boot/firmware/config.txt and cmdline.txt ----------------------------------------------------

def identity(line: str) -> str:
    """What a config.txt line sets: two lines with the same identity cannot both be meant."""
    line = line.split("#", 1)[0].strip()
    if line.startswith("dtoverlay="):
        return "dtoverlay=" + line[len("dtoverlay="):].split(",")[0]
    if line.startswith("dtparam="):
        return "dtparam=" + line[len("dtparam="):].split("=")[0].split(",")[0]
    return line.split("=")[0]


def settings_in(line: str) -> List[str]:
    """One line's settings: `dtparam=a=on,b=off` is two."""
    if line.startswith("dtparam="):
        return ["dtparam=" + part for part in line[len("dtparam="):].split(",") if part]
    return [line]


def applying(lines: List[str], filters: Tuple[str, ...] = ()) -> List[Tuple[int, str, str]]:
    """(line number, setting, section) for what this board obeys: before any [filter], under [all], and under the
    filters that name this model."""
    section, found = "all", []
    for index, raw in enumerate(lines):
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
        elif line and (section == "all" or section in filters):
            found.extend((index, setting, section) for setting in settings_in(line))
    return found


def boot_findings(text: str, wanted: List[str], removed: List[str], filters: Tuple[str, ...] = ()) -> List[Finding]:
    active = applying(text.splitlines(), filters)

    def said(entries: List[Tuple[int, str, str]]) -> str:
        return "has " + ", ".join(sorted({line + ("" if section == "all" else " under [%s]" % section)
                                          for _, line, section in entries}))

    findings = []
    for want in wanted:
        same = [e for e in active if identity(e[1]) == identity(want)]
        if not same:
            findings.append(Finding(MISSING, "config.txt " + want))
        elif any(line != want for _, line, _ in same):
            findings.append(Finding(DIFFERS, "config.txt " + want, said(same)))
        else:
            findings.append(Finding(OK, "config.txt " + want))
    for gone in removed:
        same = [e for e in active if identity(e[1]) == identity(gone)]
        findings.append(Finding(DIFFERS, "config.txt without " + gone, said(same)) if same
                        else Finding(OK, "config.txt without " + gone))
    return findings


def boot_edit(text: str, wanted: List[str], removed: List[str], filters: Tuple[str, ...] = ()) -> str:
    """The new config.txt. Lines in the way are commented out, never deleted; what is missing goes in one marked block.
    Returns `text` itself when nothing has to change."""
    if all(f.status == OK for f in boot_findings(text, wanted, removed, filters)):
        return text
    lines = text.splitlines()
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if len(begins) != len(ends) or len(begins) > 1 or (begins and begins[0] > ends[0]):
        raise Problem("config.txt: the marked block of an earlier run is damaged; mend its two marker lines by hand")
    wants = {identity(w): w for w in wanted}
    gone = {identity(r) for r in removed}
    active = applying(lines, filters)
    present = set()
    for index in sorted({e[0] for e in active}):
        here = [setting for i, setting, _ in active if i == index]
        wrong = [x for x in here if identity(x) in gone
                 or (identity(x) in wants and (x != wants[identity(x)] or identity(x) in present))]
        kept = [x for x in here if x not in wrong]
        present.update(identity(x) for x in kept if identity(x) in wants)
        if wrong:
            # Parameters on later lines stay: one the removed overlay does not have is the board's own (`spi=on`).
            lines[index] = "\n".join([OFF_MARK + lines[index]] + kept)
    missing = [w for w in wanted if identity(w) not in present]
    if missing:
        # `dtoverlay=` ends the previous overlay: a dtparam after it is the board's own again. Overlays go last.
        plain = [w for w in missing if not w.startswith("dtoverlay=")]
        overlays = [w for w in missing if w.startswith("dtoverlay=")]
        added = ["[all]", "dtoverlay="] + plain + overlays + ["dtoverlay="]
        if begins:
            end = next(i for i, line in enumerate(lines) if line.strip() == END)
            lines[end:end] = added
        else:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ["", BEGIN] + added + [END]
    return "\n".join(lines) + "\n"


def cmdline_edit(text: str, add: List[str], remove: List[str]) -> str:
    """The kernel's command line stays one line, and keeps its root, or nothing is written."""
    tokens = text.split()
    if not any(t.startswith("root=") for t in tokens):
        raise Problem("cmdline.txt has no root=: it is left alone")
    new = [t for t in tokens if t not in remove]
    for token in add:
        if token in new:
            continue
        if "=" in token:
            new = [t for t in new if t.split("=")[0] != token.split("=")[0]]
        new.append(token)
    return text if new == tokens else " ".join(new) + "\n"


# -- the board ------------------------------------------------------------------------------------

def same_but_comments(a: str, b: str) -> bool:
    def strip(text: str) -> List[str]:
        lines = (re.sub(r"\s+#.*$", "", line).rstrip() for line in text.splitlines())
        return [line for line in lines if line.strip() and (not line.lstrip().startswith("#") or line.startswith("#!"))]
    return strip(a) == strip(b)


def dig(data: Any, path: Tuple[str, ...]) -> Tuple[bool, Any]:
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return False, None
        data = data[key]
    return True, data


def leaves(tree: Dict[str, Any], prefix: Tuple[str, ...] = ()) -> List[Tuple[Tuple[str, ...], Any]]:
    out: List[Tuple[Tuple[str, ...], Any]] = []
    for key, value in (tree or {}).items():
        if isinstance(value, dict):
            out += leaves(value, prefix + (key,))
        else:
            out.append((prefix + (key,), value))
    return out


def put(data: Dict[str, Any], path: Tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        if not isinstance(data.get(key), dict):
            data[key] = {}
        data = data[key]
    data[path[-1]] = value


def version_of(text: str) -> Optional[Tuple[int, ...]]:
    match = re.search(r"(?<![0-9.])([0-9]+)\.([0-9]+)\.([0-9]+)", text)
    return tuple(int(part) for part in match.groups()) if match else None


def dotted(version: Tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


def named(path: Tuple[str, ...]) -> str:
    return ".".join(path)


def ours(path: Tuple[str, ...], voice: Dict[str, Any], starting: Dict[Tuple[str, ...], Any],
         written: Dict[str, Any]) -> bool:
    """Whether a measured setting may be changed: nothing is there, or what is there is what this tool last wrote, or
    (before it has written any) the installer's value or the profile's starting one."""
    found, present = dig(voice, path)
    if not found:
        return True
    if named(path) in written:
        return present == written[named(path)]
    return present in (INSTALLER_VALUES.get(path), starting.get(path))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def restarts_for(dest: str) -> Optional[str]:
    """What has to be restarted for a written file to take effect."""
    if dest.startswith(("~/.config/pipewire/", "~/.config/wireplumber/")):
        return "pipewire"
    if "thalovant-voice-tts.service" in dest:
        return "tts"
    if dest.startswith(("~/.config/systemd/user/thalovant-voice.service.d/", "~/.local/bin/")):
        return "satellite"
    if dest == "/etc/thalovant/devices.yaml":
        return "devices"
    return None


def unattended(report: Dict[str, Any], voice: Dict[str, Any], starting: Dict[Tuple[str, ...], Any],
               written: Dict[str, Any]) -> Tuple[Dict[Tuple[str, ...], Any], List[str]]:
    """Which of a room calibration's results may be kept with nobody watching.

    The room pass hears no person, so it cannot know how quiet a voice is. Every value is worked out from the
    profile's starting one and this measurement alone, so that one noisy day does not stay: never below the starting
    value, higher only as far as the room's floor, the board's own sound or the speaker's tail ask, within bounds.
    A value somebody chose is left alone.
    """
    room = report.get("room") or {}
    settings = report.get("settings") or {}
    targets: Dict[Tuple[str, ...], Any] = {}
    changes: Dict[Tuple[str, ...], Any] = {}
    notes: List[str] = []

    def base(path: Tuple[str, ...]) -> Any:
        return starting.get(path, INSTALLER_VALUES[path])

    settle = ("wake", "follow_up_settle_ms")
    if room.get("delay_ms") is None:
        notes.append("the microphone did not hear the speaker: nothing about the reply's tail was changed")
    elif isinstance(settings.get("follow_up_settle_ms"), (int, float)):
        targets[settle] = int(min(5000, max(base(settle), settings["follow_up_settle_ms"])))
    threshold = ("speech", "rms_threshold")
    floor = room.get("floor")
    if isinstance(floor, (int, float)):
        if 2 * floor > 4 * base(threshold):
            notes.append("the room was too loud to judge the speech threshold (floor %d)" % floor)
        else:
            targets[threshold] = int(max(base(threshold), 2 * floor))
    barge = ("wake", "barge_in_threshold")
    scores = [s for s in (room.get("self_wake_peak"), room.get("speech_self_wake_peak")) if isinstance(s, (int, float))]
    if scores:
        targets[barge] = round(min(0.9, max(base(barge), max(scores) + 0.2)), 2)
    for path, value in targets.items():
        found, present = dig(voice, path)
        if found and present == value:
            continue
        if ours(path, voice, starting, written):
            changes[path] = value
        else:
            notes.append("%s %s kept, as somebody chose it (this room suggests %s)" % (named(path), present, value))
    return changes, notes


class Board:
    def __init__(self, profile: Dict[str, Any], user: User, *, root: str = "/", run: Run = real_run,
                 source: Path = HERE, dry_run: bool = False, say: Callable[[str], None] = print,
                 stamp: Optional[str] = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.sleep = sleep
        self.profile, self.user, self.root, self.run = profile, user, Path(root), run
        self.source, self.dry_run, self.say = source, dry_run, say
        self.stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
        self.vars = {"USER": user.name, "UID": str(user.uid), "HOME": user.home,
                     "SPEECH_DELAY_MS": str(profile.get("speech_delay_ms", 0))}
        self.vars.update({k: str(v) for k, v in (profile.get("vars") or {}).items()})
        self.reboot_needed = False
        spec = profile.get("voice") or {}
        self.starting = dict(leaves(spec.get("starting") or {}))
        self.needs = version_of(str(spec.get("needs") or ""))

    # -- paths and files ----------------------------------------------------------------------

    def where(self, path: str) -> Path:
        path = self.fill(path)
        if path.startswith("~/"):
            path = self.user.home + path[1:]
        return self.root / path.lstrip("/")

    def fill(self, text: str) -> str:
        def value(match: "re.Match[str]") -> str:
            if match.group(1) not in self.vars:
                raise Problem("the profile uses {{%s}} and does not say what it is" % match.group(1))
            return self.vars[match.group(1)]
        return re.sub(r"\{\{([A-Z_]+)\}\}", value, text)

    def theirs(self, path: Path) -> bool:
        """Whether a path is inside the satellite account's home."""
        home = self.root / self.user.home.lstrip("/")
        return home == path or home in path.parents

    @contextlib.contextmanager
    def as_owner(self, path: Path) -> Iterator[None]:
        """File work inside the account's home is done as the account, not as root: a link left there then leads
        nowhere the account could not go by itself."""
        if os.geteuid() != 0 or not self.theirs(path):
            yield
            return
        groups = os.getgroups()
        os.setgroups(os.getgrouplist(self.user.name, self.user.gid))
        os.setegid(self.user.gid)
        os.seteuid(self.user.uid)
        try:
            yield
        finally:
            os.seteuid(0)
            os.setegid(0)
            os.setgroups(groups)

    def read(self, path: Path) -> Optional[str]:
        try:
            with self.as_owner(path):
                return path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise Problem("cannot read %s (%s)" % (path, error)) from error

    def wanted_file(self, item: Dict[str, Any]) -> str:
        return self.fill((self.source / item["src"]).read_text(encoding="utf-8"))

    def backup(self, path: Path) -> None:
        with self.as_owner(path):
            if not path.is_file():
                return
            data = path.read_bytes()
        copy = self.root / BACKUPS.lstrip("/") / self.stamp / str(path.relative_to(self.root))
        if copy.exists():
            return
        copy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        copy.write_bytes(data)
        copy.chmod(0o600)

    def write(self, path: Path, text: str, mode: int) -> None:
        """Replace a file whole, never half. A symbolic link is refused: whoever made it meant something else."""
        with self.as_owner(path):
            if path.is_symlink():
                raise Problem("%s is a symbolic link: it is left alone" % path)
        self.backup(path)
        try:
            with self.as_owner(path):
                path.parent.mkdir(parents=True, exist_ok=True)
                handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".thalovant-")
                try:
                    with os.fdopen(handle, "w", encoding="utf-8") as stream:
                        stream.write(text)
                        stream.flush()
                        os.fsync(stream.fileno())
                    with contextlib.suppress(PermissionError):     # the boot partition is FAT: it has no modes
                        os.chmod(temporary, mode)
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
        except OSError as error:
            raise Problem("cannot write %s (%s)" % (path, error)) from error

    def must(self, command: List[str], user: Optional[User] = None, timeout: float = 900.0) -> str:
        self.say("  $ " + " ".join(shlex.quote(c) for c in command))
        if self.dry_run:
            return ""
        code, out = self.run(command, user, timeout)
        if code != 0:
            raise Problem("%s failed (%d): %s" % (command[0], code, out.strip()[-600:]))
        return out

    # -- what the board is ----------------------------------------------------------------------

    def model(self) -> Tuple[str, str]:
        def read(path: str) -> str:
            return (self.read(self.root / path) or "").replace("\0", "").strip()
        return read("proc/device-tree/model"), read("proc/device-tree/hat/product")

    def model_finding(self) -> Finding:
        model, hat = self.model()
        match = self.profile.get("match") or {}
        wrong = [value for key, value in (("model", model), ("hat", hat)) if match.get(key) and match[key] not in value]
        what = "this board is %s%s" % (model or "unknown", ", with " + hat if hat else "")
        return Finding(DIFFERS if wrong else OK, what, "the profile is for %s" % " / ".join(match.values()) if wrong else "")

    def installed(self, package: str) -> bool:
        code, out = self.run(["dpkg-query", "-W", "-f=${Status}", package], None, 60)
        return code == 0 and "install ok installed" in out

    def driver_present(self) -> bool:
        """Built and installed for the kernel that is running, not only for some other one."""
        driver = self.profile.get("drivers")
        if not driver:
            return True
        _, kernel = self.run(["uname", "-r"], None, 30)
        code, out = self.run(["dkms", "status", "-m", driver["dkms"], "-k", kernel.strip()], None, 60)
        return code == 0 and "installed" in out

    def unit_state(self, unit: str, user: bool) -> str:
        command = ["systemctl"] + (["--user"] if user else []) + ["is-enabled", unit]
        _, out = self.run(command, self.user if user else None, 60)
        return (out.strip().splitlines() or ["unknown"])[0]

    def volume(self, which: str) -> Optional[float]:
        node = "@DEFAULT_AUDIO_SOURCE@" if which == "source" else "@DEFAULT_AUDIO_SINK@"
        code, out = self.run(["wpctl", "get-volume", node], self.user, 30)
        match = re.search(r"([0-9]+\.[0-9]+)", out)
        return float(match.group(1)) if code == 0 and match else None

    def mixer_value(self, control: str) -> Optional[str]:
        code, out = self.run(["amixer", "-c", self.profile["mixer"]["card"], "cget", "name=%s" % control], self.user, 30)
        match = re.search(r"^\s*: values=(\S+)", out, re.M)
        return match.group(1) if code == 0 and match else None

    def voice_path(self) -> Path:
        return self.where("~/.config/thalovant/voice.yaml")

    def voice(self) -> Optional[Dict[str, Any]]:
        text = self.read(self.voice_path())
        if text is None:
            return None
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as error:
            raise Problem("voice.yaml is not YAML (%s)" % error) from error
        if not isinstance(data, dict):
            raise Problem("voice.yaml is not a mapping")
        return data

    def venv(self) -> Optional[Path]:
        """The satellite's Python environment, read from its unit."""
        unit = self.read(self.where("~/.config/systemd/user/thalovant-voice.service")) or ""
        match = re.search(r'^ExecStart="?([^"\s]+)/bin/thalovant-voice\b', unit, re.M)
        return Path(match.group(1).replace("%h", self.user.home)) if match else None

    def package_version(self, module: str) -> Optional[Tuple[int, ...]]:
        venv = self.venv()
        if venv is None:
            return None
        code, out = self.run([str(venv / "bin" / "python"), "-B", "-c",
                              "import %s as m; print(m.__version__)" % module], self.user, 60)
        return version_of(out) if code == 0 else None

    def satellite_too_old(self) -> str:
        """Why the satellite cannot take this profile's settings, or nothing."""
        if self.venv() is None:
            return "the satellite is not installed (or its unit was not understood)"
        have = self.package_version("thalovant_voice")
        if self.needs and (have is None or have < self.needs):
            return "thalovant-voice %s or newer is needed (this board has %s)" % (
                dotted(self.needs), dotted(have) if have else "an unknown one")
        return ""

    def remote_tts(self) -> bool:
        """Whether voice.yaml has the satellite ask another computer for speech."""
        url = str(dig(self.voice() or {}, ("speech", "tts_url"))[1] or "")
        try:
            host = (urlsplit(url if "://" in url else "//" + url).hostname or "").lower()
        except ValueError:
            return False
        own = socket.gethostname().lower()
        if not host or host in ("localhost", own, own + ".local", own + ".lan"):
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return True
        return not (address.is_loopback or address.is_unspecified)

    def wanted_here(self, item: Dict[str, Any]) -> bool:
        if item.get("when") == "remote_tts":
            return self.remote_tts()
        if "when" in item:
            raise Problem("the profile uses an unknown condition %r" % item["when"])
        return True

    def master_volume(self) -> bool:
        return dig(self.voice() or {}, ("audio", "master_volume"))[1] is True

    def audio_levels(self) -> Dict[str, float]:
        """The levels to set. The speaker's is left alone until the satellite is paired, and for good where it *is* the
        satellite's volume (`audio.master_volume`)."""
        audio = self.profile.get("audio") or {}
        levels = {which: audio[which + "_volume"] for which in ("source", "sink") if which + "_volume" in audio}
        if self.voice() is None or self.master_volume():
            levels.pop("sink", None)
        return levels

    # -- a settings file somebody else may own (devices.yaml) -------------------------------------

    def settings_wanted(self, item: Dict[str, Any], have: str) -> Tuple[List[str], bool]:
        """(what the profile needs that the file does not say, whether the file is nobody's own)."""
        try:
            mine = yaml.safe_load(have) or {}
            assert isinstance(mine, dict)
        except (yaml.YAMLError, AssertionError):
            return ["a file that is YAML"], False
        wanted = dict(leaves(yaml.safe_load(self.wanted_file(item)) or {}))
        optional = set(item.get("optional") or [])

        def same(found: Any, value: Any) -> bool:
            # The daemons read an unquoted `true` as the text "true".
            if isinstance(value, str) and isinstance(found, bool):
                return value.lower() == str(found).lower()
            return found == value

        unmet = ["%s: %s" % (named(path), value) for path, value in wanted.items()
                 if named(path) not in optional and not (dig(mine, path)[0] and same(dig(mine, path)[1], value))]
        untouched = self.kept(OURS).get(self.fill(item["dest"])) == digest(have) or all(
            same(value, PACKAGED_DEVICES.get(path)) or (path in wanted and same(value, wanted[path]))
            for path, value in leaves(mine) if value is not None)                  # a section left empty says nothing
        return unmet, untouched

    # -- reboots ------------------------------------------------------------------------------------

    def boot_id(self) -> str:
        return (self.read(self.root / "proc/sys/kernel/random/boot_id") or "").strip()

    def need_reboot(self) -> None:
        """Said before the change is made, so that a run that fails half way still remembers."""
        self.reboot_needed = True
        self.keep(REBOOT_MARK, self.boot_id() + "\n")

    def reboot_pending(self) -> bool:
        mark = self.root / REBOOT_MARK.lstrip("/")
        made = self.read(mark)
        if made is None:
            return False
        # An empty mark names no boot: only a power cut leaves one, and that was a reboot.
        if made.strip() and (not self.boot_id() or made.strip() == self.boot_id()):
            return True
        if not self.dry_run and os.access(mark.parent, os.W_OK):
            mark.unlink()
        return False

    # -- what this tool keeps between runs ---------------------------------------------------------

    def kept(self, name: str) -> Dict[str, Any]:
        try:
            data = json.loads(self.read(self.root / name.lstrip("/")) or "{}")
        except (ValueError, Problem):
            return {}
        return data if isinstance(data, dict) else {}

    def keep(self, name: str, text: str) -> None:
        """Replace one of the tool's own files whole: a power cut leaves the old one or the new one."""
        if self.dry_run:
            return
        target = self.root / name.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=".keep-")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)

    def written(self) -> Dict[str, Any]:
        return self.kept(WRITTEN)

    def remember(self, values: Dict[Tuple[str, ...], Any]) -> None:
        if values:
            data = self.written()
            data.update({named(path): value for path, value in values.items()})
            self.keep(WRITTEN, json.dumps(data, sort_keys=True) + "\n")

    def owed(self) -> List[str]:
        return list(self.kept(OWED).get("restart") or [])

    def owe(self, what: str) -> None:
        """Said before the file is written: a run that stops half way still restarts it next time."""
        if what not in self.owed():
            self.keep(OWED, json.dumps({"restart": self.owed() + [what]}) + "\n")

    def paid(self, what: str) -> None:
        if what in self.owed():
            self.keep(OWED, json.dumps({"restart": [x for x in self.owed() if x != what]}) + "\n")

    # -- check ------------------------------------------------------------------------------------

    def check(self) -> List[Finding]:
        p, out = self.profile, [self.model_finding()]
        if self.reboot_pending():
            out.append(Finding(DIFFERS, "a reboot is waiting", "what was changed at boot is not running yet"))
        for package in (p.get("packages") or []) + (p.get("packages_without_recommends") or []) + (p.get("manual_packages") or []):
            out.append(Finding(OK if self.installed(package) else MISSING, "package " + package))
        if p.get("drivers"):
            out.append(Finding(OK if self.driver_present() else MISSING, "driver " + p["drivers"]["dkms"]))
            for unit in p["drivers"].get("services", []):
                state = self.unit_state(unit, False)
                out.append(Finding(OK if state == "enabled" else DIFFERS, "service %s enabled" % unit, state))
        boot = p.get("boot") or {}
        config = self.read(self.where("/boot/firmware/config.txt"))
        if config is not None:
            filters = tuple(boot.get("filters") or ())
            out += boot_findings(config, boot.get("set") or [], boot.get("remove") or [], filters)
            for _, line, _ in applying(config.splitlines(), filters):
                if line.startswith("include "):
                    out.append(Finding(DIFFERS, "config.txt " + line, "what that file sets was not looked at"))
        elif boot:
            out.append(Finding(MISSING, "/boot/firmware/config.txt"))
        tokens = (self.read(self.where("/boot/firmware/cmdline.txt")) or "").split()
        for token in boot.get("cmdline_add") or []:
            out.append(Finding(OK if token in tokens else MISSING, "cmdline " + token))
        for token in boot.get("cmdline_remove") or []:
            out.append(Finding(DIFFERS if token in tokens else OK, "cmdline without " + token))
        for item in p.get("files") or []:
            out += self.file_findings(item)
        for item in p.get("directories") or []:
            path = self.where(item["path"])
            if not path.is_dir():
                out.append(Finding(MISSING, item["path"]))
            else:
                mode = path.stat().st_mode & 0o777
                out.append(Finding(OK if mode == int(item["mode"], 8) else DIFFERS, item["path"], "mode %o" % mode))
        services = p.get("services") or {}
        for key, user, good in (("enable", False, ("enabled",)), ("disable", False, ("disabled", "masked", "not-found")),
                                ("mask", False, ("masked",)), ("user_enable", True, ("enabled",)),
                                ("user_mask", True, ("masked",))):
            for unit in services.get(key) or []:
                state = self.unit_state(unit, user)
                out.append(Finding(OK if state in good else DIFFERS, "%s %s" % (key.replace("_", " "), unit), state))
        linger = self.where("/var/lib/systemd/linger/" + self.user.name).exists()
        out.append(Finding(OK if linger else MISSING, "the account's services start without a login (linger)"))
        mixer = p.get("mixer")
        for control, value in (mixer or {}).get("controls", {}).items():
            have = self.mixer_value(control)
            out.append(Finding(OK if have == value else DIFFERS, "mixer %s = %s" % (control, value), "" if have == value else "has %s" % have))
        for which, want in self.audio_levels().items():
            have = self.volume(which)
            good = have is not None and abs(have - want) < 0.005
            out.append(Finding(OK if good else DIFFERS, "PipeWire %s volume %.2f" % (which, want), "" if good else "has %s" % have))
        out += self.voice_findings()
        return out

    def file_findings(self, item: Dict[str, Any]) -> List[Finding]:
        path, name = self.where(item["dest"]), self.fill(item["dest"])
        have = self.read(path)
        if not self.wanted_here(item):
            if have is not None and same_but_comments(have, self.wanted_file(item)):
                return [Finding(DIFFERS, name, "switches the board's own synthesiser off, and voice.yaml names no other")]
            return [Finding(OK, name + " not needed", "speech is made on the board")]
        if have is None:
            return [Finding(MISSING, name)]
        if item.get("yaml"):
            unmet, _ = self.settings_wanted(item, have)
            return [Finding(DIFFERS, name, "does not say " + "; ".join(unmet)) if unmet else Finding(OK, name)]
        want = self.wanted_file(item)
        if have == want:
            found = [Finding(OK, name)]
        elif same_but_comments(have, want):
            found = [Finding(OK, name, "comments differ")]
        else:
            found = [Finding(DIFFERS, name)]
        if int(item.get("mode", "644"), 8) & 0o100 and not path.stat().st_mode & 0o100:
            found.append(Finding(DIFFERS, name + " is not executable"))
        return found

    def voice_findings(self) -> List[Finding]:
        voice = self.voice()
        if voice is None:
            return [Finding(MISSING, "voice.yaml", "pair the satellite first")]
        too_old = self.satellite_too_old()
        out = [Finding(DIFFERS, "the satellite", too_old)] if too_old else []
        for path, want in leaves((self.profile.get("voice") or {}).get("settings") or {}):
            found, have = dig(voice, path)
            good = found and have == want
            out.append(Finding(OK if good else DIFFERS, "voice.yaml %s = %s" % (named(path), want),
                               "" if good else "has %s" % (have if found else "nothing")))
        for path, start in self.starting.items():
            found, have = dig(voice, path)
            out.append(Finding(OK if found else MISSING, "voice.yaml %s" % named(path),
                               "%s; measured on one unit: %s" % (have, start) if found else "starts at %s" % start))
        return out

    # -- apply ------------------------------------------------------------------------------------

    def apply(self, *, overclock: bool = False, force: bool = False, calibrate: bool = True,
              tools_wheel: Optional[str] = None) -> int:
        """Set the board up. Returns the exit code: 0 done, 3 reboot and run again, 4 not calibrated."""
        p = self.profile
        if p.get("check_only"):
            raise Problem("the %s profile only checks: %s" % (p["name"], p["check_only"]))
        model = self.model_finding()
        if model.status != OK and not force:
            raise Problem("%s; %s. --force applies it anyway" % (model.what, model.detail))
        self.apply_packages()
        self.apply_boot(overclock)
        self.apply_files()
        self.apply_services()
        missing = [x for x in p.get("manual_packages") or [] if not self.installed(x)]
        if missing:
            self.say("Install by hand (a private release): %s, then run this again." % ", ".join(missing))
        if self.reboot_needed or self.reboot_pending():
            self.say("Reboot, then run the same command again: the audio levels and the calibration need the new boot.")
            return 3
        if "devices" in self.owed():
            for unit in (p.get("services") or {}).get("enable", []):
                if unit.startswith("thalovant-") and self.unit_state(unit, False) == "enabled":
                    self.must(["systemctl", "restart", unit])
            self.paid("devices")
        self.apply_audio("pipewire" in self.owed())
        if "pipewire" in self.owed():
            self.owe("satellite")                           # it records through what was just restarted
            self.paid("pipewire")
        voice = self.apply_voice()
        if voice:
            self.owe("satellite")
        if "tts" in self.owed():
            self.restart_user_unit("thalovant-voice-tts.service")
            self.paid("tts")
        if "satellite" in self.owed():
            self.restart_satellite()
            self.paid("satellite")
        if tools_wheel:
            self.install_tools(tools_wheel)
        if missing or voice is None:
            if calibrate:
                self.say("Not calibrated: the board is not wholly set up yet.")
            return 2
        if calibrate and not self.calibrate():
            return 4
        return 0

    def apply_packages(self) -> None:
        apt = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
        groups = [(self.profile.get(key) or [], extra) for key, extra in
                  (("packages", []), ("packages_without_recommends", ["--no-install-recommends"]))]
        groups = [([x for x in names if not self.installed(x)], extra) for names, extra in groups]
        if any(names for names, _ in groups):
            self.must(apt + ["update"], timeout=900)
        for names, extra in groups:
            if names:
                self.must(apt + ["install", "-y"] + extra + names, timeout=1800)
        if self.driver_present():
            return
        script = self.source.parent / self.profile["drivers"]["script"]
        if not script.is_file():
            raise Problem("the driver's installer is not here: %s (run from a checkout of thalovant-devices)" % script)
        self.need_reboot()
        self.must(["sh", str(script)], timeout=1800)
        if not self.dry_run:
            os.sync()

    def apply_boot(self, overclock: bool) -> None:
        boot = self.profile.get("boot") or {}
        if not boot:
            return
        filters = tuple(boot.get("filters") or ())
        wanted = list(boot.get("set") or []) + (list(boot.get("overclock") or []) if overclock else [])
        # Both are worked out before either is written: a file that cannot be changed safely stops both.
        edits = []
        for name, edit in (("config.txt", lambda t: boot_edit(t, wanted, boot.get("remove") or [], filters)),
                           ("cmdline.txt", lambda t: cmdline_edit(t, boot.get("cmdline_add") or [],
                                                                  boot.get("cmdline_remove") or []))):
            path = self.where("/boot/firmware/" + name)
            old = self.read(path)
            if old is None:
                raise Problem("there is no %s: this profile is for Raspberry Pi OS Bookworm or later" % path)
            new = edit(old)
            if new != old:
                edits.append((path, new))
        for path, new in edits:
            self.say("  writes " + str(path))
            self.need_reboot()
            if not self.dry_run:
                self.write(path, new, 0o755)
        if edits and not self.dry_run:
            os.sync()                                          # the boot partition is FAT: leave nothing in memory

    def apply_files(self) -> List[str]:
        """The destinations that were (or, dry, would be) written or removed."""
        written = []
        for item in self.profile.get("directories") or []:
            path = self.where(item["path"])
            if not self.dry_run:
                with self.as_owner(path):
                    path.mkdir(parents=True, exist_ok=True)
                    os.chmod(path, int(item["mode"], 8))
        for item in self.profile.get("files") or []:
            path, want, dest = self.where(item["dest"]), self.wanted_file(item), self.fill(item["dest"])
            have = self.read(path)
            mode = int(item.get("mode", "644"), 8)
            if not self.wanted_here(item):
                if have is not None and same_but_comments(have, want):
                    self.say("  removes %s (speech is made on the board)" % path)
                    self.owe_for(item["dest"])
                    if not self.dry_run:
                        self.backup(path)
                        with self.as_owner(path):
                            path.unlink()
                    written.append(dest)
                continue
            if have is not None and item.get("yaml"):
                unmet, untouched = self.settings_wanted(item, have)
                if not unmet:
                    continue
                if not untouched:
                    self.say("  %s has your own settings and is kept. Add to it: %s" % (path, "; ".join(unmet)))
                    continue
            elif have is not None and (have == want or same_but_comments(have, want)):
                with self.as_owner(path):
                    if mode & 0o100 and not path.stat().st_mode & 0o100 and not self.dry_run:
                        os.chmod(path, mode)
                continue
            self.say("  writes " + str(path))
            if dest.startswith(AT_BOOT):
                self.need_reboot()
            self.owe_for(item["dest"])
            if not self.dry_run:
                self.write(path, want, mode)
                if item.get("yaml"):
                    self.keep(OURS, json.dumps(dict(self.kept(OURS), **{dest: digest(want)})) + "\n")
            written.append(dest)
        if written and not self.dry_run:
            os.sync()
        return written

    def owe_for(self, dest: str) -> None:
        what = restarts_for(dest)
        if what:
            self.owe(what)

    def apply_services(self) -> None:
        services = self.profile.get("services") or {}
        self.must(["systemctl", "daemon-reload"])
        for unit in (self.profile.get("drivers") or {}).get("services", []):
            if self.unit_state(unit, False) != "enabled":
                self.must(["systemctl", "enable", unit])
        for key, verb in (("mask", ["mask"]), ("disable", ["disable", "--now"]), ("enable", ["enable", "--now"])):
            for unit in services.get(key) or []:
                state = self.unit_state(unit, False)
                done = {"enable": ("enabled",), "disable": ("disabled", "masked", "not-found"), "mask": ("masked",)}[key]
                if key == "enable" and state == "not-found":
                    self.say("  %s is not installed yet: not enabled" % unit)
                elif state not in done:
                    self.must(["systemctl"] + verb + [unit])
        self.must(["loginctl", "enable-linger", self.user.name])
        self.must(["systemctl", "--user", "daemon-reload"], self.user)
        for key, verb in (("user_mask", ["mask", "--now"]), ("user_enable", ["enable", "--now"])):
            for unit in services.get(key) or []:
                if self.unit_state(unit, True) != ("masked" if key == "user_mask" else "enabled"):
                    self.must(["systemctl", "--user"] + verb + [unit], self.user)

    def apply_audio(self, files_changed: bool = False) -> bool:
        """Mixer and levels. PipeWire is restarted only when its files changed; True when it was."""
        mixer = self.profile.get("mixer")
        if mixer:
            wrong = [(c, v) for c, v in mixer["controls"].items() if self.mixer_value(c) != v]
            for control, value in wrong:
                self.must(["amixer", "-q", "-c", mixer["card"], "cset", "name=%s" % control, value])
            if wrong:
                self.must(["alsactl", "store"])
        if files_changed:
            self.must(["systemctl", "--user", "restart", "pipewire.service", "wireplumber.service"], self.user)
        if not self.dry_run:
            self.wait_for_audio()
        for which, want in self.audio_levels().items():
            have = self.volume(which)
            if have is None or abs(have - want) >= 0.005:
                node = "@DEFAULT_AUDIO_SOURCE@" if which == "source" else "@DEFAULT_AUDIO_SINK@"
                self.must(["wpctl", "set-volume", node, "%.2f" % want], self.user)
        return files_changed

    def wait_for_audio(self, tries: int = 60) -> None:
        echo = (self.profile.get("vars") or {}).get("ECHO_SOURCE")
        # The canceller's own source appears even without the card under it.
        nodes = [x for x in [echo] + list((self.profile.get("audio") or {}).get("nodes") or []) if x]
        for _ in range(tries):
            code, out = self.run(["pw-cli", "ls", "Node"], self.user, 30)
            if code == 0 and all('"%s"' % node in out for node in nodes) and self.volume("source") is not None:
                return
            self.sleep(1.0)
        raise Problem("PipeWire did not bring up %s: check `journalctl --user -u pipewire`"
                      % (", ".join(nodes) or "the sound card"))

    def apply_voice(self) -> Optional[bool]:
        """True: written. False: nothing to change. None: the settings could not be applied."""
        voice = self.voice()
        if voice is None:
            self.say("voice.yaml is not there yet: pair the satellite, then run this again.")
            return None
        too_old = self.satellite_too_old()
        if too_old:
            self.say("voice.yaml left as it is: %s. Update the satellite, then run this again." % too_old)
            return None
        spec = self.profile.get("voice") or {}
        changes = {path: value for path, value in leaves(spec.get("settings") or {}) if dig(voice, path) != (True, value)}
        written = self.written()
        starts = {}
        for path, start in self.starting.items():
            found, present = dig(voice, path)
            first = named(path) not in written
            if not found or (first and present == INSTALLER_VALUES.get(path) and present != start):
                changes[path] = starts[path] = start
            elif first:
                starts[path] = start if present == start else None          # None: somebody's own, for good
        done = self.set_voice(changes)
        if done is not None:
            self.remember(starts)
        return done

    def set_voice(self, changes: Dict[Tuple[str, ...], Any]) -> Optional[bool]:
        """Write settings into voice.yaml, after the installed satellite's own loader has accepted the new file."""
        voice = self.voice()
        if voice is None:
            return None
        changes = {path: value for path, value in changes.items() if dig(voice, path) != (True, value)}
        if not changes:
            return False
        for path, value in changes.items():
            self.say("  voice.yaml %s: %s -> %s" % (named(path), dig(voice, path)[1], value))
            put(voice, path, value)
        if self.dry_run:
            return True
        venv = self.venv()
        if venv is None:
            self.say("voice.yaml left as it is: the satellite's environment was not found, so the change cannot be tried.")
            return None
        path = self.voice_path()
        head = []
        for line in (self.read(path) or "").splitlines(keepends=True):     # the installer reads the comment block at the top
            if line.strip() and not line.lstrip().startswith("#"):
                break
            head.append(line)
        text = "".join(head) + yaml.safe_dump(voice, sort_keys=False, allow_unicode=True)
        trial = path.with_name(".thalovant-board-voice.yaml")
        with self.as_owner(path):
            mode = path.stat().st_mode & 0o777
        self.write(trial, text, 0o600)
        try:
            code, out = self.run([str(venv / "bin" / "python"), "-B", "-c", TRY_VOICE,
                                  self.user.home + "/.config/thalovant/" + trial.name], self.user, 60)
        finally:
            with self.as_owner(trial):
                if trial.exists():
                    trial.unlink()
        if code != 0:
            lines = out.strip().splitlines()
            self.say("voice.yaml left as it is: the installed satellite refuses the change (%s)"
                     % (lines[-1][-300:] if lines else "no reason given"))
            return None
        self.owe("satellite")
        self.write(path, text, mode)
        return True

    def restart_user_unit(self, unit: str) -> None:
        if self.unit_state(unit, True) == "enabled":
            self.must(["systemctl", "--user", "restart", unit], self.user)

    def restart_satellite(self) -> None:
        self.restart_user_unit("thalovant-voice.service")

    # -- calibration ------------------------------------------------------------------------------

    def install_tools(self, wheel: str) -> None:
        found = version_of(Path(wheel).name)
        if found is None or found < TOOLS_NEEDED:
            self.say("Not installed: %s is older than %s, which the calibration needs."
                     % (Path(wheel).name, dotted(TOOLS_NEEDED)))
            return
        venv = self.venv()
        if venv is None:
            self.say("The satellite's environment was not found: the calibration tool is not installed.")
            return
        self.must([str(venv / "bin" / "python"), "-m", "pip", "install", "--no-deps", "--force-reinstall", wheel], self.user)

    def listening(self, tries: int = 90) -> bool:
        """Wait for the satellite to say it is listening: measuring while it starts or talks measures that."""
        status = self.where("~/.local/state/thalovant/voice-state.json")
        for attempt in range(tries):
            try:
                found = json.loads(self.read(status) or "{}")
                state, pid = found.get("state"), found.get("pid")
            except (ValueError, AttributeError, Problem):
                state, pid = None, None
            # A satellite that died uncleanly leaves its last word behind: its process must be there.
            if state == "listening" and (not isinstance(pid, int) or (self.root / "proc" / str(pid)).exists()):
                return True
            if attempt + 1 < tries:
                self.sleep(1.0)
        return False

    def calibrate(self) -> bool:
        """The satellite's own room pass, with nobody there; keeps only what `unattended` allows."""
        if self.reboot_pending() and not self.dry_run:
            self.say("Not calibrated: reboot the board first.")
            return False
        venv = self.venv()
        tool = venv / "bin" / "thalovant-voice-tools" if venv else None
        if tool is None or not (self.root / str(tool).lstrip("/")).exists():
            self.say("Not calibrated: thalovant-voice-tools is not installed beside the satellite.")
            return False
        if self.voice() is None:
            self.say("Not calibrated: pair the satellite first.")
            return False
        version = self.package_version("thalovant_voice_tools")
        if version is None or version < TOOLS_NEEDED:
            self.say("Not calibrated: thalovant-voice-tools %s or newer is needed (this board has %s). Older versions "
                     "play their test sound at full strength." % (dotted(TOOLS_NEEDED),
                                                                  dotted(version) if version else "an unknown one"))
            return False
        command = [str(tool), "--config", self.user.home + "/.config/thalovant/voice.yaml",
                   "calibrate", "--json", "--room-only", "--no-prompt"]
        if self.dry_run:
            self.say("  $ " + " ".join(command))
            return True
        self.sleep(5.0)                                     # a satellite just restarted has not said so yet
        if not self.listening():
            self.say("Not calibrated: the satellite is not listening (`thalovant-voice status` says why).")
            return False
        self.say("Calibrating: the board plays a test sound and a sentence, and listens.")
        code, out = self.run(command, self.user, 180)
        report = None
        for line in out.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("event") == "report":
                report = event
        if code != 0 or report is None:
            self.say("Not calibrated: the tool failed (%d): %s" % (code, out.strip()[-400:]))
            return False
        room = report.get("room") or {}
        self.say("  floor %s, delay %s ms, tail %s ms, own sound on the wake model %s" % (
            room.get("floor"), room.get("delay_ms"), room.get("speech_tail_ms", room.get("tail_ms")),
            room.get("speech_self_wake_peak", room.get("self_wake_peak"))))
        changes, notes = unattended(report, self.voice() or {}, self.starting, self.written())
        for note in notes:
            self.say("  " + note)
        if not changes:
            return True
        if not self.set_voice(changes):
            return False
        self.remember(changes)
        self.restart_satellite()
        self.paid("satellite")
        return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="board.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    for name in ("check", "apply", "calibrate"):
        command = sub.add_parser(name)
        command.add_argument("board")
        command.add_argument("--user", default=os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name,
                             help="the account the satellite runs as")
        if name != "check":
            command.add_argument("--dry-run", action="store_true", help="say what would be done; change nothing")
        if name == "apply":
            command.add_argument("--overclock", action="store_true", help="also the profile's overclock")
            command.add_argument("--force", action="store_true", help="apply to a board the profile does not name")
            command.add_argument("--no-calibrate", action="store_true")
            command.add_argument("--tools-wheel", help="a thalovant-voice-tools wheel to install first")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            for name in profile_names():
                print("%-8s %s" % (name, load_profile(name)["title"]))
            return 0
        profile = load_profile(args.board)
        user = find_user(args.user)
        board = Board(profile, user, dry_run=getattr(args, "dry_run", False))
        if args.command == "check":
            findings = board.check()
            for f in findings:
                if f.status != OK or f.detail:
                    print("%-8s %s%s" % (f.status, f.what, "  (%s)" % f.detail if f.detail else ""))
            bad = [f for f in findings if f.status in (DIFFERS, MISSING)]
            print("%d checks, %d not as the profile says" % (len(findings), len(bad)))
            return 1 if bad else 0
        if user.uid == 0:
            raise Problem("--user must be the account the satellite runs as, not root")
        if os.geteuid() != 0 and not args.dry_run:
            raise Problem("%s needs sudo" % args.command)
        if args.command == "calibrate":
            return 0 if board.calibrate() else 4
        return board.apply(overclock=args.overclock, force=args.force, calibrate=not args.no_calibrate,
                           tools_wheel=args.tools_wheel)
    except Problem as error:
        print("board.py: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
