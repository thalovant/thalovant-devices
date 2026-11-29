# Licences of the Mark 1 faceplate firmware

This directory, and the `mark1-faceplate-firmware.hex` built from it, combine the work of several authors. The paths
below are those of `firmware/mark1/` in [the repository](https://github.com/thalovant/thalovant-devices), which are
also those at the top of a release's `mark1-faceplate-firmware-source.tar.gz`.

## Source

The firmware is [OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware) at commit
`8f4dd29` (1.4.2), Copyright 2017 Mycroft AI, Inc., under the Apache License 2.0 (`LICENSE.md`, which also carries the
texts that project ships for its libraries). Thalovant has changed it since 2026: each changed source file and
`platformio.ini` says so at its top, and `README.md` lists the changes. `sim/` and `build.sh` are Thalovant's own,
Apache-2.0.

## What is linked into the built image

| Part | Where | Copyright | Licence |
| --- | --- | --- | --- |
| The faceplate firmware | `src/`, `lib/*Processor`, `lib/Mycroft*`, `lib/HardwareTester` | Mycroft AI, Inc.; Thalovant | Apache-2.0 (`LICENSE.md`) |
| Adafruit NeoPixel 1.0.4, unchanged | `lib/Adafruit_NeoPixel/` | Phil Burgess and other contributors, for Adafruit Industries | LGPL-3.0-or-later, as the source files say (`licenses/LGPL-3.0.txt`, which adds to `licenses/GPL-3.0.txt`). The `COPYING` file that comes with it holds the LGPL 2.1 text |
| ClickEncoder, unchanged | `lib/ClickEncoder/` | (c) 2010-2014 karl@pitrich.com and the authors named in the files | BSD-2-Clause (`lib/ClickEncoder/LICENSING.txt`) |
| HT1632, changed so each font is stored once and no decimal-maths library is needed | `lib/HT1632/` | (c) 2011 Gaurav Manek; the 8x4 font also Isaac Ward, 2016 | MIT (`lib/HT1632/LICENSE`) |
| TimerOne, unchanged | `lib/TimerOne/` | Jesse Tane, Jérôme Despatis, Michael Polli, Paul Stoffregen | [Creative Commons Attribution 3.0 United States](https://creativecommons.org/licenses/by/3.0/us/), as `TimerOne.h` and `TimerOne.cpp` say |
| Arduino AVR core 5.4.0 (PlatformIO `framework-arduino-avr`) | `arduino-core/` in the source archive; fetched by the build otherwise | Copyright (c) 2005 and later, the Arduino team and the authors named in its files | LGPL-2.1-or-later (the text is in `LICENSE.md`) |
| avr-libc 2.0.0 | part of the toolchain | the authors in `licenses/avr-libc.txt` | modified BSD |
| libgcc (avr-gcc 7.3.0) | part of the toolchain | Free Software Foundation | GPL-3.0-or-later with the GCC Runtime Library Exception |

## Changing a library and building the image again

A release that carries the `.hex` also carries `mark1-faceplate-firmware-source.tar.gz`: the firmware as it was built,
with the Arduino core it was built with. Unpack it, edit what you like under `lib/`, `src/` or `arduino-core/`, and run
`./build.sh OUTPUT_DIRECTORY` there (it needs podman or docker, and a network for the tools). When `arduino-core/` is
there, that core is the one compiled. In a clone of the repository, which has no `arduino-core/`, copy that directory
out of the archive into `firmware/mark1/` to change the core.

Flashing your own image is described in
[the Mark 1 notes](https://github.com/thalovant/thalovant-devices/blob/main/docs/mark1.md). The chip is not locked: it
takes any image written to it.

`build.sh` fetches the pinned tools (PlatformIO 6.2.0, the `atmelavr` platform 5.3.0 and what it names) from their
publishers.
