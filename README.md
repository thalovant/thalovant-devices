# thalovant-devices

The Pi add-ons of a Thalovant voice satellite, each one a small daemon:

| Device | What it does |
| --- | --- |
| **Mycroft Mark 1** faceplate | The eyes, the 32 by 8 mouth, the knob and the button: wake-word and turn animations, the time, notifications, weather, short replies, alarms and timers, the volume on the eyes, lip-sync, and the faceplate's own menu. |
| **Google AIY Voice Bonnet v2** (AIY Voice Kit v2) | The button and the RGB LED inside it: the turn, alarms, timers, notifications, the volume and failures. |
| **Google AIY Voice HAT** (the first kit) | The same signals on the button's one-colour LED, once `aiy.enabled: true` says it is there. |
| **A GPIO LED** | The same signals on one LED on a pin you name. |

The satellite ([thalovant-voice](https://github.com/thalovant/thalovant-voice)) knows nothing of these.
They meet at its state file and its local control port and nothing else, the same contract as
[thalovant-sj201](https://github.com/thalovant/thalovant-sj201) keeps for the Mark II:

```
 thalovant-voice  ── voice-state.json ──▶  thalovant-devices ──▶ faceplate / LED
   (the satellite) ◀── control port ──      (one daemon a device)  ◀── knob / button
```

On the control port the daemons press the big button (`/v1/action`, `/v1/listen`, `/v1/stop`, `/v1/alarms/stop`),
step the volume (`/v1/volume/step`) and report the microphone's mute (`/v1/mic`). The Mark 1 also reads the alarms and
timers (`GET /v1/alarms`) and asks for the weather without a sound (`/v1/ask`).

It replaces, on a device that runs thalovant-voice instead of OVOS,
[`ovos-PHAL-plugin-mk1`](https://github.com/OpenVoiceOS/ovos-PHAL-plugin-mk1),
[`ovos-phal-plugin-aiy-v2`](https://github.com/smartgic/ovos-phal-plugin-aiy-v2) and
[`ovos-phal-plugin-ww-led`](https://github.com/smartgic/ovos-phal-plugin-ww-led), which listen on OVOS's
message bus and so do nothing here. Their settings files are read as the starting point
([below](#coming-from-the-ovos-plugins)).

## Install

On a Pi (Raspberry Pi OS Bookworm or later, Python 3.9 or newer):

```bash
deploy/install.sh pi@mark1 --tag vX.Y.Z --enable mark1        # from a workstation with gh and ssh; vX.Y.Z: the latest release
deploy/install.sh pi@mark1 --check                              # versions, units, and what is wrong
```

or by hand: `sudo apt install ./thalovant-devices_X.Y.Z_all.deb && sudo systemctl enable --now thalovant-mark1`.
The units are installed but never enabled for you: a Pi does not know which add-on it carries.
`thalovant-mark1`, `thalovant-aiy` and `thalovant-led` are separate, so one failing never darkens another.

Settings are in `/etc/thalovant/devices.yaml` (installed with every default shown, commented).
`thalovant-devices check` says what is there and what is wrong, in words.

A Mark 1 also needs its Pi set up for the serial port and the sound card, and the satellite installed on
a Pi 3: [docs/mark1.md](docs/mark1.md).

## The Mark 1 faceplate

| The satellite is | Eyes | Mouth |
| --- | --- | --- |
| starting | spinning | dark |
| waiting for the wake word | brand blue, now and then a blink or a glance | dark; or the time, a smile, or the time, date and temperature in turn (`mouth.idle`) |
| hearing you (wake word heard) | cyan | a wavy line |
| thinking | violet, squinting | a dot going to and fro |
| speaking | brand blue, open | lips, following the voice's own timeline when the satellite publishes one |
| ringing an alarm or a timer | pulsing amber, as bright as by day | bells, then the time (a timer: bells and `0:00`), with its name read between |
| out of reach (hub down, satellite down) | amber (dim when the satellite is down) | an offline mark, or a warning triangle |
| holding unread notifications | blinking yellow | a small envelope |
| told a request failed | amber while the apology is said | a frown after it |
| running a timer | amber in its last ten seconds | the time left ([alarms and timers](docs/mark1.md#alarms-and-timers)) |
| playing music | | a note, and "artist - title" scrolling when a track starts |
| muted (the knob held, or `mark1 mute`) | solid red | zipped lips |
| **sound off** (volume muted, or turned to zero) | purple; with a signal waiting, its colour taking turns with purple | a crossed-out speaker (beside the offline mark when out of reach); with the microphone muted too: red eyes, zipped lips and the speaker |

Besides the states:

* **Time.** `mouth.idle: clock` keeps the time on the mouth (24 hour, or 12 hour with a small A or P,
  following the satellite's `location.clock`); `thalovant-devices mark1 time` shows it for a few seconds on demand.
  At night (22:00 to 06:00 by default) the eyes dim and an idle clock goes dark.
* **Messages.** A notification arriving scrolls once, when the assistant is free: it waits for a turn to end and
  never interrupts one. A card the hub's skills show is read the same way, except weather, which is drawn
  as an icon and the temperature until the card goes. Short replies ("It's 3:42 PM.", "Done.") scroll after
  they are spoken (`messages.replies: short | all | off`), except where a picture says it already: a ringing alarm,
  or an alarm or timer just set, snoozed or cancelled.
* **Alarms and timers.** Countdowns, the coming alarm and the ring are drawn on the mouth:
  [alarms and timers](docs/mark1.md#alarms-and-timers).
* **The volume.** Turning the knob steps the satellite's volume; the eyes show it as bars (0 to 11, "it goes to 11"),
  also when the app or a spoken "louder" changes it.
* **Sound off.** A speaker that is muted or at zero says so for as long as it is: [sound off](docs/mark1.md#sound-off).
* **The knob and button.** A press is the satellite's big button: it stops a ringing alarm, cuts a reply, or
  starts a turn. With [our firmware](firmware/mark1/README.md), holding it for three seconds mutes or unmutes the
  microphone, and for seven seconds opens the faceplate's own menu (the stock firmware opens the menu after two).
  In the menu, *reboot*, *shutdown*, *ssh* allow
  or block, and *demo* do what they say; *wifi* and *factory reset* run a command **you** name in the settings
  (`menu.wifi_command`, `menu.factory_reset_command`) and otherwise say so and do nothing. *Illum* (brightness) is kept
  across restarts (not when set at night: the faceplate is then showing the dimmed level, and a click there must not
  become the daytime brightness). `wifi_command` and `factory_reset_command` run as a transient systemd unit, so that
  they are not confined by this daemon's read-only filesystem. Each of these can be switched off.
* **When the faceplate resets** (a brown-out, a loose cable), it has forgotten everything. The daemon notices its
  boot banner and draws the scene again; a faceplate that stops answering for good can be reset through its reset
  line (`mark1.reset_gpio: 4`).

Tools, for a daemon that is running (they talk to it; nothing else may open the port):

```bash
sudo thalovant-devices mark1 text "Dinner is ready"
sudo thalovant-devices mark1 time 10
sudo thalovant-devices mark1 demo
sudo thalovant-devices mark1 mute toggle  # or on, off
sudo thalovant-devices mark1 status
sudo thalovant-devices mark1 probe        # with the daemon stopped: asks the faceplate itself what firmware it runs
```

What is on the wire, and what the firmware does that the notes say it does not: [docs/firmware-notes.md](docs/firmware-notes.md).
Our own faceplate firmware, with a faster line and effects it runs itself: [firmware/mark1](firmware/mark1/README.md).

## The AIY Voice Bonnet and the GPIO LED

```yaml
aiy:
  color: green          # while it hears you: a name, #rrggbb or [r, g, b]
  thinking_color: "#0046ff"
  speaking_color: "#00d2be"
  pulse: true           # false: steady through the whole turn
  wakeword_only: false  # true: lit only while it listens, not while it thinks or speaks
  button: action        # what a press asks of the satellite: action | listen | stop | none
led:
  gpio: 25              # BCM number. The LED is driven only when this is set.
```

The lamp is lit from the wake word to the end of the turn: steady while it hears you, a quick pulse while it thinks,
moving with the voice while it speaks, then a short fade. With `extras` (on by default) it also signals a ringing alarm,
a running timer, a waiting notification, a failed request, a new volume, a hub out of reach and the start-up. Holding the
button mutes the microphone. While the sound is off (volume muted or zero) the lamp that would be dark keeps a steady dim
light, purple on the Bonnet, and the other signals blink over it. The colours and timings:
[docs/aiy-and-led.md](docs/aiy-and-led.md).

## Coming from the OVOS plugins

| Plugin | Setting | Here |
| --- | --- | --- |
| `ovos-phal-plugin-aiy-v2` | `color`, `pulse`, `wakeword_only` | `aiy.color`, `aiy.pulse`, `aiy.wakeword_only` |
| | `button_event: mycroft.mic.listen` / `mycroft.stop` | `aiy.button: listen` / `stop` (the new default, `action`, is the satellite's big button) |
| `ovos-phal-plugin-ww-led` | `gpio_pin`, `pulse`, `wakeword_only` | `led.gpio`, `led.pulse`, `led.wakeword_only` |
| `ovos-PHAL-plugin-mk1` | `port`, `rate` (in `mycroft.conf`) | `mark1.port`, `mark1.rate` |

When `user:` is set in `devices.yaml` to the account that has those files, they are read and `devices.yaml` overrides them.
What is different, read from the plugins' code:

* **When the lamp is on.** Both plugins' READMEs say the LED is on from the wake word until the audio output ends. Their
  code turns it off at the end of *recording* (`record_end`), which comes before the assistant thinks or speaks, so in
  practice it was lit only while you were being heard. Here the lamp follows the README: on until the turn is over;
  `wakeword_only: true` gives the lit-only-while-hearing behaviour.
* **Faults not carried over.** `ovos-phal-plugin-ww-led` with `wakeword_only: true` never turned the LED off, and a pulsing LED
  started another thread at every wake word (`wakeword_only` does nothing in the AIY plugin). The AIY plugin built its
  colour with `eval` from a settings file. The Mark 1 plugin took a faceplate line to be an event if it merely
  *contained* `mycroft.stop`, which the faceplate's own echo of a notification's text could do.
* **New, on by default.** `extras`: the signals beyond the turn's light listed above (`extras: false` turns them
  off). A legacy `button_event` of `mycroft.mic.mute.toggle`
  becomes `button: none`; any other unknown event is dropped and the new default (`action`) is used.

## Setting up a board

[profiles/](profiles/README.md) lists what each board needs beyond a fresh Raspberry Pi OS (boot settings, audio,
services, mixer levels), and a tool that compares a board with its list or sets it up.

## Network

[tools/net-keeper](tools/net-keeper/README.md) keeps a board on a good Wi-Fi connection: a small timer that returns it to
its preferred network, and reconnects a 5 GHz link that has turned slow. It is installed by hand and is not part of
the package.

## Develop

```bash
python -m pip install pytest pyserial pyyaml gpiozero ovos-virtual-mark1
python -m pytest tests -q          # under a minute
make deb                           # needs debhelper, dh-python, pybuild-plugin-pyproject
```

The faceplate tests run against [ovos-virtual-mark1](https://github.com/OscillateLabsLLC/ovos-virtual-mark1), a
port of the Mark 1 firmware that draws the 32 by 8 matrix and the 24 eye pixels: the director is driven on a
clock the test moves, and the assertions are about LEDs (what the mouth shows after four seconds of speaking, whether the
clock redraws without flashing), not about strings. One test runs the whole path over a real pyserial `socket://`
connection and the control port over HTTP.

## What has been tried on real boards

On 2026-11-23 to 27, on Debian 13: a Mark 1 (Pi 3 B), an AIY Voice Kit v1 (Pi 4, Voice HAT) and an AIY Voice Kit v2
(Pi Zero 2 W, Voice Bonnet).

* **Mark 1:** the stock 1.4.0 firmware and ours up to 1.6.0, flashed on the board; the eyes, the mouth, the knob's
  volume and the knob hold; the faster line under load; recovery after the daemon was killed and after the faceplate
  was reset; countdowns, alarm and cancel pictures and a ringing timer (sent by the daemon and answered by the
  faceplate).
* **AIY v1:** the lamp (read back from its pin), the button and hold-to-mute (the pin pulled low from the Pi).
* **AIY v2:** the Bonnet's drivers, sound, the LED's colours (by eye), the button, hold-to-mute (the pin pulled low).

Not tried yet:

* How the faces and lamp patterns added since 0.9.0 look: nobody has confirmed them by eye.
* The failed-request signal (only a spoken request counts), a snoozed alarm and a ringing alarm with a name.
* `mark1.reset_gpio`, the register driver of Google's own image (`aiy.sysfs`), an LED of your own on `led.gpio`, and
  a Raspberry Pi 5.
* The stock firmware's real tolerance for lines sent back to back (`protocol.settle_seconds` is worked out, not
  measured). Our firmware answers each command instead.

Known limits: a satellite that has lost its list of alarms can make old ones look just set; the lamp ticks for a timer
only while it is the next thing due.
