<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/thalovant/.github/main/profile/assets/thalovant-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/thalovant/.github/main/profile/assets/thalovant-logo-light.png">
    <img src="https://raw.githubusercontent.com/thalovant/.github/main/profile/assets/thalovant-logo-light.png" alt="Thalovant" width="320">
  </picture>
</p>

# thalovant-devices

[![CI](https://github.com/thalovant/thalovant-devices/actions/workflows/ci.yml/badge.svg)](https://github.com/thalovant/thalovant-devices/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/thalovant/thalovant-devices)](https://github.com/thalovant/thalovant-devices/releases/latest) [![Licence](https://img.shields.io/badge/licence-Apache--2.0-5c6bc0)](#licence) [![Docs](https://img.shields.io/badge/docs-docs.thalovant.com-5c6bc0)](https://docs.thalovant.com/)

Faceplate, lights and buttons for a Raspberry Pi that runs
[Thalovant Voice](https://docs.thalovant.com/manage/install-thalovant-voice/), the room client that listens and speaks.
Each device has its own small daemon. It reads the satellite's state file and calls its local control port, and that is
all that joins the two:

```text
 Thalovant Voice ── voice-state.json ──▶  thalovant-devices ──▶ faceplate / LED
 (the satellite) ◀── control port ──      (one daemon a device)  ◀── knob / button
```

## Supported hardware

| Hardware | What it does | Service | Tried on |
| --- | --- | --- | --- |
| **Mycroft Mark 1** faceplate | eyes, 32 by 8 mouth, knob and button: the turn, time, weather, short replies, alarms and timers, lip-sync | `thalovant-mark1` | Raspberry Pi 3 B |
| **Google AIY Voice Kit v2** (Voice Bonnet) | the button and its RGB LED. Needs [the drivers](drivers/aiy-voicebonnet/README.md) | `thalovant-aiy` | Raspberry Pi Zero 2 W |
| **Google AIY Voice Kit v1** (Voice HAT) | the button and its one-colour LED | `thalovant-aiy`, with `aiy.enabled: "true"` | Raspberry Pi 4 |
| **One LED on a GPIO pin** | the same signals on a pin you name (`led.gpio`) | `thalovant-led` | not yet tried on a board |

The boards were tried on Debian 13 (Raspberry Pi OS Trixie). What was checked on them, what was not, and the known
limits: [docs/tested.md](docs/tested.md).

## Install

You need Raspberry Pi OS Bookworm or later, and Thalovant Voice
[installed and paired](https://docs.thalovant.com/manage/install-thalovant-voice/) on the same Pi. A Mark 1 also needs
its serial port and sound card set up first ([Mark 1 setup](docs/mark1.md)), and an AIY Voice Kit v2 its
[drivers](drivers/aiy-voicebonnet/README.md).

On the Pi, download the latest [release](https://github.com/thalovant/thalovant-devices/releases/latest) and install it:

```bash
tag=$(curl -fsSL -o /dev/null -w '%{url_effective}' https://github.com/thalovant/thalovant-devices/releases/latest)
tag=${tag##*/}
curl -fLO "https://github.com/thalovant/thalovant-devices/releases/download/$tag/thalovant-devices_${tag#v}_all.deb"
sudo apt update
sudo apt install "./thalovant-devices_${tag#v}_all.deb"
```

Then turn on what this Pi has, and only that (a Pi does not know which add-on it carries):

```bash
sudo systemctl enable --now thalovant-mark1    # or thalovant-aiy, or thalovant-led
sudo thalovant-devices check                   # what is there, and what is wrong, in words
```

Settings are in `/etc/thalovant/devices.yaml`, which lists every default, commented.

From another computer, a clone of this repository can do the same over ssh (the account on the Pi needs `sudo` without a
password): `deploy/install.sh user@host --tag vX.Y.Z --enable mark1`.

[Board profiles](profiles/README.md) list what the AIY kits and the Mark 1 need beyond a fresh Raspberry Pi OS (boot
settings, audio, services, mixer levels), with a tool that compares a board with its list or sets it up. Setting up a
new card with it has not been tried yet.

## Documentation

| Page | About |
| --- | --- |
| [Mark 1](docs/mark1.md) | setting up the Pi, what the faceplate shows, the knob, our firmware |
| [AIY kits and GPIO LED](docs/aiy-and-led.md) | what each light shows, settings |
| [Faceplate firmware](firmware/mark1/README.md) | the changes, building, flashing |
| [Firmware notes](docs/firmware-notes.md) | the serial protocol of the stock firmware |
| [Coming from the OVOS plugins](docs/coming-from-ovos.md) | which settings carry over |
| [Network keeper](tools/net-keeper/README.md) | an optional tool, installed by hand, that keeps a board on a good Wi-Fi connection |

The satellite itself is documented at [docs.thalovant.com](https://docs.thalovant.com/):
[Install Thalovant Voice](https://docs.thalovant.com/manage/install-thalovant-voice/).

## Develop

```bash
python -m pip install pytest pyserial pyyaml gpiozero ovos-virtual-mark1
python -m pytest tests -q
make deb                        # on Debian: the packages below
```

`make deb` needs `build-essential`, `debhelper`, `dh-python`, `pybuild-plugin-pyproject`, `python3-all` and
`python3-setuptools`.

The faceplate tests need Python 3.10 or newer: they run against
[ovos-virtual-mark1](https://github.com/OscillateLabsLLC/ovos-virtual-mark1), a port of the Mark 1 firmware, and assert
what the LEDs show.

## Help and security

* **A bug or a question about this software:** [open an issue](https://github.com/thalovant/thalovant-devices/issues),
  with the board, the version (`thalovant-devices check`) and the journal of the service. Remove setup links, tokens,
  addresses and anything personal first: the issue is public.
* **Thalovant Voice or your account:** [get support](https://docs.thalovant.com/account/get-support/).
* **A security problem:** not in an issue. See [SECURITY.md](SECURITY.md).

## Licence

Thalovant's code is under the [Apache License 2.0](LICENSE). Two parts keep other licences:

* [`drivers/aiy-voicebonnet`](drivers/aiy-voicebonnet/README.md), the Linux kernel drivers: GPL-2.0.
* [`firmware/mark1`](firmware/mark1/NOTICE.md), the Mark 1 faceplate firmware, based on Mycroft AI's: Apache-2.0, with
  libraries under LGPL, MIT, BSD and Creative Commons Attribution licences.

Every part and where it comes from: [THIRD-PARTY.md](THIRD-PARTY.md).

The licence does not cover the Thalovant name or logo. Mycroft, Google, AIY and Raspberry Pi are names of their owners;
Thalovant is not affiliated with or endorsed by them.
