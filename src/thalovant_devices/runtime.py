# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""What every device daemon shares: a loop that ends on a signal, and systemd's notifications.

A daemon is a function that is called every `interval` seconds with the satellite's latest
snapshot. This module owns the clock, the signals and the watchdog; the daemon owns the
device.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
from typing import Callable, Optional, Union

from .state import Snapshot, StateReader

log = logging.getLogger("thalovant.devices.runtime")


def sd_notify(message: str, *, environ: Optional[dict] = None) -> bool:
    """Tell systemd something (`READY=1`, `WATCHDOG=1`); False when not under systemd."""
    env = os.environ if environ is None else environ
    address = env.get("NOTIFY_SOCKET")
    if not address:
        return False
    if address[0] == "@":
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.connect(address)
            sock.sendall(message.encode())
        return True
    except OSError:
        return False


def nothing_to_do(reason: str) -> int:
    """End a daemon that has no device to drive, cleanly: systemd treats a `Type=notify` unit that exits
    before READY=1 as having failed, and "there is no faceplate on this Pi" is not a failure."""
    log.info("%s", reason)
    sd_notify("READY=1\nSTATUS=%s" % reason.replace("\n", " "))
    time.sleep(0.3)          # systemd matches a notification to its sender: one from a process that has already gone is dropped
    return 0


def watchdog_interval(environ: Optional[dict] = None) -> Optional[float]:
    """Half of systemd's WatchdogSec, or None when no watchdog is set."""
    env = os.environ if environ is None else environ
    try:
        usec = int(env.get("WATCHDOG_USEC", ""))
    except ValueError:
        return None
    return usec / 2_000_000.0 if usec > 0 else None


class Stopper:
    """Set by SIGTERM and SIGINT; the loop ends at its next turn."""

    def __init__(self) -> None:
        self.event = threading.Event()

    def install(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.event.set())

    def __bool__(self) -> bool:
        return self.event.is_set()


def run_loop(reader: StateReader, tick: Callable[[Snapshot, float], None], *,
             interval: Union[float, Callable[[], float]],
             stopper: Stopper, monotonic: Callable[[], float] = time.monotonic) -> None:
    """Call `tick(snapshot, now)` every `interval` seconds until stopped. An `interval` that is a function is
    asked after each tick, so a loop can slow down while it has nothing to show.

    An exception in `tick` is logged and the loop carries on: a lamp that stops because of one
    bad document would stay dark until somebody notices. A tick that fails every time is logged
    every time, which is loud enough.
    """
    sd_notify("READY=1")
    every = watchdog_interval()
    last_dog = 0.0
    failures = 0
    while not stopper:
        started = monotonic()
        try:
            tick(reader.poll(), started)
            failures = 0
        except Exception:  # noqa: BLE001
            failures += 1
            if failures <= 3 or failures % 100 == 0:
                log.exception("the loop's tick failed (%d in a row)", failures)
        if every is not None and started - last_dog >= every:
            sd_notify("WATCHDOG=1")
            last_dog = started
        spent = monotonic() - started
        pause = (interval() if callable(interval) else interval) - spent
        if pause > 0:
            if stopper.event.wait(pause):
                break
    sd_notify("STOPPING=1")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",  # journald stamps the time
    )
