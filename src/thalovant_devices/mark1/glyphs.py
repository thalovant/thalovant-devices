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


def countdown_face(minutes: int, seconds: int) -> Bitmap:
    """The time left of a timer, centred: `4:32`, `0:07`."""
    if not (0 <= minutes <= 99 and 0 <= seconds <= 59):
        raise ValueError("not a time left")
    parts = [DIGITS[c] for c in str(minutes)] + [COLON] + [DIGITS[c] for c in "%02d" % seconds]
    width = sum(p.width for p in parts) + GAP * (len(parts) - 1)
    face = Bitmap(WIDTH, HEIGHT)
    x = max(0, (WIDTH - width) // 2)
    for part in parts:
        face.blit(part, x, 1 if part.height == 7 else 0)
        x += part.width + GAP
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
