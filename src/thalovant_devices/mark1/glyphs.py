# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The pictures Thalovant draws on the Mark 1's mouth, drawn here as text.

Every picture is a few lines of `#` and `.`, so a change shows in a diff and the tests can
print it. They are Thalovant's own, not Mycroft's.
"""

from __future__ import annotations

from typing import Dict, Optional

from .bitmap import HEIGHT, WIDTH, Bitmap

# Digits: 5 wide and 7 high, the classic dot-matrix shapes.
_DIGITS = {
    "0": [".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."],
    "1": ["..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."],
    "2": [".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"],
    "3": [".###.", "#...#", "....#", "..##.", "....#", "#...#", ".###."],
    "4": ["...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."],
    "5": ["#####", "#....", "####.", "....#", "....#", "#...#", ".###."],
    "6": ["..##.", ".#...", "#....", "####.", "#...#", "#...#", ".###."],
    "7": ["#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."],
    "8": [".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."],
    "9": [".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."],
}
DIGITS: Dict[str, Bitmap] = {key: Bitmap.from_rows(rows) for key, rows in _DIGITS.items()}
COLON = Bitmap.from_rows([".", ".", "#", ".", "#", ".", "."])
# The little A and P that say which half of a twelve-hour day it is: 3 wide, 5 high.
MERIDIEM = {
    "A": Bitmap.from_rows([".#.", "#.#", "###", "#.#", "#.#"]),
    "P": Bitmap.from_rows(["##.", "#.#", "##.", "#..", "#.."]),
}

DIGIT_WIDTH = 5
GAP = 1


def time_face(hour: int, minute: int, *, twelve: bool = False) -> Bitmap:
    """The whole mouth showing a time, centred.

    Twelve-hour times have no leading zero and carry a small A or P on the right; twenty-four-hour
    times always have two digits (`07:05`, `00:05`).
    """
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("not a time of day")
    hours = str(hour % 12 or 12) if twelve else "%02d" % hour
    parts = [DIGITS[c] for c in hours] + [COLON] + [DIGITS[c] for c in "%02d" % minute]
    marker: Optional[Bitmap] = MERIDIEM["P" if hour >= 12 else "A"] if twelve else None
    width = sum(p.width for p in parts) + GAP * (len(parts) - 1)
    if marker is not None:
        width += GAP + 1 + marker.width            # a wider gap before the A or P
    left = max(0, (WIDTH - width) // 2)
    face = Bitmap(WIDTH, HEIGHT)
    x = left
    for part in parts:
        face.blit(part, x, 1 if part.height == 7 else 0)
        x += part.width + GAP
    if marker is not None:
        face.blit(marker, x + 1, 3)
    return face


def countdown_face(left: int, *, bar: Optional[int] = None, more: int = 0) -> Bitmap:
    """The time left of a timer, centred: `4:32`, `0:07`, and from a hundred minutes on `1h45`.

    `bar` lights that many LEDs of the bottom row (the share of the timer still to run); `more` is how many other
    timers run, one dot each down the right edge (three at most).
    """
    if not 0 <= left < 100 * 3600:
        raise ValueError("not a time left")
    if left < 100 * 60:
        parts = [DIGITS[c] for c in str(left // 60)] + [COLON] + [DIGITS[c] for c in "%02d" % (left % 60)]
    else:
        minutes = (left + 59) // 60
        parts = [DIGITS[c] for c in str(minutes // 60)] + [HOUR_MARK] + [DIGITS[c] for c in "%02d" % (minutes % 60)]
    width = sum(p.width for p in parts) + GAP * (len(parts) - 1)
    face = Bitmap(WIDTH, HEIGHT)
    x = max(0, (WIDTH - width) // 2)
    for part in parts:
        face.blit(part, x, 0 if part.height == 7 else 1)
        x += part.width + GAP
    for column in range(max(0, min(WIDTH, bar or 0))):
        face.set(column, HEIGHT - 1, 1)
    for index in range(max(0, min(3, more))):
        face.set(WIDTH - 1, index * 2, 1)
    return face


# Narrow digits, 4 wide and 7 high, for a time that has to share the mouth with a picture.
_NARROW = {
    "0": [".##.", "#..#", "#..#", "#..#", "#..#", "#..#", ".##."],
    "1": ["..#.", ".##.", "..#.", "..#.", "..#.", "..#.", ".###"],
    "2": [".##.", "#..#", "...#", "..#.", ".#..", "#...", "####"],
    "3": ["###.", "...#", "...#", ".##.", "...#", "...#", "###."],
    "4": ["...#", "..##", ".#.#", "#..#", "####", "...#", "...#"],
    "5": ["####", "#...", "###.", "...#", "...#", "#..#", ".##."],
    "6": [".##.", "#...", "#...", "###.", "#..#", "#..#", ".##."],
    "7": ["####", "...#", "..#.", "..#.", ".#..", ".#..", ".#.."],
    "8": [".##.", "#..#", "#..#", ".##.", "#..#", "#..#", ".##."],
    "9": [".##.", "#..#", "#..#", ".###", "...#", "...#", ".##."],
}
NARROW: Dict[str, Bitmap] = {key: Bitmap.from_rows(rows) for key, rows in _NARROW.items()}
HOUR_MARK = Bitmap.from_rows(["#...", "#...", "#...", "###.", "#..#", "#..#", "#..#"])
#: Beside an alarm's time: a bell, or two little z's while it is snoozed.
SMALL_BELL = Bitmap.from_rows(["..#..", ".###.", ".###.", ".###.", "#####", ".....", "..#.."])
SNOOZE = Bitmap.from_rows(["###..", ".#...", "###..", ".....", "..###", "...#.", "..###"])
CROSS = Bitmap.from_rows(["#...#", ".#.#.", "..#..", ".#.#.", "#...#"])


def alarm_face(hour: int, minute: int, *, twelve: bool = False, snoozed: bool = False) -> Bitmap:
    """When an alarm will ring: a bell (z's when snoozed), the time, and A or P in a twelve-hour day."""
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("not a time of day")
    hours = str(hour % 12 or 12) if twelve else "%02d" % hour
    mark = SNOOZE if snoozed else SMALL_BELL
    marker: Optional[Bitmap] = MERIDIEM["P" if hour >= 12 else "A"] if twelve else None

    def build(digits: Dict[str, Bitmap]) -> list:
        return [mark] + [digits[c] for c in hours] + [COLON] + [digits[c] for c in "%02d" % minute] + (
            [marker] if marker is not None else [])

    def wide(parts: list) -> int:
        return sum(p.width for p in parts) + GAP * (len(parts) - 1)

    parts = build(DIGITS)
    if wide(parts) > WIDTH:
        parts = build(NARROW)
    face = Bitmap(WIDTH, HEIGHT)
    x = max(0, (WIDTH - wide(parts)) // 2)
    for part in parts:
        face.blit(part, x, 3 if part is marker else (1 if part.height == 7 else 0))
        x += part.width + GAP
    return face


def _bell_row(lean: int) -> Bitmap:
    """Three bells across the mouth, swung to one side."""
    face = Bitmap(WIDTH, HEIGHT)
    bell = ICONS["bell"]
    for index, x in enumerate((2, 12, 22)):
        side = lean if index % 2 == 0 else -lean
        face.blit(bell.strip(0, 8) if side == 0 else _leaning(bell, side), x, 0)
    return face


def _leaning(bell: Bitmap, side: int) -> Bitmap:
    """The bell mid-swing: its top stays, its mouth and clapper go to `side` (-1 left, 1 right)."""
    out = Bitmap(bell.width + 2, bell.height)
    for y in range(bell.height):
        shift = 1 + (side if y >= 4 else 0)
        for x in range(bell.width):
            if bell.get(x, y):
                out.set(x + shift, y, 1)
    return out


def ringing_face(frame: int) -> Bitmap:
    """One of the two frames of bells ringing."""
    return _bell_row(1 if frame % 2 else -1)


def cancelled_face(kind: str) -> Bitmap:
    """An alarm or a timer that was just cancelled: its picture, and a cross."""
    face = Bitmap(WIDTH, HEIGHT)
    face.blit(ICONS["timer" if kind == "timer" else "bell"], 8, 0)
    face.blit(CROSS, 19, 1)
    return face


# Icons: 8 by 8 unless said otherwise. `weather.display` draws one of these beside the temperature.
_ICONS = {
    "music": ["........", "...####.", "...#..#.", "...#..#.", "...#.##.", ".###.##.", "####....", ".##....."],
    "bell": ["...##...", "..####..", ".######.", ".######.", ".######.", "########", "........", "...##..."],
    "mail": ["........", "########", "##....##", "#.#..#.#", "#..##..#", "#......#", "########", "........"],
    "warning": ["...##...", "...##...", "..#..#..", "..#..#..", ".#.##.#.", ".#.##.#.", "#......#", "########"],
    "offline": ["#......#", ".#....#.", "..#..#..", "...##...", "...##...", "..#..#..", ".#....#.", "#......#"],
    "alarm": ["##....##", ".#.##.#.", "#..##..#", "#..###.#", "#......#", "#......#", ".#....#.", "..####.."],
    "timer": ["..####..", "...##...", "..#..#..", ".#.##.#.", ".#.##.#.", "..####..", "...##...", "..####.."],
    "sun": ["#..#..#.", ".#....#.", "...##...", "#.####.#", "#.####.#", "...##...", ".#....#.", "#..#..#."],
    "moon": ["..###...", ".##.....", "##......", "##......", "##......", "##......", ".##...#.", "..#####."],
    "cloud": ["........", "...##...", ".######.", "########", "########", "########", ".######.", "........"],
    "partly": ["#.#.....", ".#..##..", "#.#####.", ".#######", "..######", "..######", "...####.", "........"],
    "fog": ["........", ".######.", "........", "########", "........", ".######.", "........", "########"],
    "drizzle": [".######.", "########", "########", ".######.", "........", ".#..#...", "..#..#..", "........"],
    "rain": [".######.", "########", "########", ".######.", "........", "#.#.#.#.", ".#.#.#.#", "#.#.#.#."],
    "snow": [".######.", "########", "########", ".######.", "........", "#..#..#.", ".#..#..#", "#..#..#."],
    "storm": [".######.", "########", "########", ".######.", "...##...", "..##....", "...##...", "..#....."],
    "wind": ["........", ".#####..", "......#.", "..####..", "........", "#####...", ".....#..", "...###.."],
}
#: Zipped lips: the microphone is muted.
_ICONS["muted"] = ["........................", "........................", "..#...#...#...#...#...#.", "########################",
                   "########################", "..#...#...#...#...#...#.", "........................", "........................"]
#: A speaker, crossed out: the sound is off.
_ICONS["soundoff"] = [".....#.......", "....##.......", "######..#...#", "######...#.#.", "######....#..",
                      "######...#.#.", "....##..#...#", ".....#......."]
#: "MIC ON?": the microphone was to be muted and may be open.
_ICONS["micopen"] = [m + "." + i + "." + c + "..." + o + "." + n + "." + ask for m, i, c, o, n, ask in zip(
    ["#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#", "....."],
    ["###", ".#.", ".#.", ".#.", ".#.", ".#.", "###", "..."],
    [".##.", "#..#", "#...", "#...", "#...", "#..#", ".##.", "...."],
    [".##.", "#..#", "#..#", "#..#", "#..#", "#..#", ".##.", "...."],
    ["#..#", "##.#", "##.#", "#.##", "#.##", "#..#", "#..#", "...."],
    [".##.", "#..#", "...#", "..#.", ".#..", "....", ".#..", "...."])]
#: Both at once, over the whole width: the lips zipped (drawn shorter) and the speaker crossed out.
_ICONS["muted_soundoff"] = [row + "..%s" % speaker for row, speaker in zip(
    ["..................", "..................", ".#...#...#...#...#", "##################",
     "##################", ".#...#...#...#...#", "..................", ".................."],
    [".....#......", "....##......", "######.#...#", "######..#.#.", "######...#..",
     "######..#.#.", "....##.#...#", ".....#......"])]
#: Out of reach and off: the offline mark, then the crossed-out speaker.
_ICONS["offline_soundoff"] = [mark + "...." + speaker for mark, speaker in zip(_ICONS["offline"], _ICONS["soundoff"])]
_ICONS["smile"] = ["..............", "..............", ".#..........#.", ".#..........#.", "..#........#..", "...##....##...", ".....####.....", ".............."]
_ICONS["frown"] = ["..............", "..............", "..............", ".....####.....", "...##....##...", "..#........#..", ".#..........#.", ".#..........#."]
ICONS: Dict[str, Bitmap] = {name: Bitmap.from_rows(rows) for name, rows in _ICONS.items()}

#: The satellite's weather icons (display.WEATHER_ICONS) as the picture drawn for each.
WEATHER_ICON_FOR = {
    "clear": "sun", "clear-night": "moon", "partly": "partly", "cloudy": "cloud", "fog": "fog",
    "drizzle": "drizzle", "rain": "rain", "showers": "rain", "snow": "snow", "sleet": "snow",
    "storm": "storm", "wind": "wind",
}


def weather_icon(name: str) -> Bitmap:
    """The picture for a satellite weather icon; an unknown one is a cloud, as on the satellite's own screen."""
    return ICONS[WEATHER_ICON_FOR.get(name, "cloud")]


def centered(icon: Bitmap) -> Bitmap:
    """An icon alone in the middle of the mouth."""
    face = Bitmap(WIDTH, HEIGHT)
    face.blit(icon, (WIDTH - icon.width) // 2, (HEIGHT - icon.height) // 2)
    return face
