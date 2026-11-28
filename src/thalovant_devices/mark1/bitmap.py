# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""Pictures for the Mark 1's mouth: a 32 by 8 matrix of white LEDs.

The faceplate takes an image as text. `mouth.icon=` is followed by an optional prefix
(`x=N,` `y=N,` `cP=0|1,`) and then the picture:

    W H column column column ...

`W` and `H` are the width and height as one letter each (`chr(65 + n)`), and each column is
`ceil(H / 4)` letters, one per group of four rows, each letter `chr(65 + nibble)` where bit 0 of
the nibble is the topmost row of the group. Every pixel the picture covers is overwritten, the
dark ones too, so a picture needs no clearing of what is under it.

The format is the firmware's (OpenVoiceOS/mycroft-mark1-firmware, `MycroftMouth::showIcon`);
the code here is written from its description and checked in the tests against a port of the
firmware that draws the matrix.
"""

from __future__ import annotations

from typing import Iterable, List, Sequence

WIDTH = 32
HEIGHT = 8


class Bitmap:
    """A small picture: `rows[y][x]` is 1 for a lit LED."""

    def __init__(self, width: int, height: int) -> None:
        if not (0 < width <= 52 and 0 < height <= 8):
            raise ValueError("a picture is 1..52 wide and 1..8 high")
        self.width = width
        self.height = height
        self.rows: List[List[int]] = [[0] * width for _ in range(height)]

    @classmethod
    def from_rows(cls, rows: Sequence[str], *, on: str = "#") -> "Bitmap":
        """A picture from text: `on` is a lit LED, anything else (usually `.`) is dark."""
        if not rows:
            raise ValueError("a picture needs rows")
        width = len(rows[0])
        if any(len(row) != width for row in rows):
            raise ValueError("every row of a picture is as wide as the first")
        bitmap = cls(width, len(rows))
        for y, row in enumerate(rows):
            for x, char in enumerate(row):
                bitmap.rows[y][x] = 1 if char == on else 0
        return bitmap

    def get(self, x: int, y: int) -> int:
        return self.rows[y][x] if 0 <= x < self.width and 0 <= y < self.height else 0

    def set(self, x: int, y: int, value: int = 1) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            self.rows[y][x] = 1 if value else 0

    def blit(self, other: "Bitmap", x: int, y: int = 0) -> None:
        """Draw `other` with its top left at (x, y); the part outside is cut off."""
        for oy in range(other.height):
            for ox in range(other.width):
                if other.rows[oy][ox]:
                    self.set(x + ox, y + oy, 1)

    def strip(self, x0: int, x1: int) -> "Bitmap":
        """The columns x0 up to (not including) x1, as a picture of their own."""
        x0, x1 = max(0, x0), min(self.width, x1)
        out = Bitmap(x1 - x0, self.height)
        for y in range(self.height):
            out.rows[y] = list(self.rows[y][x0:x1])
        return out

    def text(self) -> List[str]:
        return ["".join("#" if bit else "." for bit in row) for row in self.rows]

    def encode(self) -> str:
        """The picture as the faceplate reads it (without any prefix)."""
        groups = (self.height + 3) // 4
        out = [chr(65 + self.width), chr(65 + self.height)]
        for x in range(self.width):
            for group in range(groups):
                nibble = 0
                for bit in range(4):
                    y = group * 4 + bit
                    if y < self.height and self.rows[y][x]:
                        nibble |= 1 << bit
                out.append(chr(65 + nibble))
        return "".join(out)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Bitmap) and self.rows == other.rows

    def __hash__(self) -> int:
        return hash(tuple(tuple(row) for row in self.rows))


def decode(code: str) -> Bitmap:
    """The inverse of `Bitmap.encode`, for tests and for reading the editor's strings."""
    if len(code) < 2:
        raise ValueError("too short to be a picture")
    width, height = ord(code[0]) - 65, ord(code[1]) - 65
    groups = (height + 3) // 4
    if len(code) != 2 + width * groups:
        raise ValueError("the picture's size and its letters disagree")
    bitmap = Bitmap(width, height)
    cursor = 2
    for x in range(width):
        for group in range(groups):
            nibble = ord(code[cursor]) - 65
            cursor += 1
            for bit in range(4):
                y = group * 4 + bit
                if y < height and nibble >> bit & 1:
                    bitmap.rows[y][x] = 1
    return bitmap


def blank() -> Bitmap:
    return Bitmap(WIDTH, HEIGHT)


def join(parts: Iterable[Bitmap]) -> Bitmap:
    """Pictures side by side, one dark column between them."""
    parts = list(parts)
    width = sum(p.width for p in parts) + max(0, len(parts) - 1)
    height = max(p.height for p in parts)
    out = Bitmap(width, height)
    x = 0
    for part in parts:
        out.blit(part, x, 0)
        x += part.width + 1
    return out
