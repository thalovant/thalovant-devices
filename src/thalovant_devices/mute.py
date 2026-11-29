# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""The microphone's mute: what holding the main button does.

The satellite records from PipeWire, so muting means muting the board's own capture nodes (`wpctl set-mute`): every
program then hears silence, the wake word included. The daemons run as root and the satellite's PipeWire is its
account's, so the tools run as that account. The choice is kept in a file, and pushed again while it holds, so that
a restart of PipeWire, of this daemon or of the board never opens a muted microphone. The satellite is told
(`POST /v1/mic`) for its two-note sound.
"""

from __future__ import annotations

import json
import logging
import os
import pwd
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, List, Optional

log = logging.getLogger("thalovant.devices.mute")

#: How often a mute is pushed again (PipeWire comes back unmuted after a restart).
REASSERT_SECONDS = 5.0
COMMAND_TIMEOUT = 5.0
#: Where the daemons keep it (their systemd StateDirectory).
KEEP_DIR = "/var/lib/thalovant-devices"
#: The capture nodes that are the board's microphones: PipeWire names ALSA capture nodes like this.
NODE_PREFIX = "alsa_input."


class MicMute:
    def __init__(self, owner: Callable[[], Optional[int]], keep: Path, *, tell: Optional[Callable[[bool], None]] = None,
                 run: Callable[..., Any] = subprocess.run, clock: Callable[[], float] = time.monotonic) -> None:
        """`owner` says which account's PipeWire it is (a uid, or None when that is not known yet)."""
        self.owner = owner
        self.keep_file = Path(keep)
        self.tell = tell
        self._run = run
        self._clock = clock
        self._lock = threading.Lock()
        #: What the person wants.
        self.muted = self.keep_file.exists()
        #: Whether PipeWire has taken a mute: what a lamp may say.
        self.off = False
        self._next = 0.0
        self._worker: Optional[threading.Thread] = None

    # -- what is asked ------------------------------------------------------------------------

    def toggle(self) -> bool:
        """Mute, or unmute. Returns whether PipeWire took it; the satellite is told only then."""
        return self.set(not self.muted)

    def set(self, muted: bool) -> bool:
        with self._lock:
            self.muted = bool(muted)
            self._remember()
            ok = self._push(self.muted)
            self.off = self.muted if ok else self.off
            self._next = self._clock() + REASSERT_SECONDS
        if ok:
            log.info("the microphone is %s", "muted" if muted else "on again")
            if self.tell is not None:
                self.tell(bool(muted))
        else:
            log.error("could not %s the microphone: PipeWire did not take it", "mute" if muted else "unmute")
        return ok

    def keep(self) -> None:
        """Call often. While muted (or until an unmute has been taken) the choice is pushed again, off the caller's
        thread, every `REASSERT_SECONDS`."""
        if not (self.muted or self.off) or self._clock() < self._next:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._next = self._clock() + REASSERT_SECONDS
        self._worker = threading.Thread(target=self._again, name="thalovant-devices-mute", daemon=True)
        self._worker.start()

    def _again(self) -> None:
        with self._lock:
            if self._push(self.muted):
                self.off = self.muted
            elif self.muted:
                self.off = False

    # -- PipeWire ------------------------------------------------------------------------------

    def _remember(self) -> None:
        try:
            if self.muted:
                self.keep_file.parent.mkdir(parents=True, exist_ok=True)
                self.keep_file.write_text("muted\n", encoding="ascii")
            elif self.keep_file.exists():
                self.keep_file.unlink()
        except OSError as error:
            log.warning("cannot keep the mute in %s: %s", self.keep_file, error)

    def _tool(self, uid: int, command: List[str]) -> Optional[str]:
        env = {"XDG_RUNTIME_DIR": "/run/user/%d" % uid, "PATH": "/usr/bin:/bin"}
        extra: dict = {}
        if os.geteuid() == 0 and uid != 0:
            extra = {"user": uid, "group": pwd.getpwuid(uid).pw_gid, "extra_groups": []}
        try:
            done = self._run(command, env=env, capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False, **extra)
        except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
            log.debug("%s: %s", command[0], error)
            return None
        return done.stdout if done.returncode == 0 else None

    def sources(self, uid: int) -> List[int]:
        """The ids of the board's capture nodes."""
        text = self._tool(uid, ["pw-dump"])
        if not text:
            return []
        try:
            graph = json.loads(text)
        except (ValueError, RecursionError):
            return []
        found = []
        for item in graph if isinstance(graph, list) else []:
            info = item.get("info") if isinstance(item, dict) else None
            props = info.get("props") if isinstance(info, dict) else None
            if (isinstance(props, dict) and props.get("media.class") == "Audio/Source"
                    and str(props.get("node.name", "")).startswith(NODE_PREFIX) and isinstance(item.get("id"), int)):
                found.append(item["id"])
        return found

    def _push(self, muted: bool) -> bool:
        uid = self.owner()
        if uid is None:
            return False
        nodes = self.sources(uid)
        if not nodes:
            return False
        return all(self._tool(uid, ["wpctl", "set-mute", str(node), "1" if muted else "0"]) is not None for node in nodes)
