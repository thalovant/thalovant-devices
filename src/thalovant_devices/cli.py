# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
"""thalovant-devices: run the daemons, look after them.

    thalovant-devices run mark1|aiy|led      a daemon (what the systemd units run)
    thalovant-devices check                  what is here, what is configured, what is wrong
    thalovant-devices config                 the effective configuration
    thalovant-devices mark1 status|text|time|demo|raw ...   talk to the running Mark 1 daemon
    thalovant-devices mark1 probe            ask the faceplate itself (daemon stopped)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

from . import __version__
from . import config as configuration
from .control import ControlClient, ControlError
from .state import StateReader

_SERVICES = ("mark1", "aiy", "led")


def _check(args: argparse.Namespace) -> int:
    cfg, problems = configuration.load(args.config)
    bad = 0
    print("thalovant-devices %s" % __version__)
    path = Path(args.config or os.environ.get(configuration.ENV_PATH) or configuration.DEFAULT_PATH)
    print("configuration: %s (%s)" % (path, "found" if path.exists() else "absent, using the defaults"))
    for problem in problems:
        print("  ! %s" % problem)
        bad += 1
    state_path, control_path = configuration.state_paths(cfg)
    snap = StateReader(state_path).poll()
    if snap.alive:
        print("satellite: %s (hub %s)" % (snap.state, {True: "connected", False: "NOT connected", None: "unknown"}[snap.hub_connected]))
    else:
        print("satellite: not running (%s is missing or stale)" % state_path)
        bad += 1
    try:
        ControlClient(control_path).call("GET", "/v1/volume")
        print("control port: answers")
    except ControlError as error:
        print("control port: %s" % error)
        bad += 1
    mark1 = cfg.mark1
    present = "://" in mark1.port or os.path.exists(mark1.port)
    print("mark1: %s on %s (%s)" % (mark1.enabled, mark1.port, "present" if present else "no such device"))
    if os.path.isdir(cfg.aiy.sysfs):
        aiy_found = "LED driver found at %s" % cfg.aiy.sysfs
    elif os.path.exists(cfg.aiy.multicolor + "/multi_intensity"):
        aiy_found = "multicolor LED found at %s" % cfg.aiy.multicolor
    else:
        aiy_found = "no LED at %s or %s" % (cfg.aiy.sysfs, cfg.aiy.multicolor)
    print("aiy: %s (%s)" % (cfg.aiy.enabled, aiy_found))
    print("led: %s (%s)" % (cfg.led.enabled, "GPIO %s" % cfg.led.gpio if cfg.led.gpio is not None else "no gpio set"))
    return 1 if bad else 0


def _config(args: argparse.Namespace) -> int:
    cfg, problems = configuration.load(args.config)
    try:
        import yaml

        print(yaml.safe_dump(json.loads(json.dumps(cfg)), sort_keys=False), end="")
    except ImportError:
        print(json.dumps(cfg, indent=2))
    for problem in problems:
        print("# ! %s" % problem, file=sys.stderr)
    return 1 if problems else 0


def _run(args: argparse.Namespace) -> int:
    if args.service == "mark1":
        from .mark1.daemon import main
    elif args.service == "aiy":
        from .aiy.daemon import main
    else:
        from .led.daemon import main
    return main(args.config, args.verbose)


def _mark1(args: argparse.Namespace) -> int:
    from .mark1 import daemon

    if args.action == "probe":
        return _probe(args)
    command: dict = {"cmd": args.action}
    if args.action == "text":
        command["text"] = " ".join(args.rest)
    elif args.action == "time" and args.rest:
        command["seconds"] = float(args.rest[0])
    elif args.action == "raw":
        command["line"] = " ".join(args.rest)
    elif args.action == "mute":
        command["value"] = args.rest[0] if args.rest else "toggle"
    try:
        answer = daemon.ask(command)
    except OSError as error:
        print("the Mark 1 daemon is not running (%s); start it with: systemctl start thalovant-mark1" % error, file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=2) if args.action == "status" else ("ok" if answer.get("ok") else "refused: %s" % answer.get("error", "")))
    return 0 if answer.get("ok") else 1


def _probe(args: argparse.Namespace) -> int:
    """Open the faceplate's port ourselves and see what it says. For a first install, with the daemon stopped."""
    from .mark1 import daemon, protocol
    from .mark1.link import open_serial

    cfg, _ = configuration.load(args.config)
    if os.path.exists(daemon.SOCKET_PATH):
        print("the daemon is running and holds the port: use `mark1 status`, or stop it first", file=sys.stderr)
        return 1
    try:
        port = open_serial(cfg.mark1.port, cfg.mark1.rate, timeout=0.3)
    except Exception as error:  # noqa: BLE001
        print("cannot open %s: %s" % (cfg.mark1.port, error), file=sys.stderr)
        return 1
    parser = protocol.LineParser()
    firmware: Optional[str] = None
    try:
        deadline = time.monotonic() + 3.0
        buffer = b""
        asked = False
        while time.monotonic() < deadline + 3.0:
            if not asked and time.monotonic() > deadline - 0.5:
                port.write(b"system.version\n")
                asked = True
            data = port.read(64)
            if data:
                lines, buffer = protocol.split_lines(buffer + data)
                for text in lines:
                    event = parser.parse(text)
                    if event.kind in (protocol.BOOT, protocol.VERSION):
                        firmware = event.value
            if firmware and asked:
                break
        if firmware:
            print("faceplate answers: firmware %s%s" % (firmware, "" if firmware == protocol.FIRMWARE_VERSION else
                                                          " (this release was written for %s)" % protocol.FIRMWARE_VERSION))
            for line in ("eyes.color=%d" % protocol.pack_colour(26, 199, 255), "eyes.blink=b", "mouth.text=HELLO"):
                port.write((line + "\n").encode())
                time.sleep(0.2)
            return 0
        print("the faceplate did not answer on %s at %d baud" % (cfg.mark1.port, cfg.mark1.rate), file=sys.stderr)
        return 1
    finally:
        port.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="thalovant-devices", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=None, help="the configuration file (default /etc/thalovant/devices.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run a device daemon")
    run.add_argument("service", choices=_SERVICES)
    run.set_defaults(handler=_run)
    sub.add_parser("check", help="what is here and what is wrong").set_defaults(handler=_check)
    sub.add_parser("config", help="print the effective configuration").set_defaults(handler=_config)
    mark1 = sub.add_parser("mark1", help="talk to the Mark 1 faceplate daemon")
    mark1.add_argument("action", choices=("status", "text", "time", "demo", "raw", "probe", "mute"))
    mark1.add_argument("rest", nargs="*")
    mark1.set_defaults(handler=_mark1)
    args = parser.parse_args(argv)
    return int(args.handler(args))
