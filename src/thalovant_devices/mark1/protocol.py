# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The Mark 1's serial protocol: what to say to the faceplate, and what it says back.

The faceplate is an Arduino on /dev/ttyAMA0 at 9600 baud. It speaks lines. The Pi sends
`namespace.command=argument`; the Arduino sends back what the person did (pressed the knob,
turned it, chose something in its menu) and an echo of every line it received.

Three properties of that conversation are easy to get wrong and are the reason this module
exists instead of strings scattered through a daemon:

* **A line is a command, so text must never carry a newline.** A skill's text becomes
  `mouth.text=...`; if it held `\\nsystem.reset` the faceplate would obey. Everything that
  reaches a line goes through `sanitize_text`, which keeps only what the mouth's font can draw.
* **The Arduino hears 64 bytes at a time.** A line over 60 characters is cut or lost, and a
  command sent while the Arduino is still printing the echo of the last one can overflow its
  buffer. Lines here stay under `MAX_LINE`, and `settle_seconds` says how long the Arduino
  needs before it can hear the next.
* **Echoes are not events.** The faceplate prints `Command: <what it was sent>`. A reader that
  looks for `mycroft.stop` *inside* a line sees a button press whenever a skill's text says
  "mycroft.stop". Lines are matched whole.
"""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from .bitmap import Bitmap

#: The longest line (without its newline) the faceplate is trusted to hear whole.
MAX_LINE = 60
#: "mouth.text=" is 11 characters, so this much text fits on a line with room to spare.
TEXT_CHUNK = 46
#: The firmware's own version, the one thalovant-devices was written against.
FIRMWARE_VERSION = "1.4.2"

BAUD = 9600
#: Our firmware's faster line, and the first version that has it (with `eyes.flash`, `eyes.pulse` and
#: `mouth.level`). Not higher: drawing the eyes stops the Arduino's interrupts for about 0.72 ms, and a character
#: is lost when a fourth begins before it has read the first of three: after about 1.05 ms at 19200, but already
#: after 0.53 ms at 38400. See firmware/mark1.
FAST_BAUD = 19200
FAST_FIRMWARE = (1, 5, 0)
#: The first of our firmwares that draws lips of any size, fades colours, scrolls at a chosen speed and can fall
#: asleep when nobody speaks to it.
EXPRESSIVE_FIRMWARE = (1, 6, 0)
#: Time on the wire for one byte at 9600 baud (start bit, eight data bits, stop bit).
BYTE_SECONDS = 10.0 / BAUD

# -- text ---------------------------------------------------------------------------------------

#: The 64 glyphs of the mouth's font, from ASCII 32 (space) to 95 (underscore); lowercase is drawn as
#: capitals. Widths in LEDs, in that order (taken from the firmware's font table: the HT1632 library's,
#: Copyright (c) 2011 Gaurav Manek, MIT licence).
FONT_WIDTHS = (
    1, 1, 3, 5, 4, 5, 4, 1, 2, 2, 3, 5, 2, 3, 1, 4, 3, 3, 4, 3, 4, 3, 4, 4, 4, 4, 1, 2, 2, 3, 2, 4,
    5, 4, 3, 4, 3, 3, 3, 4, 4, 3, 3, 4, 3, 5, 5, 4, 3, 5, 3, 4, 3, 4, 5, 5, 3, 3, 4, 2, 4, 2, 3, 3,
)
#: One dark column between letters.
FONT_GUTTER = 1
#: The faceplate moves the text one LED every 150 ms.
SCROLL_STEP_SECONDS = 0.150
SCREEN_WIDTH = 32

_REPLACEMENTS = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "“": '"', "”": '"',
    "„": '"', "–": "-", "—": "-", "−": "-", "…": "...", "°": "'",
    "«": '"', "»": '"', "•": "*", "×": "x", "÷": "/", " ": " ",
    "€": "E", "£": "L", "¥": "Y", "ß": "ss", "æ": "ae", "Æ": "AE",
    "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
    "đ": "d", "Đ": "D", "þ": "th", "Þ": "TH",
}
_FONT = re.compile(r"[ -_]")


def _draws(char: str) -> bool:
    return bool(_FONT.fullmatch(char))


def sanitize_text(text: object) -> str:
    """What the mouth can draw of `text`: capitals, digits and punctuation, one space between words.

    Accents are folded (é becomes E), typographic punctuation becomes its plain form, anything
    else (emoji, CJK, control characters including newlines) is dropped.
    """
    if not isinstance(text, str):
        return ""
    out: List[str] = []
    for char in text:
        if char in _REPLACEMENTS:
            out.append(_REPLACEMENTS[char])
        elif ord(char) < 128:
            out.append(char)
        else:
            folded = unicodedata.normalize("NFKD", char)
            out.append("".join(c for c in folded if ord(c) < 128 and not unicodedata.combining(c)))
    # Control characters (and DEL) become spaces so words stay apart; a line break is a command boundary.
    # (Joined first: a character that folds to nothing is an empty string, not a character.)
    cooked = "".join(" " if (ord(c) < 32 or ord(c) == 127) else c for c in "".join(out)).upper()
    cooked = "".join(c for c in cooked if _draws(c))
    return " ".join(cooked.split())


def text_width(text: str) -> int:
    """How many LEDs wide `text` is when drawn (as the firmware measures it)."""
    total = 0
    for char in text:
        index = ord(char.upper()) - 32
        if 0 <= index < len(FONT_WIDTHS):
            total += FONT_WIDTHS[index] + FONT_GUTTER
    return max(0, total - FONT_GUTTER)


def scroll_seconds(text: str, step: float = SCROLL_STEP_SECONDS) -> float:
    """How long the faceplate takes to scroll `text` across once, from the right edge to gone.

    Text that fits in 32 LEDs does not scroll: it is centred and stays. The figure for that is the
    time somebody needs to read it.
    """
    width = text_width(text)
    if width <= SCREEN_WIDTH:
        return 2.5 + 0.12 * len(text)
    return (width + SCREEN_WIDTH) * step


def chunk_text(text: str, limit: int = TEXT_CHUNK) -> List[str]:
    """Split sanitised text into pieces that each fit a line, at spaces where possible."""
    words = text.split()
    chunks: List[str] = []
    current = ""
    for word in words:
        while len(word) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(word[:limit])
            word = word[limit:]
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= limit:
            current += " " + word
        else:
            chunks.append(current)
            current = word
    if current:
        chunks.append(current)
    return chunks


def shorten(text: str, max_chars: int) -> str:
    """`text` cut at a word boundary to at most `max_chars`, with three dots when something was cut."""
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return text
    cut = text[: max(1, max_chars - 3)]
    if " " in cut and not text[len(cut)].isspace():
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "..."


# -- commands -----------------------------------------------------------------------------------


def pack_colour(red: int, green: int, blue: int) -> int:
    """The number `eyes.color=` takes: 0x00RRGGBB as a decimal."""
    return (_byte(red) << 16) | (_byte(green) << 8) | _byte(blue)


def _byte(value: int) -> int:
    return max(0, min(255, int(value)))


def eyes_color(rgb: Tuple[int, int, int]) -> str:
    return "eyes.color=%d" % pack_colour(*rgb)


def eyes_level(level: int) -> str:
    """Brightness. The firmware's own range is 1 to 30; anything else is clamped, because
    `eyes.level=0` is not the same as off."""
    return "eyes.level=%d" % max(1, min(30, int(level)))


def has_fast_link(version: Optional[str]) -> bool:
    """Is this a firmware with the faster line and the effects (`1.5.0` or later)?"""
    try:
        return tuple(int(part) for part in str(version).split(".")) >= FAST_FIRMWARE
    except ValueError:
        return False


def has_expressions(version: Optional[str]) -> bool:
    """Is this a firmware with drawn lips, colour fades, a scroll speed and sleep (`1.6.0` or later)?"""
    try:
        return tuple(int(part) for part in str(version).split(".")) >= EXPRESSIVE_FIRMWARE
    except ValueError:
        return False


def eyes_fade(milliseconds: int) -> str:
    """How long a change of colour takes from now on (firmware 1.6; 0: at once)."""
    return "eyes.fade=%d" % max(0, min(2000, int(milliseconds)))


def mouth_lips(width: int, height: int) -> str:
    """Lips `width` LEDs wide (2 to 32) and `height` rows open (0 to 6), drawn by the faceplate (firmware 1.6)."""
    return "mouth.lips=%d,%d" % (max(2, min(32, int(width))), max(0, min(6, int(height))))


def mouth_speed(milliseconds: int) -> str:
    """How long a scrolling text takes to move one LED (firmware 1.6; 150 at start)."""
    return "mouth.speed=%d" % max(40, min(400, int(milliseconds)))


def system_watch(seconds: int) -> str:
    """Fall asleep after this long without a command; 0: never (firmware 1.6)."""
    return "system.watch=%d" % max(0, min(3600, int(seconds)))


def eyes_flash(rgb: Tuple[int, int, int], milliseconds: int) -> str:
    """The colour and dark, `milliseconds` each, run by the faceplate (firmware 1.5)."""
    return "eyes.flash=%d,%d" % (pack_colour(*rgb), max(100, min(10000, int(milliseconds))))


def eyes_pulse(rgb: Tuple[int, int, int], milliseconds: int) -> str:
    """The colour fading down and up again every `milliseconds`, run by the faceplate (firmware 1.5)."""
    return "eyes.pulse=%d,%d" % (pack_colour(*rgb), max(100, min(10000, int(milliseconds))))


def mouth_level(level: int) -> str:
    """The mouth's brightness, 1 to 16 (firmware 1.5; it starts at 16)."""
    return "mouth.level=%d" % max(1, min(16, int(level)))


