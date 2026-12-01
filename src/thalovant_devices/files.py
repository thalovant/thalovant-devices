# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""Reading, as root, a file in a folder somebody else owns.

The daemons run as root and read what the satellite's account writes: its state, its control endpoint, its speech
timeline, the old software's settings. Whoever owns the folder chooses what a path in it leads to, and can change that
between two looks: to a device (opening a watchdog arms it), to a pipe (opening one waits for ever), to a file with no
end. So the target is first only named (`O_PATH` opens nothing), looked at, and then that very file is read.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import stat
from typing import Any

log = logging.getLogger("thalovant.devices.files")

#: What a daemon of this version can show when the satellite asks (`shows.json`).
SHOWS = ("find", "wake_try", "mic_unmute")
#: `shows.json` is written again this often: it carries the board's mute, which the satellite
#: only goes by while it is fresh.
SHOWS_EVERY = 5.0
#: The folders a failed write has been said of.
_unwritten: set = set()

#: Where "regular files" are the kernel talking: reading some of them waits, or takes the message away.
_KERNEL = ("/proc/", "/sys/")


def read_regular(path: Any, limit: int) -> bytes:
    """The whole of a regular file of at most `limit` bytes; OSError for anything else, which is never opened."""
    handle = os.open(str(path), os.O_PATH | os.O_CLOEXEC)
    try:
        same = "/proc/self/fd/%d" % handle                # that file, whatever the path leads to by now
        if not stat.S_ISREG(os.fstat(handle).st_mode) or os.readlink(same).startswith(_KERNEL):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        with open(same, "rb") as stream:
            data = stream.read(limit + 1)
    finally:
        os.close(handle)
    if len(data) > limit:
        raise OSError(errno.EFBIG, "larger than %d bytes" % limit, str(path))
    return data


def write_shows(path: Any, *, mute: bool = False, shows: Any = SHOWS) -> bool:
    """Say what this daemon's light can show, for the satellite to read: it cannot tell a daemon's version. `mute`:
    the board's own mute is wanted. The folder is the unit's own `RuntimeDirectory`; anybody may read the file."""
    part = "%s.part" % path
    try:
        os.makedirs(os.path.dirname(str(path)), mode=0o755, exist_ok=True)
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            os.fchmod(handle, 0o644)                      # whatever the umask says
            os.write(handle, json.dumps({"v": 1, "shows": list(shows), "mute": bool(mute)}).encode("ascii"))
        finally:
            os.close(handle)
        os.replace(part, str(path))
    except OSError as error:
        if str(path) not in _unwritten:                  # once: it is tried every few seconds
            _unwritten.add(str(path))
            log.warning("the satellite will not know what this light can show (%s)", error)
        return False
    _unwritten.discard(str(path))
    return True


def remove_shows(path: Any) -> None:
    try:
        os.unlink(str(path))
    except OSError:
        pass
