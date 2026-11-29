# Coming from the OVOS plugins

On a device that runs Thalovant Voice instead of OVOS, thalovant-devices does the work of
[`ovos-PHAL-plugin-mk1`](https://github.com/OpenVoiceOS/ovos-PHAL-plugin-mk1),
[`ovos-phal-plugin-aiy-v2`](https://github.com/smartgic/ovos-phal-plugin-aiy-v2) and
[`ovos-phal-plugin-ww-led`](https://github.com/smartgic/ovos-phal-plugin-ww-led), which listen on OVOS's message bus and
so do nothing there. Their settings files are read as the starting point.

| Plugin | Setting | Here |
| --- | --- | --- |
| `ovos-phal-plugin-aiy-v2` | `color`, `pulse`, `wakeword_only` | `aiy.color`, `aiy.pulse`, `aiy.wakeword_only` |
| | `button_event: mycroft.mic.listen` / `mycroft.stop` | `aiy.button: listen` / `stop` (the new default, `action`, is the satellite's big button) |
| `ovos-phal-plugin-ww-led` | `pulse`, `wakeword_only` | `led.pulse`, `led.wakeword_only` |
| | `gpio_pin` | not read: set `led.gpio` in `devices.yaml` |
| `ovos-PHAL-plugin-mk1` | `port`, `rate` (in `mycroft.conf` or `ovos.conf`) | `mark1.port`, `mark1.rate` ([limits](#what-those-files-may-choose)) |

When `user:` is set in `devices.yaml` to the account that has those files, they are read and `devices.yaml` overrides them.

## What those files may choose

The daemons run as root, and the files in the account's home are the account's to write. So:

* **The faceplate's port** is taken from them only when it is a serial port of this computer: `/dev/serial0`,
  `/dev/serial1`, `/dev/ttyAMA*`, `/dev/ttyS*`, `/dev/ttyUSB*`, `/dev/ttyACM*`, or a name under `/dev/serial/by-id/`
  or `/dev/serial/by-path/`. Anything else, such as a `socket://` address, goes in `devices.yaml` as `mark1.port`.
  `/etc/mycroft/mycroft.conf` may name any port while it and its folder belong to root and nobody else can write them.
* **An LED's pin** is not taken from them: set `led.gpio` in `devices.yaml`.
* A file that is not a regular file, or larger than 256 KiB, is not read.

Wherever the port comes from, the faceplate menu's reboot, shutdown, SSH, wifi and factory reset act only when the
port that was opened is one of the serial ports above.

## What is different

Read from the plugins' code:

* **When the lamp is on.** Both plugins' READMEs say the LED is on from the wake word until the audio output ends. Their
  code turns it off at the end of *recording* (`record_end`), which comes before the assistant thinks or speaks, so in
  practice it was lit only while you were being heard. Here the lamp follows the README: on until the turn is over;
  `wakeword_only: true` gives the lit-only-while-hearing behaviour.
* **New, on by default.** `extras`: the signals beyond the turn's light that [the lamps' page](aiy-and-led.md) lists
  (`extras: false` turns them off). A legacy `button_event` of `mycroft.mic.mute.toggle` becomes `button: none`; any
  other unknown event is dropped and the new default (`action`) is used.
