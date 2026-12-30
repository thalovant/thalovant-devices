# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""One small YAML file for every device, checked field by field.

    /etc/thalovant/devices.yaml

A wrong value never stops a daemon from starting: it is named in the journal and the
default is used, because a light that does not come on is a worse failure than a light
in the wrong colour. A file that is not YAML at all is the one exception that is also
just logged and defaulted, for the same reason.

The two OVOS plugins this package replaces kept their settings in their own JSON files
(`~/.config/OpenVoiceOS/ovos-phal-plugin-aiy-v2.json`, `...-ww-led.json`). Those are read
as the starting point when the YAML does not say otherwise, so a device moved over from
OVOS keeps its colour, its pin and its pulse without anybody retyping them.
"""

from __future__ import annotations

import json
import logging
import os
import pwd
import re
import reprlib
import stat
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .files import read_regular

log = logging.getLogger("thalovant.devices.config")

DEFAULT_PATH = Path("/etc/thalovant/devices.yaml")
ENV_PATH = "THALOVANT_DEVICES_CONFIG"

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

#: Colour names the AIY plugin accepted (`aiy.leds.Color`), and a few more.
COLOURS: Dict[str, Tuple[int, int, int]] = {
    "black": (0, 0, 0), "red": (255, 0, 0), "green": (0, 255, 0), "yellow": (255, 255, 0),
    "blue": (0, 0, 255), "purple": (255, 0, 255), "cyan": (0, 255, 255), "white": (255, 255, 255),
    "orange": (255, 128, 0), "amber": (255, 128, 15), "indigo": (82, 97, 214), "brand": (125, 143, 255),
}


class Section(dict):
    """A dict whose keys read as attributes: `config.mark1.eyes.level`."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error


