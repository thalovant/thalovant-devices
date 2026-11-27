#!/usr/bin/env python3
"""The faceplate firmware on a simulated chip (see faceplate_sim.c).

    ./build.sh /tmp/fw && sim/test_firmware.py /tmp/fw [a build to compare the mouth with]

What the simulator does not model: bytes lost while interrupts are off, line noise at a wrong rate, the LEDs
themselves, and the exact speed of Timer1 (the knob's hold times run twice as fast here).
"""

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
failures = []


def run(build, script):
    done = subprocess.run([str(HERE / "sim.sh"), build], input="\n".join(script) + "\n", capture_output=True, text=True, timeout=600)
    lines = [l for l in done.stdout.splitlines() if re.match(r"^\d+\.\d ", l)]
    if done.returncode or any(" ! " in l for l in lines):
        raise SystemExit("the simulator failed:\n%s\n%s" % (done.stdout[-3000:], done.stderr[-3000:]))
    return lines


def said(lines):
    """What the chip printed."""
    return [l.split(" < ", 1)[1] for l in lines if " < " in l]


def numbers(lines, what):
    return [float(l.rsplit(" ", 1)[1]) for l in lines if " = %s:" % what in l]


def section(lines, start, end=None):
    """The lines between two `send` markers."""
    first = next(i for i, l in enumerate(lines) if l.endswith("> " + start))
    last = next((i for i in range(first + 1, len(lines)) if end and lines[i].endswith("> " + end)), len(lines))
    return lines[first:last]


def check(name, ok, detail=""):
    print("%s %s %s" % ("ok  " if ok else "FAIL", name, "" if ok else detail))
    if not ok:
        failures.append(name)


def send(line, wait=100):
    return ["send " + line, "wait %d" % wait]


