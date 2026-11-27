# thalovant-devices

The Pi add-ons of a Thalovant voice satellite, each one a small daemon:

| Device | What it does |
| --- | --- |
| **Mycroft Mark 1** faceplate | The eyes, the 32 by 8 mouth, the knob and the button: wake-word and turn animations, the time, notifications, weather, short replies, an alarm's label, the volume on the eyes, lip-sync, and the faceplate's own menu. |
| **Google AIY Voice Bonnet v2** | The RGB LED in the button (and the button): lit from the wake word to the end of the turn. |
| **A GPIO LED** | One LED on a pin, lit while the assistant is listening. |

The satellite ([thalovant-voice](https://github.com/thalovant/thalovant-voice)) knows nothing of these.
They meet at its state file and its local control port and nothing else, the same contract as
[thalovant-sj201](https://github.com/thalovant/thalovant-sj201) keeps for the Mark II:

```
 thalovant-voice  ── voice-state.json ──▶  thalovant-devices ──▶ faceplate / LED
   (the satellite) ◀── POST /v1/action ──   (one daemon a device)  ◀── knob / button
                       POST /v1/volume/step
```

It replaces, on a device that runs thalovant-voice instead of OVOS,
[`ovos-PHAL-plugin-mk1`](https://github.com/OpenVoiceOS/ovos-PHAL-plugin-mk1),
[`ovos-phal-plugin-aiy-v2`](https://github.com/smartgic/ovos-phal-plugin-aiy-v2) and
[`ovos-phal-plugin-ww-led`](https://github.com/smartgic/ovos-phal-plugin-ww-led), which listen on OVOS's
message bus and so do nothing here. Their settings files are read as the starting point
([below](#coming-from-the-ovos-plugins)).

## Install

On a Pi (Raspberry Pi OS Bookworm or later, Python 3.9 or newer):

```bash
deploy/install.sh pi@mark1 --tag v0.1.0 --enable mark1        # from a workstation with gh and ssh
deploy/install.sh pi@mark1 --check                              # versions, units, and what is wrong
```

or by hand: `sudo apt install ./thalovant-devices_0.1.0_all.deb && sudo systemctl enable --now thalovant-mark1`.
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
| waiting for the wake word | brand blue, now and then a blink or a glance | dark, or the time (`mouth.idle: clock`) |
| hearing you (wake word heard) | cyan | a wavy line |
| thinking | violet, squinting | a dot going to and fro |
| speaking | brand blue, open | lips, following the voice's own timeline when the satellite publishes one |
| ringing an alarm or a timer | pulsing amber, as bright as by day | bells, then the time (a timer: bells and `0:00`), with its name read between |
| out of reach (hub down, satellite down) | amber (dim when the satellite is down) | an offline mark, or a warning triangle |
| holding unread notifications | blinking yellow | a small envelope |
| told a request failed | amber while the apology is said | a frown after it |
| running a timer | amber in its last ten seconds | the time left ([alarms and timers](docs/mark1.md#alarms-and-timers)) |
| playing music | | a note, and "artist - title" scrolling when a track starts |

Besides the states:

* **Time.** `mouth.idle: clock` keeps the time on the mouth (24 hour, or 12 hour with a small A or P,
  following the satellite's `location.clock`); `thalovant-devices mark1 time` shows it for a few seconds on demand.
  At night (22:00 to 06:00 by default) the eyes dim and an idle clock goes dark.
* **Messages.** A notification arriving scrolls once, when the assistant is free: it waits for a turn to end and
  never interrupts one. A card the hub's skills show is read the same way, except weather, which is drawn
  as an icon and the temperature until the card goes. Short replies ("It's 3:42 PM.", "Done.") scroll after
  they are spoken (`messages.replies: short | all | off`).
* **The volume.** Turning the knob steps the satellite's volume; the eyes show it as bars (0 to 11, "it goes to 11"),
  also when the app or a spoken "louder" changes it.
* **The knob and button.** A press is the satellite's big button: it stops a ringing alarm, cuts a reply, or
  starts a turn. Holding it for two seconds opens the faceplate's own menu: *reboot*, *shutdown*, *ssh* allow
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

The lamp is lit from the wake word to the end of the turn: steady while it hears you, a quick pulse while it thinks, a
slow breath while it speaks, then a short fade. With `extras` (on by default) an alarm blinks it red,
a hub out of reach flashes it amber now and then, and a waiting notification makes it blink (yellow on the Bonnet).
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
* **New, on by default.** `extras`: an alarm blinks the lamp, a hub out of reach flashes it now and then, an unread
  notification makes it blink (`extras: false` turns all three off). A legacy `button_event` of `mycroft.mic.mute.toggle`
  becomes `button: none`; any other unknown event is dropped and the new default (`action`) is used.

## Network

[tools/net-keeper](tools/net-keeper/README.md) keeps a board on a good Wi-Fi connection: a small timer that returns it to
its preferred network, and reconnects a 5 GHz link that has turned slow. It is installed by hand and is not part of
the package.

## Develop

```bash
python -m pip install pytest pyserial pyyaml gpiozero ovos-virtual-mark1
python -m pytest tests -q          # about 20 s
make deb                           # needs debhelper, dh-python, pybuild-plugin-pyproject
```

The faceplate tests run against [ovos-virtual-mark1](https://github.com/OscillateLabsLLC/ovos-virtual-mark1), a
port of the Mark 1 firmware that draws the 32 by 8 matrix and the 24 eye pixels: the director is driven on a
clock the test moves, and the assertions are about LEDs (what the mouth shows after four seconds of speaking, whether the
clock redraws without flashing), not about strings. One test runs the whole path over a real pyserial `socket://`
connection and the control port over HTTP.

## What has not been seen on a device

Everything above is tested against the firmware's port and a stand-in for the satellite, on Debian Bookworm
(Python 3.11) and on this workstation. No Mark 1, AIY Bonnet or LED was attached. Specifically open:

* With the stock firmware, the pacing between faceplate lines is worked out from the baud rate and the echo, not measured
  on the Arduino. Our firmware answers each command instead.
* The sound card (`rpi-proto`) and the satellite's speed on a Pi 3 are the owner's to confirm: [docs/mark1.md](docs/mark1.md).
* The Bonnet's LED is written exactly as `aiy.leds` writes it (the register lines are tested against its formulas), not seen lighting.
* `mark1.reset_gpio` pulls the Arduino's reset low for 100 ms on the line avrdude uses; unproven on hardware.
* Firmware: written for v1.4.2. Flashing is still `ovos-PHAL-plugin-mk1`'s / avrdude's job; this does not flash.
