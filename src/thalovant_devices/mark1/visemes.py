# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""Mouth shapes from what is being said, timed by how it sounds.

A remote synthesiser sends sound and no phoneme times, so loudness alone drove the mouth: mostly one shape, opening
and closing. Here the words give the shapes (lips closed on b, m and p; teeth on f and v; round on o, u and w) and the
sound gives the timing: the mouth moves through the words only while there is voice, closes in the pauses, and finds
its place again at the pause after a comma or a full stop. The shapes are the firmware's seven (`mouth.viseme=0..6`).

This is spelling, not phonetics: an English guess that is right often enough to look like talking. For another
language it still opens, rounds and closes in time with the voice.
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, NamedTuple, Optional, Sequence, Tuple

WIDE, TALL, ROUND, HALF, CLOSED, TEETH, SMALL = 0, 1, 2, 3, 4, 5, 6

#: Spelling units spoken per second of voice, until a finished reply has measured this voice.
DEFAULT_RATE = 13.0
RATE_RANGE = (7.0, 22.0)
#: A silence this long (seconds) is a pause the words can be lined up on again.
PAUSE_SECONDS = 0.16
#: A shape is held at least this long: shorter ones only flicker on the LEDs.
MIN_HOLD_SECONDS = 0.08

_DIGRAPHS: Tuple[Tuple[str, Tuple[Tuple[int, float], ...]], ...] = (
    ("oo", ((ROUND, 1.6),)), ("ou", ((TALL, 1.0), (ROUND, 0.7))), ("ow", ((TALL, 1.0), (ROUND, 0.7))),
    ("oi", ((SMALL, 1.0), (WIDE, 0.6))), ("oy", ((SMALL, 1.0), (WIDE, 0.6))), ("oa", ((SMALL, 1.5),)),
    ("au", ((TALL, 1.5),)), ("aw", ((TALL, 1.5),)),
    ("ee", ((WIDE, 1.5),)), ("ea", ((WIDE, 1.5),)), ("ai", ((WIDE, 1.5),)), ("ay", ((WIDE, 1.5),)),
    ("ei", ((WIDE, 1.5),)), ("ey", ((WIDE, 1.5),)),
    ("th", ((HALF, 1.0),)), ("sh", ((HALF, 1.0),)), ("ch", ((HALF, 1.0),)), ("ng", ((HALF, 0.8),)),
    ("ck", ((HALF, 0.8),)), ("ph", ((TEETH, 1.0),)), ("wh", ((ROUND, 0.9),)), ("qu", ((HALF, 0.5), (ROUND, 0.8))),
    ("gh", ()),
)
_LETTERS = {
    "a": (WIDE, 1.4), "e": (WIDE, 1.2), "i": (WIDE, 1.2), "y": (WIDE, 0.9), "o": (SMALL, 1.4),
    "u": (ROUND, 1.3), "w": (ROUND, 0.9), "r": (ROUND, 0.7), "m": (CLOSED, 1.0), "b": (CLOSED, 0.9),
    "p": (CLOSED, 0.9), "f": (TEETH, 1.0), "v": (TEETH, 1.0), "h": (WIDE, 0.4),
}
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def number_words(value: int) -> str:
    """`value` (0 to 9999) as it is said."""
    if value < 20:
        return _ONES[value]
    if value < 100:
        return _TENS[value // 10] + (" " + _ONES[value % 10] if value % 10 else "")
    if value < 1000:
        return _ONES[value // 100] + " hundred" + (" " + number_words(value % 100) if value % 100 else "")
    high, low = divmod(value, 100)
    return number_words(high) + " " + (number_words(low) if low else "hundred")


def spoken(text: str) -> str:
    """The text roughly as it is said: figures and common signs as words, accents folded, lower case."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"(?<![\w.])-(?=\d)", " minus ", text)
    text = text.replace("%", " percent ").replace("&", " and ").replace("+", " plus ")
    text = re.sub(r"(\d)[.](\d)", r"\1 point \2", text)
    text = re.sub(r"(\d):(\d)", r"\1 \2", text)
    return re.sub(r"\d{1,4}", lambda m: " " + number_words(int(m.group())) + " ", text)


def _word_units(word: str) -> List[Tuple[int, float]]:
    if len(word) > 3 and word.endswith("e") and word[-2] not in "aeiouy":
        word = word[:-1]                                   # a silent last e
    out: List[Tuple[int, float]] = []
    i = 0
    while i < len(word):
        for pair, units in _DIGRAPHS:
            if word.startswith(pair, i):
                out.extend(units)
                i += 2
                break
        else:
            letter = word[i]
            if not (i and word[i - 1] == letter and letter not in "eo"):      # a doubled consonant is said once
                out.append(_LETTERS.get(letter, (HALF, 0.8)))
            i += 1
    return out


class Script(NamedTuple):
    units: Tuple[Tuple[int, float], ...]
    pauses: Tuple[float, ...]          # where, counted in weight, the punctuation falls
    total: float


def script(text: str) -> Script:
    """What a reply asks of the mouth: its shapes with their weights, and where its pauses are."""
    units: List[Tuple[int, float]] = []
    pauses: List[float] = []
    total = 0.0
    for token in re.findall(r"[a-z']+|[.,;:!?]", spoken(text[:2000])):
        if token in ".,;:!?":
            if total and (not pauses or pauses[-1] != total):
                pauses.append(total)
            continue
        for shape, weight in _word_units(token.replace("'", "")):
            units.append((shape, weight))
            total += weight
    return Script(tuple(units), tuple(pauses), total)


def _percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[int(share * (len(ordered) - 1))] if ordered else 0.0


class Timeline(NamedTuple):
    shapes: Tuple[int, ...]
    voiced_seconds: float


def align(starts: Sequence[float], durations: Sequence[float], energies: Sequence[float], words: Script,
          rate: float = DEFAULT_RATE) -> Timeline:
    """A mouth shape for every frame of the sound.

    Frames quieter than the voice are closed lips. The others walk through the words at `rate` units per voiced
    second; after a pause, the walk jumps to the punctuation nearest to where it was, if that is close enough.
    When the words run out before the voice does (or there are none), loudness opens the mouth.
    """
    if not starts:
        return Timeline((), 0.0)
    loud = max(_percentile(energies, 0.9), 0.05)
    quiet = max(0.05, 0.2 * loud)
    shapes: List[int] = []
    position = voiced = silence = 0.0
    index, before = 0, 0.0                       # the unit at `position`, and the weight before it
    for duration, energy in zip(durations, energies):
        if energy < quiet:
            silence += duration
            shapes.append(CLOSED)
            continue
        if silence >= PAUSE_SECONDS and voiced and words.pauses:
            nearest = min(words.pauses, key=lambda p: abs(p - position))
            if abs(nearest - position) <= max(5.0, 0.3 * nearest):
                position = nearest
                index, before = 0, 0.0
        silence = 0.0
        voiced += duration
        while index < len(words.units) and before + words.units[index][1] <= position:
            before += words.units[index][1]
            index += 1
        if index < len(words.units):
            shape = words.units[index][0]
            if shape == WIDE and energy < 0.5 * loud:
                shape = HALF                     # a soft vowel does not gape
        else:
            shape = SMALL if energy < 0.45 * loud else ROUND if energy < 0.75 * loud else WIDE
        shapes.append(shape)
        position += rate * duration
    return Timeline(tuple(_hold(shapes, durations)), voiced)


def _hold(shapes: List[int], durations: Sequence[float]) -> List[int]:
    """Give every run of one shape its minimum time, by taking over what follows a short one."""
    out = list(shapes)
    i = 0
    while i < len(out):
        shape, held, j = out[i], durations[i], i + 1
        while j < len(out) and (out[j] == shape or held < MIN_HOLD_SECONDS - 1e-9):
            out[j] = shape
            held += durations[j]
            j += 1
        i = j
    return out


def measured_rate(words: Script, voiced_seconds: float, previous: float = DEFAULT_RATE) -> float:
    """The voice's speed, learnt from a reply that has finished: half the old figure, half the new."""
    if words.total < 12 or voiced_seconds < 1.0:
        return previous
    found = words.total / voiced_seconds
    if not RATE_RANGE[0] <= found <= RATE_RANGE[1]:
        return previous
    return 0.5 * previous + 0.5 * found


def lookup(starts: Sequence[float], timeline: Timeline, t: float) -> Optional[int]:
    """The shape of the last frame that has started at `t`, or None before the first."""
    if not starts or t < starts[0]:
        return None
    low, high = 0, min(len(starts), len(timeline.shapes)) - 1
    while low < high:
        mid = (low + high + 1) // 2
        if starts[mid] <= t:
            low = mid
        else:
            high = mid - 1
    return timeline.shapes[low] if timeline.shapes else None
