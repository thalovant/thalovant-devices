# Licences of the Mark 1 faceplate firmware

This directory, and the `mark1-faceplate-firmware.hex` built from it, combine the work of several authors.

## Source

The firmware is [OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware) at commit
`8f4dd29`, Copyright 2017 Mycroft AI, Inc., under the Apache License 2.0 ([LICENSE.md](LICENSE.md), which also carries
the texts that project ships for its libraries). Thalovant has changed it since 2026: each changed file of Mycroft's
says so at its top, and [README.md](README.md) lists the changes. `sim/` and `build.sh` are Thalovant's own,
Apache-2.0.

## What is linked into the built image

| Part | Where | Copyright | Licence |
| --- | --- | --- | --- |
| The faceplate firmware | `src/`, `lib/*Processor`, `lib/Mycroft*`, `lib/HardwareTester` | Mycroft AI, Inc.; Thalovant | [Apache-2.0](LICENSE.md) |
| Adafruit NeoPixel 1.0.4, unchanged | `lib/Adafruit_NeoPixel/` | Phil Burgess and other contributors, for Adafruit Industries | LGPL-3.0-or-later, as the source files say ([LGPL-3.0](licenses/LGPL-3.0.txt), which adds to [GPL-3.0](licenses/GPL-3.0.txt)). The `COPYING` file that comes with it holds the LGPL 2.1 text |
| ClickEncoder, unchanged | `lib/ClickEncoder/` | (c) 2010-2014 karl@pitrich.com and the authors named in the files | [BSD-2-Clause](lib/ClickEncoder/LICENSING.txt) |
| HT1632, changed so each font is stored once and for the room it needs | `lib/HT1632/` | (c) 2011 Gaurav Manek; the 8x4 font also Isaac Ward, 2016 | [MIT](lib/HT1632/LICENSE) |
| TimerOne, unchanged | `lib/TimerOne/` | Jesse Tane, Jérôme Despatis, Michael Polli, Paul Stoffregen | [Creative Commons Attribution 3.0 United States](https://creativecommons.org/licenses/by/3.0/us/), as `TimerOne.h` and `TimerOne.cpp` say |
| Arduino AVR core 5.4.0 (PlatformIO `framework-arduino-avr`) | downloaded by the build | Copyright (c) 2005 and later, the Arduino team and the authors named in its files | LGPL-2.1-or-later (the text is in [LICENSE.md](LICENSE.md)) |
| avr-libc 2.0.0 | part of the toolchain | the authors in [licenses/avr-libc.txt](licenses/avr-libc.txt) | modified BSD |
| libgcc (avr-gcc 7.3.0) | part of the toolchain | Free Software Foundation | GPL-3.0-or-later with the GCC Runtime Library Exception |

## The source of a released image

A release that carries the `.hex` also carries `mark1-faceplate-firmware-source.tar.gz`: this directory as it was
built, and the Arduino core files it was built with. To change one of the libraries and build the image again, edit it
there and run `./build.sh OUTPUT_DIRECTORY`; flashing your own image is described in
[the Mark 1 notes](../../docs/mark1.md). The chip is not locked: it takes any image written to it.

`build.sh` fetches the pinned tools (PlatformIO 6.2.0, the `atmelavr` platform 5.3.0 and what it names) from their
publishers.
