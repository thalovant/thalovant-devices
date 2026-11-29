# The Mark 1 faceplate firmware (1.6.0)

The Arduino (ATmega328P) behind the eyes, the mouth and the knob. Based on
[OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware) at commit `8f4dd29`
(1.4.2), kept here since 2026-11-26. Apache-2.0; the libraries under `lib/` and the Arduino core in the built image
have their own licences, and a released image comes with its source: [NOTICE.md](NOTICE.md).

## What changed

| | 1.4.2 | here |
| --- | --- | --- |
| Holding the knob | the menu after 2 s | 3 s: `mic.mute.toggle` (1.4.3); the menu after 7 s |
| Serial line | 9600 baud, every command echoed | the same at start; can be moved to 19200 with short answers |
| Open eyes at rest | redrawn about 560 times a second, interrupts off two fifths of the time | twice a second |
| A change of colour | one LED at a time, with a pause after each | all at once |
| Blinking and breathing colours | sent step by step by the Pi | `eyes.flash`, `eyes.pulse` |
| Mouth brightness | the menu only | `mouth.level=1..16` |
| A hung chip | stays hung | restarts after 4 s (watchdog) |
| `system.reset` | jumps to address 0 | resets the chip |
| A long picture command | could write past its buffer | refused |
| Memory with ordinary commands | about 15 bytes between heap and stack | about 170: a line is worked on where it is |
| A change of brightness (1.6) | redraws the eyes whole, over a volume bar, a squint or a blink | keeps the picture |
| A change of eye colour (1.6) | at once | at once, or fading (`eyes.fade`) |
| Lips (1.6) | seven fixed shapes | any width and opening (`mouth.lips`) as well |
| Scrolling text (1.6) | one LED every 150 ms | any speed from 40 to 400 ms (`mouth.speed`) |
| A Pi that stops talking (1.6) | the face stays as it was | sleeps after the time asked (`system.watch`) |

## New commands

| Command | |
| --- | --- |
| `system.echo=0` | answer each command with `ok <characters taken>` after doing it, instead of echoing it |
| `system.baud=19200` | the rate after this command's answer: 9600 or 19200 |
| `system.ping` | only the answer |
| `eyes.flash=<colour>,<ms>` | the colour and dark, `ms` each, until another command for the eyes |
| `eyes.pulse=<colour>,<ms>` | the colour fading down and up every `ms` |
| `mouth.level=<1..16>` | the mouth's brightness; 16 at start |
| `eyes.fade=<ms>` | (1.6) how long a change of colour takes from now on, 0 to 2000; open eyes at rest only; 0 at start |
| `mouth.lips=<width>,<height>` | (1.6) lips 2 to 32 LEDs wide and 0 (closed) to 6 rows open; not over a text or a picture |
| `mouth.speed=<ms>` | (1.6) how long a scrolling text takes to move one LED, 40 to 400; 150 at start |
| `system.watch=<seconds>` | (1.6) after that long without a command the eyes breathe dimly, the mouth is a short line and the faceplate says `face.asleep`; 0 at start: never |

A faceplate moved off the stock line comes back to 9600 with the echo after **15 seconds without a command it
understands**, so a program that does not know this firmware finds it as it always was. A line is at most 95
characters here; the rest is dropped (and the answer's count says so).

19200 is the ceiling: drawing the eyes stops the chip's interrupts for about 0.72 ms, and a character is lost when a
fourth one begins before the first of the three its serial port can hold has been read: after about 1.05 ms at 19200,
but already after 0.53 ms at 38400.

**Flash** is tight too. The two fonts used to be stored twice and one menu calculation pulled in the decimal-maths
library: both are fixed (1.6), which is where the room for the new commands came from.

**Memory** is the tightest thing here: 2 KB, and the old firmware's heap and stack came within 15 bytes of each other.
A command is worked on in the buffer it arrived in; do not copy lines. The simulator tests measure the room left.

## Build and test

```bash
./build.sh /tmp/mark1-fw                  # a container with PlatformIO; firmware.hex and its source archive land there
sim/test_firmware.py /tmp/mark1-fw        # the build on a simulated chip (simavr, in a container)
```

The simulator does not model characters lost while interrupts are off, noise at a wrong rate, or the LEDs, and its
knob timings run twice as fast. Those need a real faceplate.

**Size:** the image must stay under 30720 bytes. The chip's fuses send a reset to the 2 KB above that, which must be
empty.

## Flash

Read [the Mark 1 notes](https://github.com/thalovant/thalovant-devices/blob/main/docs/mark1.md) first: back the chip up, and write the new image alone.
