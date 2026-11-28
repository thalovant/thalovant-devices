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
| `ovos-phal-plugin-ww-led` | `gpio_pin`, `pulse`, `wakeword_only` | `led.gpio`, `led.pulse`, `led.wakeword_only` |
| `ovos-PHAL-plugin-mk1` | `port`, `rate` (in `mycroft.conf`) | `mark1.port`, `mark1.rate` |

When `user:` is set in `devices.yaml` to the account that has those files, they are read and `devices.yaml` overrides them.
From those files the faceplate's port is taken only when it is a device (`/dev/...`) or a plain `socket://host:port`
address; set anything else as `mark1.port` in `devices.yaml`.
What is different, read from the plugins' code:

* **When the lamp is on.** Both plugins' READMEs say the LED is on from the wake word until the audio output ends. Their
  code turns it off at the end of *recording* (`record_end`), which comes before the assistant thinks or speaks, so in
  practice it was lit only while you were being heard. Here the lamp follows the README: on until the turn is over;
  `wakeword_only: true` gives the lit-only-while-hearing behaviour.
* **New, on by default.** `extras`: the signals beyond the turn's light that [the lamps' page](aiy-and-led.md) lists
  (`extras: false` turns them off). A legacy `button_event` of `mycroft.mic.mute.toggle` becomes `button: none`; any
  other unknown event is dropped and the new default (`action`) is used.