def eyes_volume(level: int) -> str:
    """The volume on the eyes: 0 to 11, which is how far "it goes to 11" goes."""
    return "eyes.volume=%d" % max(0, min(11, int(level)))


def eyes_fill(amount: int) -> str:
    return "eyes.fill=%d" % max(0, min(23, int(amount)))


def eyes_spin(milliseconds: Optional[int] = None) -> str:
    """Spin until `eyes.reset`, or for this many milliseconds.

    The protocol notes say `eyes.spin=0` spins for ever. The firmware says otherwise: `spin=N` is a
    *timed* spin that ends after N milliseconds and leaves the eyes dark, so `spin=0` is a flicker
    and a black ring. Spinning for ever is `eyes.spin` with no argument.
    """
    if milliseconds is None:
        return "eyes.spin"
    return "eyes.spin=%d" % max(1, int(milliseconds))


def eyes_pixel(index: int, rgb: Tuple[int, int, int]) -> str:
    return "eyes.set=%d,%d" % (max(0, min(23, int(index))), pack_colour(*rgb))


def eyes_anim(name: str, side: str = "b") -> str:
    """blink, narrow, widen, look, unlook; side is l, r or b (and u, d, c for look)."""
    if name not in ("blink", "narrow", "widen", "look", "unlook"):
        raise ValueError("no such eye animation")
    if side not in ("l", "r", "b", "u", "d", "c"):
        raise ValueError("no such side")
    return "eyes.%s=%s" % (name, side)


