#!/usr/bin/env python3
"""Compare a board with its profile, or set it up from it.

    board.py list
    board.py check BOARD [--user NAME]                  read only: what differs from the profile
    sudo board.py apply BOARD --user NAME [--dry-run]   set the board up; safe to run again
    sudo board.py calibrate BOARD --user NAME           measure the room and keep what is safe to keep

A profile (`<board>/board.yaml`) holds what the *hardware* needs: packages, boot settings, audio files, services,
mixer levels and the satellite's audio settings. It holds no identity, no pairing, no server address and no wake
word. Values measured on one unit are only a starting point: `apply` writes them where `voice.yaml` has nothing, then
runs the satellite's room calibration.

`apply` keeps a copy of every file it changes under /var/lib/thalovant-devices/board-backups/.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

import yaml

HERE = Path(__file__).resolve().parent
BACKUPS = "/var/lib/thalovant-devices/board-backups"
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


def unconditional(lines: List[str]) -> List[Tuple[int, str]]:
    """The lines every board obeys: before any [filter], and under [all]."""
    section, found = "all", []
    for index, raw in enumerate(lines):
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
        elif line and section == "all":
            found.append((index, line))
    return found


def boot_findings(text: str, wanted: List[str], removed: List[str]) -> List[Finding]:
    active = unconditional(text.splitlines())
    findings = []
    for want in wanted:
        same = [line for _, line in active if identity(line) == identity(want)]
        if not same:
            findings.append(Finding(MISSING, "config.txt " + want))
        elif any(line != want for line in same):
            findings.append(Finding(DIFFERS, "config.txt " + want, "has " + ", ".join(sorted(set(same)))))
        else:
            findings.append(Finding(OK, "config.txt " + want))
    for gone in removed:
        same = [line for _, line in active if identity(line) == identity(gone)]
        if same:
            findings.append(Finding(DIFFERS, "config.txt without " + gone, "has " + ", ".join(same)))
        else:
            findings.append(Finding(OK, "config.txt without " + gone))
    return findings


def boot_edit(text: str, wanted: List[str], removed: List[str]) -> str:
    """The new config.txt. Lines in the way are commented out, never deleted; what is missing goes in one marked block
    at the end. Returns `text` itself when nothing has to change."""
    if all(f.status == OK for f in boot_findings(text, wanted, removed)):
        return text
    lines, inside = [], False
    for line in text.splitlines():
        if line.strip() == BEGIN:
            inside = True
        elif line.strip() == END:
            inside = False
        elif not inside:
            lines.append(line)
    wants = {identity(w): w for w in wanted}
    gone = {identity(r) for r in removed}
    present = set()
    for index, line in unconditional(lines):
        key = identity(line)
        if key in gone or (key in wants and (line != wants[key] or key in present)):
            lines[index] = OFF_MARK + lines[index]
        elif key in wants:
            present.add(key)
    missing = [w for w in wanted if identity(w) not in present]
    if missing:
        # `dtoverlay=` ends the previous overlay: a dtparam after it is the board's own again. Overlays go last.
        plain = [w for w in missing if not w.startswith("dtoverlay=")]
        overlays = [w for w in missing if w.startswith("dtoverlay=")]
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", BEGIN, "[all]", "dtoverlay="] + plain + overlays + ["dtoverlay=", END]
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


def unattended(report: Dict[str, Any], voice: Dict[str, Any]) -> Tuple[Dict[Tuple[str, ...], Any], List[str]]:
    """Which of a room calibration's results may be kept with nobody watching.

    The room pass hears no person, so it cannot know how quiet a voice is: it may make the satellite less sensitive
    only where what it measured (the floor, the board's own sound) says the present setting would misfire. The
    settle time is a plain measurement and is taken as it is.
    """
    room = report.get("room") or {}
    settings = report.get("settings") or {}
    changes: Dict[Tuple[str, ...], Any] = {}
    notes: List[str] = []
    if room.get("delay_ms") is None:
        notes.append("the microphone did not hear the speaker: nothing about the reply's tail was changed")
    elif "follow_up_settle_ms" in settings:
        changes[("wake", "follow_up_settle_ms")] = settings["follow_up_settle_ms"]
    floor = room.get("floor")
    if isinstance(floor, (int, float)):
        present = dig(voice, ("speech", "rms_threshold"))[1]
        present = present if isinstance(present, (int, float)) else 500
        needed = int(2 * floor)
        if needed > present:
            changes[("speech", "rms_threshold")] = needed
        else:
            notes.append("speech threshold %d kept: the room's floor is %d" % (present, floor))
    scores = [s for s in (room.get("self_wake_peak"), room.get("speech_self_wake_peak")) if isinstance(s, (int, float))]
    if scores:
        present = dig(voice, ("wake", "barge_in_threshold"))[1]
        present = present if isinstance(present, (int, float)) else 0.7
        needed = round(min(0.95, max(scores) + 0.2), 2)
        if needed > present:
            changes[("wake", "barge_in_threshold")] = needed
        else:
            notes.append("barge-in threshold %s kept: the board's own sound scored %.2f" % (present, max(scores)))
    return changes, notes


class Board:
    def __init__(self, profile: Dict[str, Any], user: User, *, root: str = "/", run: Run = real_run,
                 source: Path = HERE, dry_run: bool = False, say: Callable[[str], None] = print,
                 stamp: Optional[str] = None) -> None:
        self.profile, self.user, self.root, self.run = profile, user, Path(root), run
        self.source, self.dry_run, self.say = source, dry_run, say
        self.stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
        self.vars = {"USER": user.name, "UID": str(user.uid), "HOME": user.home,
                     "SPEECH_DELAY_MS": str(profile.get("speech_delay_ms", 0))}
        self.vars.update({k: str(v) for k, v in (profile.get("vars") or {}).items()})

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
        driver = self.profile.get("drivers")
        if not driver:
            return True
        code, out = self.run(["dkms", "status", driver["dkms"]], None, 60)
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

    # -- check ------------------------------------------------------------------------------------

    def check(self) -> List[Finding]:
        p, out = self.profile, [self.model_finding()]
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
            out += boot_findings(config, boot.get("set") or [], boot.get("remove") or [])
        elif boot:
            out.append(Finding(MISSING, "/boot/firmware/config.txt"))
        tokens = (self.read(self.where("/boot/firmware/cmdline.txt")) or "").split()
        for token in boot.get("cmdline_add") or []:
            out.append(Finding(OK if token in tokens else MISSING, "cmdline " + token))
        for token in boot.get("cmdline_remove") or []:
            out.append(Finding(DIFFERS if token in tokens else OK, "cmdline without " + token))
        for item in p.get("files") or []:
            path, name = self.where(item["dest"]), self.fill(item["dest"])
            have = self.read(path)
            if have is None:
                out.append(Finding(MISSING, name))
                continue
            want = self.wanted_file(item)
            if have == want:
                out.append(Finding(OK, name))
            elif same_but_comments(have, want):
                out.append(Finding(OK, name, "comments differ"))
            else:
                out.append(Finding(DIFFERS, name))
            if item.get("mode") and not path.stat().st_mode & 0o100 and int(item["mode"], 8) & 0o100:
                out.append(Finding(DIFFERS, name + " is not executable"))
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
        for which in ("source", "sink"):
            want = (p.get("audio") or {}).get(which + "_volume")
            if want is None:
                continue
            have = self.volume(which)
            good = have is not None and abs(have - want) < 0.005
            out.append(Finding(OK if good else DIFFERS, "PipeWire %s volume %.2f" % (which, want), "" if good else "has %s" % have))
        out += self.voice_findings()
        return out

    def voice_findings(self) -> List[Finding]:
        voice = self.voice()
        if voice is None:
            return [Finding(MISSING, "voice.yaml", "pair the satellite first")]
        out = []
        for path, want in leaves((self.profile.get("voice") or {}).get("settings") or {}):
            found, have = dig(voice, path)
            good = found and have == want
            out.append(Finding(OK if good else DIFFERS, "voice.yaml %s = %s" % (".".join(path), want),
                               "" if good else "has %s" % (have if found else "nothing")))
        for path, start in leaves((self.profile.get("voice") or {}).get("starting") or {}):
            found, have = dig(voice, path)
            out.append(Finding(OK if found else MISSING, "voice.yaml %s (this unit's own)" % ".".join(path),
                               "%s; started at %s" % (have, start) if found else "starts at %s" % start))
        return out

    # -- apply ------------------------------------------------------------------------------------

    def apply(self, *, overclock: bool = False, force: bool = False, calibrate: bool = True,
              tools_wheel: Optional[str] = None) -> bool:
        """Set the board up. Returns False when it stopped for a reboot."""
        p = self.profile
        if p.get("check_only"):
            raise Problem("the %s profile only checks: %s" % (p["name"], p["check_only"]))
        model = self.model_finding()
        if model.status != OK and not force:
            raise Problem("%s; %s. --force applies it anyway" % (model.what, model.detail))
        reboot = self.apply_packages()
        reboot = self.apply_boot(overclock) or reboot
        written = self.apply_files()
        reboot = reboot or any(dest.startswith(AT_BOOT) for dest in written)
        self.apply_services()
        missing = [x for x in p.get("manual_packages") or [] if not self.installed(x)]
        if missing:
            self.say("Install by hand (a private release): %s, then run this again." % ", ".join(missing))
        if reboot:
            self.say("Reboot, then run the same command again: the audio levels and the calibration need the new boot.")
            return False
        restarted = self.apply_audio(any("/pipewire" in d or "/wireplumber" in d for d in written))
        voice = self.apply_voice()
        if restarted or voice or any("/thalovant" in d for d in written):
            self.restart_satellite()
        if tools_wheel:
            self.install_tools(tools_wheel)
        if calibrate:
            self.calibrate()
        return True

    def apply_packages(self) -> bool:
        for key, extra in (("packages", []), ("packages_without_recommends", ["--no-install-recommends"])):
            missing = [x for x in self.profile.get(key) or [] if not self.installed(x)]
            if missing:
                self.must(["apt-get", "install", "-y"] + extra + missing, timeout=1800)
        if self.driver_present():
            return False
        script = self.source.parent / self.profile["drivers"]["script"]
        if not script.is_file():
            raise Problem("the driver's installer is not here: %s (run from a checkout of thalovant-devices)" % script)
        self.must(["sh", str(script)], timeout=1800)
        return True

    def apply_boot(self, overclock: bool) -> bool:
        boot = self.profile.get("boot") or {}
        if not boot:
            return False
        changed = False
        wanted = list(boot.get("set") or []) + (list(boot.get("overclock") or []) if overclock else [])
        for name, edit in (("config.txt", lambda t: boot_edit(t, wanted, boot.get("remove") or [])),
                           ("cmdline.txt", lambda t: cmdline_edit(t, boot.get("cmdline_add") or [],
                                                                  boot.get("cmdline_remove") or []))):
            path = self.where("/boot/firmware/" + name)
            old = self.read(path)
            if old is None:
                raise Problem("there is no %s: this profile is for Raspberry Pi OS Bookworm or later" % path)
            new = edit(old)
            if new != old:
                self.say("  writes " + str(path))
                if not self.dry_run:
                    self.write(path, new, 0o755)
                changed = True
        return changed

    def apply_files(self) -> List[str]:
        """The destinations that were (or, dry, would be) written."""
        written = []
        for item in self.profile.get("directories") or []:
            path = self.where(item["path"])
            if not self.dry_run:
                with self.as_owner(path):
                    path.mkdir(parents=True, exist_ok=True)
                    os.chmod(path, int(item["mode"], 8))
        for item in self.profile.get("files") or []:
            path, want = self.where(item["dest"]), self.wanted_file(item)
            have = self.read(path)
            mode = int(item.get("mode", "644"), 8)
            if have is not None and (have == want or same_but_comments(have, want)):
                with self.as_owner(path):
                    if mode & 0o100 and not path.stat().st_mode & 0o100 and not self.dry_run:
                        os.chmod(path, mode)
                continue
            self.say("  writes " + str(path))
            if not self.dry_run:
                self.write(path, want, mode)
            written.append(self.fill(item["dest"]))
        return written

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
        for which in ("source", "sink"):
            want = (self.profile.get("audio") or {}).get(which + "_volume")
            if want is None:
                continue
            have = self.volume(which)
            if have is None or abs(have - want) >= 0.005:
                node = "@DEFAULT_AUDIO_SOURCE@" if which == "source" else "@DEFAULT_AUDIO_SINK@"
                self.must(["wpctl", "set-volume", node, "%.2f" % want], self.user)
        return files_changed

    def wait_for_audio(self, tries: int = 60, sleep: Callable[[float], None] = time.sleep) -> None:
        echo = (self.profile.get("vars") or {}).get("ECHO_SOURCE")
        for _ in range(tries):
            code, out = self.run(["pw-cli", "ls", "Node"], self.user, 30)
            if code == 0 and (not echo or echo in out):
                return
            sleep(1.0)
        raise Problem("PipeWire did not bring up %s: check `journalctl --user -u pipewire`" % (echo or "the sound card"))

    def apply_voice(self) -> bool:
        voice = self.voice()
        if voice is None:
            self.say("voice.yaml is not there yet: pair the satellite, then run this again.")
            return False
        spec = self.profile.get("voice") or {}
        changes = {path: value for path, value in leaves(spec.get("settings") or {}) if dig(voice, path) != (True, value)}
        changes.update({path: value for path, value in leaves(spec.get("starting") or {}) if not dig(voice, path)[0]})
        return self.set_voice(changes)

    def set_voice(self, changes: Dict[Tuple[str, ...], Any]) -> bool:
        voice = self.voice()
        if voice is None:
            return False
        changes = {path: value for path, value in changes.items() if dig(voice, path) != (True, value)}
        if not changes:
            return False
        for path, value in changes.items():
            self.say("  voice.yaml %s: %s -> %s" % (".".join(path), dig(voice, path)[1], value))
            put(voice, path, value)
        if not self.dry_run:
            path = self.voice_path()
            old = self.read(path) or ""
            head = []
            for line in old.splitlines(keepends=True):         # the installer reads the comment block at the top
                if line.strip() and not line.lstrip().startswith("#"):
                    break
                head.append(line)
            with self.as_owner(path):
                mode = path.stat().st_mode & 0o777
            self.write(path, "".join(head) + yaml.safe_dump(voice, sort_keys=False, allow_unicode=True), mode)
        return True

    def restart_satellite(self) -> None:
        if self.unit_state("thalovant-voice.service", True) == "enabled":
            self.must(["systemctl", "--user", "restart", "thalovant-voice.service"], self.user)

    # -- calibration ------------------------------------------------------------------------------

    def venv(self) -> Optional[Path]:
        """The satellite's Python environment, read from its unit."""
        unit = self.read(self.where("~/.config/systemd/user/thalovant-voice.service")) or ""
        match = re.search(r'^ExecStart="?([^"\s]+)/bin/thalovant-voice\b', unit, re.M)
        return Path(match.group(1).replace("%h", self.user.home)) if match else None

    def tools_version(self, venv: Path) -> Optional[Tuple[int, ...]]:
        code, out = self.run([str(venv / "bin" / "python"), "-c",
                              "import thalovant_voice_tools as t; print(t.__version__)"], self.user, 60)
        return version_of(out) if code == 0 else None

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

    def calibrate(self) -> bool:
        """The satellite's own room pass, with nobody there; keeps only what `unattended` allows."""
        venv = self.venv()
        tool = venv / "bin" / "thalovant-voice-tools" if venv else None
        if tool is None or not (self.root / str(tool).lstrip("/")).exists():
            self.say("Not calibrated: thalovant-voice-tools is not installed beside the satellite.")
            return False
        if self.voice() is None:
            self.say("Not calibrated: pair the satellite first.")
            return False
        version = self.tools_version(venv)
        if version is None or version < TOOLS_NEEDED:
            self.say("Not calibrated: thalovant-voice-tools %s or newer is needed (this board has %s). Older versions "
                     "play their test sound at full strength." % (dotted(TOOLS_NEEDED),
                                                                  dotted(version) if version else "an unknown one"))
            return False
        self.say("Calibrating: the board plays a test sound and a sentence, and listens.")
        command = [str(tool), "--config", self.user.home + "/.config/thalovant/voice.yaml",
                   "calibrate", "--json", "--room-only", "--no-prompt"]
        if self.dry_run:
            self.say("  $ " + " ".join(command))
            return False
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
        changes, notes = unattended(report, self.voice() or {})
        for note in notes:
            self.say("  " + note)
        if self.set_voice(changes):
            self.restart_satellite()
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
            return 0 if board.calibrate() else 1
        board.apply(overclock=args.overclock, force=args.force, calibrate=not args.no_calibrate,
                    tools_wheel=args.tools_wheel)
        return 0
    except Problem as error:
        print("board.py: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
