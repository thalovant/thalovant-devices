# Licences, part by part

Thalovant's own work is under the [Apache License 2.0](LICENSE). Some parts of this repository come from other
projects, or have to follow their licence. Where a file carries its own licence notice, that notice applies to it.

| Part | From | Licence |
| --- | --- | --- |
| Everything not listed below: the daemons, tests, board profiles, tools, packaging and documentation | Thalovant | [Apache-2.0](LICENSE) |
| `src/thalovant_devices/aiy/ktd202x.py` | register conversions and pattern limits adapted from [aiyprojects-raspbian](https://github.com/google/aiyprojects-raspbian) `src/aiy/leds.py`, Copyright 2018 Google Inc. | Apache-2.0 |
| `FONT_WIDTHS` in `src/thalovant_devices/mark1/protocol.py` | the widths of the HT1632 library's 5x4 font, Copyright (c) 2011 Gaurav Manek | [MIT](firmware/mark1/lib/HT1632/LICENSE) |
| `drivers/aiy-voicebonnet/rt5645.c`, `rt5645.h`, `rl6231.h` | [Raspberry Pi Linux](https://github.com/raspberrypi/linux), branch `rpi-6.18.y`, unchanged; Copyright Realtek | [GPL-2.0-only](drivers/aiy-voicebonnet/LICENSE) |
| `drivers/aiy-voicebonnet/leds-ktd202x.c` | the same branch, unchanged; Copyright 2023 André Apitzsch | [GPL-2.0-or-later](drivers/aiy-voicebonnet/LICENSE) |
| `drivers/aiy-voicebonnet/snd-aiy-voicebonnet.c` | Google's driver in aiyprojects-raspbian (branch `aiyprojects`), Copyright 2017, Alex Van Damme and Dmitry Kovalev; ported to Linux 6.18 by Thalovant | [GPL-2.0-only](drivers/aiy-voicebonnet/LICENSE) |
| The rest of `drivers/aiy-voicebonnet/`: build files, device tree overlay, scripts, ALSA settings, notes | Thalovant | [GPL-2.0-only](drivers/aiy-voicebonnet/LICENSE), so that the drivers and what builds and installs them are under one licence |
| `firmware/mark1/` | [OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware) at `8f4dd29`, Copyright 2017 Mycroft AI, Inc.; changed by Thalovant | [Apache-2.0](firmware/mark1/LICENSE.md); `sim/` and `build.sh` are Thalovant's, Apache-2.0 |
| `firmware/mark1/lib/` and the built firmware | Adafruit NeoPixel, ClickEncoder, HT1632, TimerOne, the Arduino AVR core and avr-libc | [firmware/mark1/NOTICE.md](firmware/mark1/NOTICE.md) |

## What is used and not shipped

Nothing of these is in this repository or in the package; they are installed beside it.

| Dependency | Used for | Licence |
| --- | --- | --- |
| PyYAML | settings | MIT |
| pyserial | the Mark 1's serial port | BSD-3-Clause |
| gpiozero | buttons and GPIO LEDs | BSD-3-Clause |
| [ovos-virtual-mark1](https://github.com/OscillateLabsLLC/ovos-virtual-mark1) | tests only | Apache-2.0 |
| pytest | tests only | MIT |

`drivers/aiy-voicebonnet/install.sh` downloads the ALSA rate converter plugins from the board's own package
repository.

## Names

The Apache License grants no right to use the Thalovant name or logo. Mycroft, Google, AIY, Raspberry Pi and the other
product names used here belong to their owners and say only what this works with.