def main(build, reference=None):
    # -- as a stock faceplate ----------------------------------------------------------------------
    out = run(build, ["wait 1500", *send("system.version"), *send("eyes.reset", 1200), "eyes", "wait 2000", "eyes",
                      *send("eyes.color=255"), "eyes", "wait 20000", *send("system.version"), "baud"])
    words = said(out)
    check("starts once, as 1.5.0", [w for w in words if "Connected" in w] == ["Mycroft Mark 1 v1.5.0 - Connected"], words)
    check("echoes and answers its version", words.count("Command: system.version") == 2 and words.count("Mycroft Mark 1 v1.5.0") == 2, words)
    redraws = numbers(out, "eye redraws")
    check("open eyes at rest are drawn about twice a second (1.4.3: 560 times)", 2 <= redraws[1] <= 8, redraws)
    check("a colour is one redraw", 1 <= redraws[2] <= 2, redraws)
    check("9600 baud", abs(numbers(out, "baud")[0] - 9600) < 100, numbers(out, "baud"))

    # -- the faster, quieter line ------------------------------------------------------------------
    keep = []
    for _ in range(5):
        keep += ["wait 8000", *send("system.ping")]
    out = run(build, ["wait 1500", *send("system.echo=0"), *send("eyes.color=255"), *send("system.baud=19200"), "baud",
                      "rate 19200", *send("system.version"), *keep, "baud", "wait 16000", "baud", "rate 9600",
                      *send("system.version"), *send("system.baud=38400"), "baud"])
    words = said(out)
    check("echo off: one `ok <length>` for each command", words[words.index("Command: system.echo=0") + 1] == "ok 13"
          and "ok 14" in words and "ok 17" in words and "Command: eyes.color=255" not in words, words)
    rates = numbers(out, "baud")
    check("switches to 19200 and stays while it is spoken to", abs(rates[0] - 19200) < 400 and abs(rates[1] - 19200) < 400, rates)
    check("falls back to 9600 and echo after 15 quiet seconds", abs(rates[2] - 9600) < 100 and words[-4:].count("Command: system.version") == 1, (rates, words[-6:]))
    check("refuses a rate it cannot keep up with", abs(rates[3] - 9600) < 100, rates)

    # -- effects -----------------------------------------------------------------------------------
    out = run(build, ["wait 1500", *send("eyes.reset", 800), "eyes", *send("eyes.flash=16762655,600", 5900), "eyes",
                      *send("eyes.level=5", 100), *send("eyes.color=255", 600), "eyes", "wait 3000", "eyes",
                      *send("eyes.pulse=16744463,1600", 3100), "eyes", *send("eyes.reset", 600), "eyes", "wait 2000", "eyes"])
    redraws = numbers(out, "eye redraws")
    check("flash: a redraw each 600 ms", 9 <= redraws[1] <= 12, redraws)
    check("a colour ends the flash", redraws[3] <= 8, redraws)
    check("pulse: about 32 redraws a breath", 50 <= redraws[4] <= 75, redraws)
    check("reset ends the pulse", redraws[6] <= 6, redraws)

    # -- bad input ---------------------------------------------------------------------------------
    long_first = "mouth.icon=" + "A" * 75 + "$"
    out = run(build, ["wait 1500", *send("system.echo=0"), *send(long_first, 200), *send("mouth.icon=$" + "B" * 70, 200),
                      *send("mouth.icon=", 100), *send("mouth.icon=x=0,y=0,ZZAAAA", 100), *send("mouth.text=" + "W" * 300, 500),
                      *send("weather.display=", 100), *send("weather.display=-1234567,", 100), *send("eyes.flash=,", 100),
                      *send("eyes.set=999999,5", 100), *send("mouth.level=3", 100), *send("mouth.level=99", 100),
                      *send("", 100), *send("nonsense", 100), *send("system.blink=-5", 100), *send("system.version", 300)])
    words = said(out)
    check("survives long and broken lines", words.count("Mycroft Mark 1 v1.5.0") == 1 and sum("Connected" in w for w in words) == 1, words)
    check("a line too long is cut, and the answer says how much was taken", "ok 95" in words, words)

    # -- a line sent in pieces ---------------------------------------------------------------------
    out = run(build, ["wait 1500", "raw system.ver", "wait 300", *send("sion", 200), "raw system.version", "wait 1500"])
    words = said(out)
    check("a slow line is one line, and one with no newline is taken after a second",
          words.count("Mycroft Mark 1 v1.5.0") == 2, words)

    # -- the mouth ---------------------------------------------------------------------------------
    pictures = ["mouth.text=HI", "mouth.icon=x=0,cP=1,IIAAAAAAAAAAAAAAAAPPPPPPPPAAAAAAAA", "weather.display=-12,x=2,IIPAPAPAPAPAPAPAPA",
                "weather.display=7,x=2,IIAAAAAAAAAAAAAAAA", "mouth.viseme=1", "mouth.reset", "mouth.viseme=4", "mouth.icon=x=3,y=0,cP=0,CIPPPP"]
    script = ["wait 1500", *send("mouth.reset", 300)]
    for line in pictures:
        script += [*send(line, 400), "mouth"]
    shown = [l.rsplit(" ", 1)[1] for l in run(build, script) if " = mouth:" in l]
    check("the mouth is drawn: text, pictures, the temperature, lips and dark",
          len(shown) == len(pictures) and len(set(shown)) >= 6 and set(shown[5]) == {"0"}, shown)
    if reference:
        before = [l.rsplit(" ", 1)[1] for l in run(reference, script) if " = mouth:" in l]
        check("and exactly as the reference build draws it", before == shown, [i for i, (a, b) in enumerate(zip(before, shown)) if a != b])

    # -- memory ------------------------------------------------------------------------------------
    symbols = {name: address for address, _, name in
               (l.split() for l in (Path(build) / "symbols.txt").read_text().split("\n") if l.strip())}
    weather = "weather.display=-12,x=2,IIAAAAAAAAAAAAAAAA"
    script = ["wait 1500", "heap %s %s" % (symbols["__brkval"], symbols["__heap_start"]), *send("eyes.reset", 800), "memory"]
    for n in range(12):
        script += [*send("mouth.text=" + "N" * (8 + 3 * n), 250), *send(weather, 200), *send("eyes.flash=16762655,600", 100),
                   *send("mouth.icon=x=16,cP=0,QI" + "A" * 32, 150), *send("eyes.pulse=16744463,1100", 100)]
    script += ["memory"]
    for length in (60, 100, 122, 150):
        script += [*send("mouth.text=" + "L" * length, 500), *send(weather, 300), *send("mouth.icon=" + "A" * min(length, 115), 200),
                   *send("weather.display=" + "1" * min(length, 110) + ",", 200)]
    script += ["memory", *send("system.version", 300)]
    out = run(build, script)
    room = [int(v) for v in numbers(out, "memory")]
    check("room to spare between heap and stack with the Pi's own lines (1.4.3 had about 15 bytes)", room[1] >= 100, room)
    check("and the two never meet with other programs' long ones", room[2] >= 24, room)
    check("still answering", "Mycroft Mark 1 v1.5.0" in said(out), said(out)[-4:])

    # -- restart -----------------------------------------------------------------------------------
    out = run(build, ["wait 1500", *send("system.echo=0"), *send("system.reset", 5000), *send("system.version", 300), "wait 10000"])
    words = said(out)
    check("system.reset restarts the chip once, back to the stock line",
          sum("Connected" in w for w in words) == 2 and "Command: system.version" in words and "mic.mute.toggle" not in words, words)

    # -- the knob ----------------------------------------------------------------------------------
    out = run(build, ["wait 1500", "press", "wait 150", "release", "wait 500", "press", "wait 2200", "release", "wait 6000",
                      "press", "wait 4500", "release", *send("mouth.text=HI", 200), "wait 6000", *send("system.version", 200)])
    words = said(out)
    check("a short press is a press", words.count("mycroft.stop") == 1, words)
    check("a hold toggles the mute, once", words.count("mic.mute.toggle") == 2, words)
    check("the menu opens on a longer hold and closes by itself", sum("Connected" in w for w in words) == 1, words)

    print("%d check(s) failed" % len(failures) if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]) if len(sys.argv) > 1 else __doc__)