def viseme(code: int) -> str:
    """A mouth shape: 0 wide open, 1 pursed, 2 open, 3 narrow lips, 4 closed, 5 parted, 6 barely open."""
    return "mouth.viseme=%d" % max(0, min(6, int(code)))


def text_lines(text: str) -> List[str]:
    """`mouth.text=` lines for `text`, one per piece that fits."""
    return ["mouth.text=" + chunk for chunk in chunk_text(sanitize_text(text))]


def icon_lines(bitmap: Bitmap, *, x: int = 0, strip: int = 16) -> List[str]:
    """`mouth.icon=` lines that draw `bitmap` with its left edge at column `x`.

    A picture wider than `strip` is sent as several, side by side. The faceplate overwrites every
    LED a picture covers, so none of them needs to clear anything first (`cP=0`): the mouth never
    flashes blank between two pictures.
    """
    lines: List[str] = []
    for start in range(0, bitmap.width, strip):
        piece = bitmap.strip(start, start + strip)
        line = "mouth.icon=x=%d,cP=0,%s" % (x + start, piece.encode())
        if len(line) > MAX_LINE:
            raise ValueError("a %d-wide strip does not fit a line" % piece.width)
        lines.append(line)
    return lines


def temperature_text(value: object) -> Optional[str]:
    """A temperature as the faceplate wants it: a whole number of up to three characters, or None."""
    try:
        number = int(round(float(str(value).replace(",", ".").strip().rstrip("°CFcf ").strip())))
    except (TypeError, ValueError, OverflowError):
        return None
    text = str(number)
    return text if len(text) <= 3 else None


def weather_line(temperature: str, icon: Bitmap) -> str:
    """`weather.display=`: the temperature on the right, an 8 by 8 picture on the left."""
    if not re.fullmatch(r"-?\d{1,3}", temperature):
        raise ValueError("a temperature is a whole number")
    if icon.width > 8 or icon.height > 8:
        raise ValueError("a weather picture is at most 8 by 8")
    return "weather.display=%s,x=2,%s" % (temperature, icon.encode())