class Field:
    """One setting: its kind, default and limits."""

    def __init__(self, kind: str, default: Any, *, choices: Optional[Tuple[Any, ...]] = None,
                 lo: Optional[float] = None, hi: Optional[float] = None, nullable: bool = False) -> None:
        self.kind = kind
        self.default = default
        self.choices = choices
        self.lo = lo
        self.hi = hi
        self.nullable = nullable

    def check(self, value: Any) -> Any:
        """The value, cleaned; raises ValueError saying what was wrong."""
        if value is None:
            if self.nullable:
                return None
            raise ValueError("may not be empty")
        kind = self.kind
        if kind == "bool":
            if isinstance(value, bool):
                return value
            raise ValueError("must be true or false")
        if kind in ("int", "float"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("must be a number")
            if value != value or value in (float("inf"), float("-inf")):
                raise ValueError("must be a finite number")
            number = int(value) if kind == "int" else float(value)
            if kind == "int" and number != value:
                raise ValueError("must be a whole number")
            if self.lo is not None and number < self.lo:
                raise ValueError("must be at least %s" % self.lo)
            if self.hi is not None and number > self.hi:
                raise ValueError("must be at most %s" % self.hi)
            return number
        if kind == "str":
            if isinstance(value, bool) and self.choices is not None and str(value).lower() in self.choices:
                value = str(value).lower()          # YAML reads an unquoted `false` as a boolean
            if not isinstance(value, str):
                raise ValueError("must be text")
            if self.choices is not None and value not in self.choices:
                raise ValueError("must be one of %s" % ", ".join(str(c) for c in self.choices))
            return value
        if kind == "path":
            if not isinstance(value, str) or not value.strip():
                raise ValueError("must be a path")
            return value
        if kind == "colour":
            return parse_colour(value)
        if kind == "clock":
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 24 * 60:
                value = "%d:%02d" % divmod(value, 60)      # YAML 1.1 reads an unquoted 22:30 as 22*60+30
            if not isinstance(value, str) or not _CLOCK.match(value.strip()):
                raise ValueError("must be a time such as 22:30")
            hour, minute = value.strip().split(":")
            return "%02d:%s" % (int(hour), minute)
        raise ValueError("unknown kind %r" % kind)


def parse_colour(value: Any) -> Tuple[int, int, int]:
    """`#rrggbb`, `rrggbb`, a name from COLOURS, or [r, g, b]."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 255 for x in value):
        return (int(value[0]), int(value[1]), int(value[2]))
    if isinstance(value, str):
        name = value.strip().lower()
        if name in COLOURS:
            return COLOURS[name]
        match = _HEX.match(name)
        if match:
            raw = int(match.group(1), 16)
            return ((raw >> 16) & 255, (raw >> 8) & 255, raw & 255)
    raise ValueError("must be a colour: a name (%s), #rrggbb or [r, g, b]" % ", ".join(sorted(COLOURS)))


SCHEMA: Dict[str, Any] = {
    "user": Field("str", "", nullable=True),
    "state_dir": Field("path", None, nullable=True),
    "mark1": {
        "simple_mode": Field("bool", False),
        "enabled": Field("str", "auto", choices=("auto", "true", "false")),
        "port": Field("str", "/dev/ttyAMA0"),
        "rate": Field("int", 9600, lo=1200, hi=115200),
        # With firmware 1.5 (firmware/mark1): move to its faster, answered line. Older firmware never is.
        "fast_link": Field("bool", True),
        # Firmware 1.6: the face falls asleep after this long without a word from this program (it crashed, or the
        # Pi hung); at least 45. 0: never.
        "sleep_after": Field("int", 60, lo=0, hi=3600),
        # The Arduino's reset line is on the Pi's GPIO 4 (header pin 7). Left unset, a faceplate
        # that stops answering is only reported, never reset.
        "reset_gpio": Field("int", None, lo=0, hi=57, nullable=True),
        "eyes": {
            "color": Field("colour", (125, 143, 255)),
            "level": Field("int", 30, lo=1, hi=30),
            "idle_blink": Field("bool", True),
            # Firmware 1.6: how long a change of colour takes (0: at once).
            "fade_ms": Field("int", 180, lo=0, hi=2000),
            # While the assistant speaks, the eyes brighten with its voice (firmware 1.5 or later, by day).
            "speech_glow": Field("bool", True),
        },
        "mouth": {
            # What the mouth shows when nothing is going on.
            "idle": Field("str", "blank", choices=("blank", "clock", "smile", "info")),
            # A short smile when a conversation ends.
            "smile_after": Field("bool", True),
            # Firmware 1.6: speaking moves lips of every size, drawn from the sound (false: the seven shapes).
            "lips": Field("bool", True),
            # A running timer counts down on the idle mouth: all the time in its last `timer_focus_minutes`, and in
            # turn with the idle face before that.
            "timers": Field("bool", True),
            "timer_focus_minutes": Field("int", 10, lo=0, hi=99),
            # An alarm due within `alarm_ahead_hours` takes turns with the idle face (at night: one LED).
            "alarms": Field("bool", True),
            "alarm_ahead_hours": Field("int", 18, lo=1, hi=48),
            # Firmware 1.6: how long a scrolling text takes to move one LED (older firmware: always 150).
            "scroll_ms": Field("int", 110, lo=40, hi=400),
        },
        "clock": {
            "style": Field("str", "auto", choices=("auto", "24h", "12h")),
            # How long a time asked for stays on the mouth.
            "show_seconds": Field("float", 8.0, lo=1.0, hi=120.0),
        },
        # `mouth.idle: info`: seconds each page stays, and the quiet weather question behind the temperature.
        "info": {
            "time_seconds": Field("int", 30, lo=1, hi=600),
            "date_seconds": Field("int", 8, lo=0, hi=600),
            "weather_seconds": Field("int", 10, lo=0, hi=600),
            # 0: never ask; only show what somebody asked.
            "weather_every_minutes": Field("int", 30, lo=0, hi=1440),
            "question": Field("str", "what's the weather"),
        },
        "night": {
            "enabled": Field("bool", True),
            "start": Field("clock", "22:00"),
            "end": Field("clock", "06:00"),
            "eyes_level": Field("int", 4, lo=1, hi=30),
            # The mouth's brightness at night, 1 to 16 (firmware 1.5; by day it is 16).
            "mouth_level": Field("int", 3, lo=1, hi=16),
            # Whether an idle clock stays lit at night.
            "clock": Field("bool", False),
        },
        "speech": {
            # sync: the satellite's viseme timeline; flap: a generic mouth movement; static: one shape.
            "mouth": Field("str", "auto", choices=("auto", "sync", "flap", "static")),
            "sync_file": Field("path", None, nullable=True),
            # How far ahead of the sound the mouth shape is chosen, for the serial line and the LEDs.
            "lead_ms": Field("int", 60, lo=0, hi=500),
        },
        "messages": {
            "notifications": Field("bool", True),
            "cards": Field("bool", True),
            # What was said, scrolled on the mouth once the reply is over: "short" (24 characters or fewer:
            # the time, a number, "done"), "all", or "off" (a reply is heard, not read).
            "replies": Field("str", "short", choices=("off", "short", "all")),
            "max_chars": Field("int", 100, lo=8, hi=400),
            "repeat": Field("int", 1, lo=1, hi=5),
        },
        "volume": {
            "step": Field("int", 10, lo=1, hi=50),
            "show_seconds": Field("float", 1.8, lo=0.5, hi=10.0),
        },
        "buttons": {
            "enabled": Field("bool", True),
        },
        "menu": {
            # What the faceplate's own menu (hold the knob) may do to this computer.
            "reboot": Field("bool", True),
            "shutdown": Field("bool", True),
            "ssh": Field("bool", True),
            "wifi_command": Field("path", None, nullable=True),
            "factory_reset_command": Field("path", None, nullable=True),
        },
    },
    "aiy": {
        "enabled": Field("str", "auto", choices=("auto", "true", "false")),
        "color": Field("colour", (0, 255, 0)),                       # while it hears you
        "thinking_color": Field("colour", (0, 70, 255)),
        "speaking_color": Field("colour", (0, 210, 190)),
        # While it speaks the lamp moves with the sound (needs the satellite's speech timeline).
        "follow_audio": Field("bool", True),
        "pulse": Field("bool", True),
        "wakeword_only": Field("bool", False),
        # What a press asks of the satellite: "action" (the big button: stops a ring, else listens),
        # "listen" or "stop". The OVOS plugin's `button_event` names are accepted for these.
        "button": Field("str", "action", choices=("action", "listen", "stop", "none")),
        "button_gpio": Field("int", 23, lo=0, hi=57),
        # Hold the button this long to mute the microphone, and again to unmute it; 0: no such thing.
        "mute_hold_seconds": Field("float", 3.0, lo=0.0, hi=10.0),
        "led_gpio": Field("int", 25, lo=0, hi=57),
        "brightness": Field("float", 1.0, lo=0.0, hi=1.0),
        # Alarm and offline signals on top of the listening light.
        "extras": Field("bool", True),
        # At night the quiet signals (starting, offline, a notification, a timer) are this much as bright (1: as by day).
        "night_start": Field("clock", "22:00"),
        "night_end": Field("clock", "06:00"),
        "night_brightness": Field("float", 0.35, lo=0.0, hi=1.0),
        # The old AIY kernel driver's register file (Google's image) ...
        "sysfs": Field("path", "/sys/class/leds/ktd202x:led1/device"),
        # ... or the Linux multicolor LED the mainline KTD2026 driver makes (Raspberry Pi OS with drivers/aiy-voicebonnet).
        "multicolor": Field("path", "/sys/class/leds/rgb:status"),
    },
    "led": {
        "enabled": Field("str", "auto", choices=("auto", "true", "false")),
        "gpio": Field("int", None, lo=0, hi=57, nullable=True),
        "pulse": Field("bool", True),
        "wakeword_only": Field("bool", False),
        "brightness": Field("float", 1.0, lo=0.0, hi=1.0),
        "active_high": Field("bool", True),
        "follow_audio": Field("bool", True),
        "extras": Field("bool", True),
        # At night the quiet signals (starting, offline, a notification, a timer) are this much as bright (1: as by day).
        "night_start": Field("clock", "22:00"),
        "night_end": Field("clock", "06:00"),
        "night_brightness": Field("float", 0.35, lo=0.0, hi=1.0),
    },
}

#: The OVOS plugins' `button_event` values, as a satellite action.
LEGACY_BUTTON_EVENTS = {"mycroft.mic.listen": "listen", "mycroft.stop": "stop", "mycroft.mic.mute.toggle": "none"}


def _defaults(schema: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = Section()
    for key, spec in schema.items():
        out[key] = _defaults(spec) if isinstance(spec, dict) else spec.default
    return out


def _merge(schema: Dict[str, Any], raw: Any, where: str, problems: List[str], base: Dict[str, Any]) -> Dict[str, Any]:
    if raw is None:
        return base
    if not isinstance(raw, dict):
        problems.append("%s: must be a mapping" % (where or "the file"))
        return base
    for key in raw:
        if key not in schema:
            problems.append("%s%s: unknown setting (ignored)" % (where + "." if where else "", key))
    for key, spec in schema.items():
        if key not in raw:
            continue
        path = "%s.%s" % (where, key) if where else key
        if isinstance(spec, dict):
            base[key] = _merge(spec, raw[key], path, problems, base[key])
        else:
            try:
                base[key] = spec.check(raw[key])
            except (ValueError, OverflowError) as error:         # OverflowError: a number too large to be a float
                problems.append("%s: %s (using %r)" % (path, error, base[key]))
    return base


#: The most of one of the old software's files that is read.
LEGACY_MAX_BYTES = 256 * 1024


def _read_json(path: Path) -> Dict[str, Any]:
    """One of the old software's JSON files, or nothing. Most are the satellite account's own and this runs as root:
    only a regular file of a sensible size is read, and nothing in it may stop a daemon."""
    try:
        data = json.loads(read_regular(path, LEGACY_MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError, MemoryError):
        return {}
    return data if isinstance(data, dict) else {}


def legacy_ovos(home: Path) -> Dict[str, Any]:
    """The two plugins' own JSON settings, translated into this file's shape. These files are the account's own, so they
    choose how a lamp behaves and never which pin this program (root) drives."""
    out: Dict[str, Any] = {}
    root = Path(home) / ".config" / "OpenVoiceOS"
    aiy = _read_json(root / "ovos-phal-plugin-aiy-v2.json")
    if aiy:
        section: Dict[str, Any] = {}
        for key in ("color", "pulse", "wakeword_only"):
            if key in aiy:
                section[key] = aiy[key]
        event = aiy.get("button_event")
        if isinstance(event, str) and event in LEGACY_BUTTON_EVENTS:
            section["button"] = LEGACY_BUTTON_EVENTS[event]
        out["aiy"] = section
    path = root / "ovos-phal-plugin-ww-led.json"
    led = _read_json(path)
    if led:
        if "gpio_pin" in led:
            log.warning("%s: gpio_pin is not used from this file: set led.gpio in devices.yaml", path)
        section = {}
        for key in ("pulse", "wakeword_only"):
            if key in led:
                section[key] = led[key]
        out["led"] = section
    return out


#: A serial port of this computer. Only root can make something in /dev answer to one of these names.
_LOCAL_SERIAL = re.compile(r"/dev/(?:serial[01]|tty(?:AMA|S|USB|ACM)[0-9]+"
                           r"|serial/by-(?:id|path)/(?!\.\.?\Z)[A-Za-z0-9_.:+@=,#\\-]+)")
#: The one old file that may name another port, and only while nobody but root can have written it.
SYSTEM_MYCROFT_CONF = Path("/etc/mycroft/mycroft.conf")
_ROOT_UID = 0


def is_local_serial(port: Any) -> bool:
    """Whether `port` is, by its name, a serial port of this computer (not a link to follow, not a URL)."""
    return isinstance(port, str) and _LOCAL_SERIAL.fullmatch(port) is not None


def _only_roots(path: Path) -> bool:
    """A regular file in a folder, neither of them a link, both root's and writable by nobody else."""
    try:
        file, folder = os.lstat(path), os.lstat(path.parent)
    except OSError:
        return False
    return (stat.S_ISREG(file.st_mode) and stat.S_ISDIR(folder.st_mode)
            and all(info.st_uid == _ROOT_UID and not info.st_mode & 0o022 for info in (file, folder)))


def legacy_mark1(home: Path) -> Dict[str, Any]:
    """The serial port the OVOS plugin or classic Mycroft was set to, when somebody changed it.

    Whoever chooses the port chooses what this daemon (root) takes for the faceplate, whose menu reboots the computer
    and opens ssh. So a file the satellite account can write may name a serial port of this computer and nothing
    else; a network address, a pseudo-terminal or any other path comes from devices.yaml or from a system file that
    only root can write."""
    own = (Path(home) / ".config" / "mycroft" / "mycroft.conf", Path(home) / ".config" / "OpenVoiceOS" / "ovos.conf")
    for path in (SYSTEM_MYCROFT_CONF,) + own:
        trusted = path == SYSTEM_MYCROFT_CONF and _only_roots(path)
        data = _read_json(path)
        found: Dict[str, Any] = {}
        phal = data.get("PHAL")
        phal = phal if isinstance(phal, dict) else {}
        for source in (phal.get("ovos-phal-mk1"), phal.get("ovos-PHAL-plugin-mk1"), data.get("enclosure")):
            if isinstance(source, dict):
                for key in ("port", "rate"):
                    if key not in source or key in found:
                        continue
                    if key == "port" and not (trusted or is_local_serial(source[key])):
                        log.warning("%s: port %s is not a serial port of this computer: not used (set mark1.port in "
                                    "devices.yaml)", path, reprlib.repr(source[key]))
                        continue
                    found[key] = source[key]
        if found:
            return {"mark1": found}
    return {}


def _home_of(user: str) -> Optional[Path]:
    try:
        return Path(pwd.getpwnam(user).pw_dir)
    except (KeyError, ValueError):       # no such account, or a name with a NUL in it
        log.warning("user %r is not an account on this machine: looking for the satellite instead", user)
        return None


def _deep_update(base: Dict[str, Any], extra: Dict[str, Any]) -> None:
    for key, value in extra.items():
        if value is None:
            continue                  # a section with every line commented out is null: it says nothing
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = value


def validate(raw: Any) -> Tuple[Section, List[str]]:
    """A Section from a parsed YAML document, and what was wrong with it."""
    problems: List[str] = []
    config = _merge(SCHEMA, raw, "", problems, _defaults(SCHEMA))
    return _sectionize(config), problems


def _sectionize(value: Any) -> Any:
    if isinstance(value, dict):
        return Section({k: _sectionize(v) for k, v in value.items()})
    return value


def load(path: Optional[Path] = None, *, home_lookup: Callable[[str], Optional[Path]] = _home_of) -> Tuple[Section, List[str]]:
    """The configuration, and the problems found. Never raises."""
    target = Path(path) if path else Path(os.environ.get(ENV_PATH) or DEFAULT_PATH)
    problems: List[str] = []
    raw: Any = None
    try:
        import yaml

        raw = yaml.safe_load(target.read_text(encoding="utf-8")) if target.exists() else None
    except Exception as error:  # noqa: BLE001 - yaml.YAMLError, OSError, UnicodeError, a missing yaml module
        problems.append("%s could not be read (%s): using the defaults" % (target, error))
        raw = None
    if raw is not None and not isinstance(raw, dict):
        problems.append("%s: the top level must be a mapping: using the defaults" % target)
        raw = None
    user = raw.get("user") if isinstance(raw, dict) else None
    home = home_lookup(user) if isinstance(user, str) and user else None
    # What the OVOS plugins held is the base; the YAML overrides it.
    seeded: Dict[str, Any] = {}
    if home is not None:
        try:
            _deep_update(seeded, legacy_ovos(home))
            _deep_update(seeded, legacy_mark1(home))
        except Exception as error:  # noqa: BLE001 - files the account writes: nothing in them may stop a daemon
            problems.append("the old software's settings could not be read (%s): not used" % type(error).__name__)
            seeded = {}
    if seeded and isinstance(raw, dict):
        _deep_update(seeded, raw)
        raw = seeded
    elif seeded:
        raw = seeded
    config, found = validate(raw)
    return config, problems + found


class Locator:
    """Where the satellite's files are *now*. Asked every time, so a satellite installed or moved after
    this daemon started is found: while the state file is missing, the directory is looked for again
    (at most every ten seconds)."""

    RETRY_SECONDS = 10.0

    def __init__(self, config: Section, *, monotonic: Callable[[], float] = None,
                 home_lookup: Callable[[str], Optional[Path]] = _home_of,
                 discover: Optional[Callable[[], Optional[Path]]] = None) -> None:
        import time

        self.config = config
        self._mono = monotonic or time.monotonic
        self._home_lookup = home_lookup
        self._discover = discover
        self._directory: Optional[Path] = None
        self._looked_at = -1e9

    def directory(self) -> Path:
        from .state import FILE_NAME

        now = self._mono()
        missing = self._directory is None or not (self._directory / FILE_NAME).exists()
        if self._directory is None or (missing and now - self._looked_at >= self.RETRY_SECONDS):
            self._looked_at = now
            state_file, _ = state_paths(self.config, home_lookup=self._home_lookup, discover=self._discover)
            self._directory = state_file.parent
        return self._directory

    def state_path(self) -> Path:
        from .state import FILE_NAME

        return self.directory() / FILE_NAME

    def control_path(self) -> Path:
        from .state import CONTROL_NAME

        return self.directory() / CONTROL_NAME


def state_paths(config: Section, *, home_lookup: Callable[[str], Optional[Path]] = _home_of,
                discover: Optional[Callable[[], Optional[Path]]] = None) -> Tuple[Path, Path]:
    """(the state file, the control endpoint file) of the satellite this machine runs.

    In order: `state_dir`; the home of `user`; the packaged service's directory or the account whose
    state file changed last (`state.discover`); and, if there is no satellite yet, the first guess.
    """
    from .state import CONTROL_NAME, FILE_NAME, SYSTEM_STATE_DIR, discover as find, state_dir_for

    directory: Optional[Path] = Path(config.state_dir) if config.state_dir else None
    if directory is None and config.user:
        home = home_lookup(config.user)
        if home is not None:
            directory = state_dir_for(home)
    if directory is None:
        directory = (discover or find)() or SYSTEM_STATE_DIR
    return directory / FILE_NAME, directory / CONTROL_NAME
