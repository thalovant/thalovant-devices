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
import os
import stat
from typing import Any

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