def settle_seconds(line: str) -> float:
    """How long to leave the faceplate alone after `line`, so that its next line is heard whole.

    After a line the Arduino waits for the echo of the previous one to finish leaving it, prints
    `Command: <line>` and does the work. That is about (length + 11) bytes of its own time, on top
    of the time the line took to arrive. Pictures and text cost it more.
    """
    arrive = (len(line) + 1) * BYTE_SECONDS
    digest = (len(line) + 11) * BYTE_SECONDS * 1.2
    extra = 0.040 if line.startswith(("mouth.icon", "mouth.text", "weather.")) else 0.010
    return max(arrive, digest) + extra


# -- what the faceplate says ---------------------------------------------------------------------

# The banner is looked for anywhere in a line: a reset in the middle of an echo leaves `Command: eyes.colMycroft
# Mark 1 v1.4.2 - Connected`, and a start-up can put noise before it. (Our own text is sent in capitals, so
# an echo of it can never contain this lower-case banner.)
_BANNER = re.compile(r"Mycroft (?:Mark 1|Hardware) v(\d+\.\d+\.\d+)\s*-\s*Connected\s*$")
_VERSION = re.compile(r"^Mycroft (?:Mark 1|Hardware) v(\d+\.\d+\.\d+)$")
_NUMBER = re.compile(r"^\d{1,3}$")
_ACK = re.compile(r"^ok (\d{1,3})$")

BUTTON = "button"
VOLUME_UP = "volume_up"
VOLUME_DOWN = "volume_down"
BOOT = "boot"
VERSION = "version"
BRIGHTNESS = "brightness"
MENU = "menu"
#: The knob held three seconds. Stock firmware (1.4.2 and older) sends no such line: a patched one may.
MUTE = "mute"
ECHO = "echo"
#: Our firmware's answer to a command once it has done it, with how many characters it took.
ACK = "ack"
#: Our firmware says it has fallen asleep: nobody had spoken to it for the time asked.
ASLEEP = "asleep"
OTHER = "other"

MENU_LINES = {
    "unit.reboot": "reboot",
    "unit.shutdown": "shutdown",
    "unit.setwifi": "wifi",
    "unit.factory-reset": "factory_reset",
    "unit.enable-ssh": "ssh_on",
    "unit.disable-ssh": "ssh_off",
    "unit.enable-learning": "learning_on",
    "unit.disable-learning": "learning_off",
    "mycroft.mark1.demo": "demo",
}


@dataclass(frozen=True)
class Event:
    kind: str
    value: str = ""
    #: When it was heard (`time.monotonic`): a held knob's report is about what was on the face before that.
    at: float = field(default_factory=time.monotonic, compare=False)


class LineParser:
    """Turns the faceplate's lines into events.

    The firmware reports a brightness change as two lines, `update` and then the number; the
    number alone is not an event, so the parser remembers that `update` came first.
    """

    def __init__(self) -> None:
        self._expect_brightness = False

    def parse(self, raw: str) -> Event:
        line = raw.strip()
        banner = _BANNER.search(line)
        if banner:
            self._expect_brightness = False
            return Event(BOOT, banner.group(1))
        if line.startswith("Command: ") or line == "Command:":
            self._expect_brightness = False
            return Event(ECHO, line[9:])
        if self._expect_brightness:
            self._expect_brightness = False
            if _NUMBER.match(line):
                return Event(BRIGHTNESS, line)
        ack = _ACK.match(line)
        if ack:
            return Event(ACK, ack.group(1))
        if line == "update":
            self._expect_brightness = True
            return Event(OTHER, line)
        if line == "mycroft.stop":
            return Event(BUTTON)
        if line == "mic.mute.toggle":
            return Event(MUTE)
        if line == "face.asleep":
            return Event(ASLEEP)
        if line == "volume.up":
            return Event(VOLUME_UP)
        if line == "volume.down":
            return Event(VOLUME_DOWN)
        if line in MENU_LINES:
            return Event(MENU, MENU_LINES[line])
        version = _VERSION.match(line)
        if version:
            return Event(VERSION, version.group(1))
        return Event(OTHER, line)


def split_lines(buffer: bytes) -> Tuple[List[str], bytes]:
    """Whole lines in `buffer` (decoded leniently) and the unfinished tail."""
    *whole, rest = buffer.split(b"\n")
    return [part.rstrip(b"\r").decode("utf-8", errors="replace") for part in whole], rest
