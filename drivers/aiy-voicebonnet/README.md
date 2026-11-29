# Google AIY Voice Bonnet (AIY Voice Kit v2) on Raspberry Pi OS 6.18

Google's Voice Bonnet was supported by a kernel fork that stopped at Linux 4.x. Stock Raspberry Pi OS (Trixie, 6.18)
has none of its three drivers. This directory makes it work on a stock kernel: `./install.sh` as root, then reboot.

What the bonnet is, and what was done about each part (found out on a real board, 2026-11-23):

| Chip | Address | Stock 6.18 kernel | Here |
| --- | --- | --- | --- |
| RT5645 codec (mics, speaker amp) | 0x1a | module not built | `rt5645.c` from the Raspberry Pi kernel tree (rpi-6.18.y), built out of tree |
| the card itself (machine driver) | n/a | none | `snd-aiy-voicebonnet.c`, Google's 2017 driver ported to the 6.18 ASoC API |
| KTD2026 RGB LED (the button) | 0x31 | driver not built | mainline `leds-ktd202x.c`, built out of tree; shows as `/sys/class/leds/rgb:status` |
| I/O microcontroller | 0x52 | none | **not driven.** Nothing here needs it; see below |

* **The bonnet carries its own device tree.** Its EEPROM makes the firmware load an overlay at boot (`/proc/device-tree/hat`
  says "AIY VoiceBonnet, Google, LLC"), so there is no overlay to enable and `dtoverlay=aiy-voicebonnet` would only collide
  with it. The overlay lacks the LED's colour channels; `aiy-voicebonnet-leds.dts` adds them, applied at boot by the
  `aiy-bonnet-leds` service.
* **`fw_devlink=permissive`** is needed on the kernel command line: the card's node says it depends on a GPIO of the
  I/O microcontroller (`mic-switch-gpios`), which the machine driver never uses and which has no driver, so Linux would hold
  the card back for ever.
* **The codec's mixer starts with every route off.** `aiy-bonnet-audio` turns on the microphone and speaker paths
  (found by reading the codec's power graph in `/sys/kernel/debug/asoc/` while a tone played).
* **The codec only does stereo.** Programs ask for mono at 16 kHz (a voice satellite) and want to share the card, so
  `asound-aiy-voicebonnet.conf` (installed to `/etc/alsa/conf.d/`) wraps it in `plug` (conversion) with `dmix` and `dsnoop`
  (sharing), and makes that the default device. Opening the card directly as mono 16 kHz gave near-silence.
* **The input boost starts at 0 dB** and the microphones are then deaf to anything but a speaker an inch away. Measured:
  boost 0 -> noise floor -89 dBFS, 4 -> -66 dBFS and about 30 dB more signal, 8 -> -57 dBFS with a saturating codec.
  `aiy-bonnet-audio` sets 4.
* **DKMS** rebuilds the modules on every kernel update. (The board had moved from 6.18.50 to 6.18.60 between two reboots.)

Verified: the speaker and the microphones (a 1 kHz tone played through the speaker is heard by the microphone, and
the satellite's `say` plays through it), the LED in red, green and blue (seen by eye), a reboot with nothing done by hand,
a person's voice waking the satellite and the button on GPIO 23. Not verified: the headphone jack, the I/O
microcontroller's other functions.

## Licence

This directory is under the GNU General Public License, version 2 ([LICENSE](LICENSE)), unlike the rest of the
repository (Apache-2.0).

| Files | From | Licence |
| --- | --- | --- |
| `rt5645.c`, `rt5645.h`, `rl6231.h` | [Raspberry Pi Linux](https://github.com/raspberrypi/linux), `rpi-6.18.y`, unchanged; Copyright Realtek Semiconductor Corp. | GPL-2.0-only |
| `leds-ktd202x.c` | the same branch, unchanged; Copyright 2023 André Apitzsch | GPL-2.0-or-later |
| `snd-aiy-voicebonnet.c` | [aiyprojects-raspbian](https://github.com/google/aiyprojects-raspbian), branch `aiyprojects`; Copyright 2017, Alex Van Damme and Dmitry Kovalev; ported to Linux 6.18 by Thalovant | GPL-2.0-only |
| everything else here | Thalovant | GPL-2.0-only |

No built module is distributed: `install.sh` builds them from these sources on the board.
