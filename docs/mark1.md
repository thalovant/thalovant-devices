# A Thalovant satellite on a Mycroft Mark 1

The Mark 1 is a Raspberry Pi 3 with an Arduino Pro Mini behind the faceplate (the 24 eye LEDs, the 32 by 8 mouth
matrix, the knob with its button) and a sound card on the Pi's header (a WM8731 codec, the `rpi-proto` overlay). The
Arduino is on the Pi's UART, `/dev/ttyAMA0`, at 9600 baud; its reset line is the Pi's GPIO 4.

This page gets the Pi ready, points at the satellite's own instructions, and says what is not yet known. The first
two steps follow the community recipe
([domcross/mycroft-mark1-latest-raspbian](https://github.com/domcross/mycroft-mark1-latest-raspbian)), adjusted to what
a Mark 1 on Raspberry Pi OS Trixie (Debian 13) runs with (2026-11-26).

The same settings, as a list a tool can check or apply: [profiles/mark1](../profiles/README.md). It also holds the
PipeWire echo canceller this page does not describe.

## 1. The OS

Raspberry Pi OS **Lite, 64-bit** (Bookworm or later). The satellite needs Python 3.11 or newer and an `onnxruntime`
wheel, and the 32-bit images are where those run out; a Pi 3 is a 64-bit CPU. Create the account, enable ssh and the Wi-Fi
in the imager.

## 2. The serial port and the sound card

In `/boot/firmware/config.txt` (`/boot/config.txt` before Bookworm):

```
dtparam=i2c_arm=on
dtparam=i2s=on
#dtparam=audio=on          # the Pi's own audio off (it would load snd_bcm2835)
enable_uart=1
dtoverlay=miniuart-bt      # the faceplate gets the full UART, Bluetooth the small one
dtoverlay=proto-codec      # the Mark 1's sound card (older images call it rpi-proto)
gpu_mem=16                 # a headless Pi 3: leaves more of its 1 GB
```

Take `console=serial0,115200` out of `cmdline.txt`, and `sudo systemctl mask --now serial-getty@ttyAMA0.service`, so
nothing else writes to the faceplate's port. Reboot. Then the codec's mixer (the card is `sndrpiproto`):

```bash
amixer -D hw:sndrpiproto sset 'Master' 79%        # the tested board's level (100 of 127)
amixer -D hw:sndrpiproto sset 'Master Playback ZC' on
amixer -D hw:sndrpiproto cset iface=MIXER,name='Mic Capture Switch' on
amixer -D hw:sndrpiproto sset 'Playback Deemphasis' on
amixer -D hw:sndrpiproto sset 'Input Mux' 'Mic'
amixer -D hw:sndrpiproto sset 'Output Mixer HiFi' on
amixer -D hw:sndrpiproto sset 'Store DC Offset' on
sudo alsactl store
```

## 3. The satellite

Install Thalovant Voice by its own instructions
([Install Thalovant Voice](https://docs.thalovant.com/manage/install-thalovant-voice/)) and pair it. On Linux it uses
`libportaudio2`. A Lite image has no PipeWire and the satellite then plays through ALSA by name; the microphone's
mute (below) needs PipeWire, which the board this was tried on also uses for echo cancellation. Then:

```bash
thalovant-voice microphones      # find the card's microphone
thalovant-voice speakers         # and its speaker
thalovant-voice say "Hello from the Mark 1."
thalovant-voice level
```

A Pi 3 has 1 GB. It keeps the wake word, the speech detector, the microphone and the speaker, and sends recognition and
speech to servers you name, over HTTPS (the satellite's remote speech):

```yaml
# voice.yaml
languages: [en-US]
audio:
  input: <the name from `microphones`>
  output: <the name from `speakers`>
speech:
  asr: remote
  asr_url: https://…/asr
  tts_url: https://…/tts
```

The volume knob needs nothing more: with no PipeWire sink the satellite's own level is the volume, and the faceplate's
knob steps it through `POST /v1/volume/step`.

### Lip-sync

The satellite can publish the sound it is playing, 20 ms at a time, as a mouth shape (the same seven Mycroft shapes the
faceplate draws) or, without phoneme timing, as loudness. In the second case the faceplate takes its shapes from the
words of the reply and its timing from that loudness (`mark1/visemes.py`; spelled for English). Without the file the
mouth only makes a generic talking movement.

**The folder of that file must be writable by its owner only** (`chmod 700 ~/.local/state/thalovant`): the satellite
silently writes nothing into a group-writable one, which is what a `002` umask creates.

If the mouth runs ahead of the sound, tell the satellite how long your speaker takes with
`THALOVANT_SPEECH_SYNC_DELAY_MS` beside the file's variable (measured on a Mark 1 through PipeWire: 260).

Give it a file to publish to:

```ini
# /etc/systemd/system/thalovant-voice.service.d/speech-sync.conf   (the satellite's unit)
[Service]
Environment=THALOVANT_SPEECH_SYNC_FILE=/var/lib/thalovant/state/thalovant/speech-sync.json
```

The mouth then follows the voice. Without it the mouth moves in a generic pattern while the satellite speaks
(`mark1.speech.mouth: flap`), or holds one shape (`static`). A local `thalovant-tts` started with
`THALOVANT_SPEECH_SYNC=1` adds phoneme timing; audio from a remote synthesiser is followed by its loudness.

## 4. The faceplate

```bash
sudo apt install ./thalovant-devices_X.Y.Z_all.deb     # the latest release
sudo thalovant-devices mark1 probe          # asks the Arduino itself: "faceplate answers: firmware .."
sudo systemctl enable --now thalovant-mark1
sudo thalovant-devices check
```

`probe` blinks the eyes cyan and scrolls HELLO. If the firmware is old or the board does not answer, see
[firmware-notes.md](firmware-notes.md); the firmware's flashing (`avrdude`, the GPIO programmer) is not done here.

## What the faceplate shows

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
| running a timer | amber in its last ten seconds | the time left ([alarms and timers](#alarms-and-timers)) |
| playing music | | a note, and "artist - title" scrolling when a track starts |
| being found from the dashboard ([find and the wake word test](#find-and-the-wake-word-test)) | white, blinking | `HERE` |
| in a wake word test | white; cyan for a try that would have woken it | `TEST`; a smile for such a try |
| telling that the dashboard turned the microphone on (where `config remote mic-unmute on` allows it) | white and red in turn, for five seconds | `MIC ON` |
| muted (the knob held, `mark1 mute`, or from the dashboard) | solid red | zipped lips |
| **microphone may be open** (a mute that is not seen to hold) | red and amber in turn | `MIC ON?` |
| **sound off** (volume muted, or turned to zero) | purple; with a signal waiting, its colour taking turns with purple | a crossed-out speaker (beside the offline mark when out of reach); with the microphone muted too: red eyes, zipped lips and the speaker |

**Simple Mode** is optional. Set `simple_mode: true` under `mark1` in
`/etc/thalovant/devices.yaml` and restart the Mark 1 daemon. After speech ends,
the faceplate scrolls the same answer even when it exceeds 24 characters.
The normal `messages.max_chars` limit, alarms and privacy choices still
apply. Set `messages.replies: "off"` to prevent scrolling answers in either
mode. The big button, volume and mute controls stay the same. To also use
spoken help and repeat commands, enable `speech.simple_mode` in Voice’s
`voice.yaml`.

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
  [alarms and timers](#alarms-and-timers).
* **The volume.** Turning the knob steps the satellite's volume; the eyes show it as bars (0 to 11, "it goes to 11"),
  also when the app or a spoken "louder" changes it.
* **Sound off.** A speaker that is muted or at zero says so for as long as it is: [sound off](#sound-off).
* **The knob and button.** A press is the satellite's big button: it stops a ringing alarm, cuts a reply, or
  starts a turn. With [our firmware](../firmware/mark1/README.md), holding it for three seconds mutes or unmutes the
  microphone, and for seven seconds opens the faceplate's own menu (the stock firmware opens the menu after two).
  In the menu, *reboot*, *shutdown*, *ssh* allow
  or block, and *demo* do what they say; *wifi* and *factory reset* run a command **you** name in the settings
  (`menu.wifi_command`, `menu.factory_reset_command`) and otherwise say so and do nothing. *Illum* (brightness) is kept
  across restarts (not when set at night: the faceplate is then showing the dimmed level, and a click there must not
  become the daytime brightness). `wifi_command` and `factory_reset_command` run as a transient systemd unit, so that
  they are not confined by this daemon's read-only filesystem. Each of these can be switched off.
  These menu choices act only when the faceplate is on a serial port of this computer (`/dev/serial*`, `ttyAMA*`,
  `ttyS*`, `ttyUSB*`, `ttyACM*`): over `socket://` or a pseudo-terminal they answer NOT ALLOWED. The faceplate is
  believed about them, so keep its serial port and the Pi's GPIO (the `dialout` and `gpio` groups) to accounts you
  would let reboot the Pi.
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

What is on the wire, and what the firmware does that the notes say it does not: [firmware notes](firmware-notes.md).
Our own faceplate firmware, with a faster line and effects it runs itself: [firmware/mark1](../firmware/mark1/README.md).

## Find and the wake word test

With thalovant-voice 0.13.5 or newer the dashboard can ask the speaker to show itself ("Find my speaker", ten
seconds) and can run a wake word test (a minute, during which the speaker only measures and acts on nothing said).
The face shows both, by day's brightness even at night, and nothing passing (the volume bars, a message, the
temperature question) comes between. A ringing alarm comes first. With the microphone muted, find keeps the zipped
lips and blinks the red eyes down to a dim red, twice a second, never dark; the face still counts as saying
"muted", so a three-second hold works as at rest. A knob press during find stops it and starts no turn.

The daemon says what the face can show in `/run/thalovant-mark1/shows.json`, once it has drawn on the faceplate.
Without that file, from an older daemon, the satellite tells the dashboard it has no light.

## Time, date and temperature

`mark1.mouth.idle: info` shows the time, the date (`THU 26`) and the temperature outside in turn. The temperature is
the hub's: from any weather card the satellite shows, and from a silent `what's the weather` put to it every
`info.weather_every_minutes` (30) while the room is quiet and outside the night hours. That question is a real turn
for the satellite: it keeps it in its history and the hub counts it (about 32 a day at the defaults); the faceplate
does not show it. A temperature older than three hours is not shown. At night the mouth stays dark unless
`night.clock` is on.

## Alarms and timers

* **A timer in its last ten minutes** (`mouth.timer_focus_minutes`) keeps the mouth: the time left, a bar along the
  bottom that shortens as it runs (when the satellite says how long the timer was), and a dot down the right edge for
  each other timer. It shows without the hub. A weather card gets ten seconds first and a message scrolls first,
  except in the timer's last minute, which nothing interrupts. While the microphone is muted the zipped lips give way
  to it in that last minute and whenever there is nothing to read.
* **A longer timer** takes turns with the idle face (and with the offline mark), every twenty seconds or so; from a
  hundred minutes on it reads in hours (`1h45`). At night it is glimpsed for five seconds in every thirty.
* **An alarm due within eighteen hours** (`mouth.alarm_ahead_hours`) takes a turn too, a bell and its time, and puts a
  dot in the corner of the clock. At night, on a dark face, one LED in the bottom corner says an alarm is set.
* **Setting, snoozing or cancelling** is confirmed with a picture once the conversation is over, in place of the
  scrolled reply: the alarm's time (two z's when snoozed; the weekday first when it is more than a day away), the new
  timer, or a bell or hourglass with a cross.
* **Ringing** is bells across the mouth, then the time (a timer: bells and `0:00`), with the alarm's name read between
  when it has one; the eyes pulse amber, bright even at night. A reminder is its words.

The daemon asks the satellite's control port for the list (`GET /v1/alarms`) around each conversation and every twenty
seconds. `mouth.timers` and `mouth.alarms` switch the two off.

## Sound off

While the satellite's volume is muted or 0 percent (the knob turned all the way down, "mute"; with
`audio.master_volume`, the speaker's own level at zero), the eyes are **purple** and the mouth shows a **crossed-out
speaker** in place of the idle face (the clock, the info pages, the smile). It is never made dark: at night it is
dimmed as everything else is. Nothing to set; it is read again after any restart.

* Turning the knob still shows the volume's bars for their moment, then the purple eyes stay.
* Hearing and thinking look as usual. An answer that is "spoken" to nobody moves no lips: the crossed-out speaker stays,
  and a short reply is still written once it is over (`messages.replies`).
* A ringing alarm comes first (it is heard whatever the volume says).
* **Other signals do not hide it:**
  * a waiting notification: the eyes blink yellow with **purple between** (not dark), and the mouth keeps the speaker;
  * the hub out of reach: amber eyes as ever, and the **offline mark with the speaker beside it** on the mouth;
  * when the mouth is busy with something else while the eyes are amber or yellow (a timer counting down, a timer's last
    seconds, a failure's frown, a message), the **eyes take turns**, the signal's colour and purple.
* Timers and alarm confirmations, scrolled messages, a weather card and a time asked for take the mouth as usual; the
  eyes are purple then, or take turns as above. At night an alarm that is set keeps its one LED in the mouth's corner.
* With the microphone muted too, the eyes are red (the microphone's) and the mouth shows both: shorter zipped lips and
  the crossed-out speaker.

It is the satellite's volume: muting a PipeWire sink by hand, without `audio.master_volume`, is not seen.

## Muting the microphone

`sudo thalovant-devices mark1 mute on|off|toggle` mutes the board's PipeWire capture nodes, with the satellite's
two-note sound (played when the mute is seen to take: also after a start of the board or of the satellite). While
muted the eyes are solid red (still blinking) and the mouth shows zipped lips; a knob press then
only stops what rings or talks.

[What the face says, and what holds across restarts](#what-the-face-says-and-what-holds-across-restarts) matters more
than the command:

### Muted from the dashboard

The dashboard can mute a satellite's microphone, never turn it on. With thalovant-voice 0.13.4 or newer the satellite
says so in its state file (`mic.remote`) and the face is the muted one: red eyes, zipped lips; a knob press starts no
turn. **Holding the knob for three seconds turns it on** (our firmware, 1.4.3 or newer; let go before seven seconds,
which opens the faceplate's menu), under the same rule as the board's own mute: only if the face already said muted
when you pressed. Otherwise the hold mutes the board's microphone as well, and the next one turns both on.
`sudo thalovant-devices mark1 mute off` turns both on whatever the face shows, and is the way with the stock firmware;
so does `thalovant-voice config mic on` for the dashboard's. `mark1 status` says `muted_from_dashboard`.

### What the face says, and what holds across restarts

* **The face says muted only while the microphone is read to be muted**: `pw-dump` shows both mute flags set (`mute`
  and `softMute`) on every capture node that can be heard. What `wpctl get-volume` shows is not enough: it is what the sound card
  holds, and a start of PipeWire or WirePlumber can leave the node itself open under it (`[MUTED]` shown, everything
  heard, and a second `wpctl set-mute` changes nothing). The daemon then writes the node directly.
* **Your choice is kept** (in `/var/lib/thalovant-devices`) across restarts of the daemon, of PipeWire, of WirePlumber
  and of the board, and enforced again each time: the daemon looks every two seconds while muted. **The microphone is
  not guaranteed to be closed in between.** After a restart a new node can be open until the next look, and the face
  can go on saying muted for that long, about two seconds on an idle board (longer on a loaded one). The mute is a
  PipeWire setting, not a switch that cuts the microphone.
* **Where the mute cannot be seen to hold, the face warns instead**: eyes red and amber in turn, `MIC ON?` on the mouth
  (a ringing alarm and a timer's last minute still come first), until it holds. That is so while PipeWire is still
  starting, while it is not running, and while nothing has recorded from the microphone since it started: such a node
  cannot be read until something records from it (usually the satellite). While the warning lasts and nothing changes,
  the daemon looks less often, every 8 seconds at most, and notices a change at its next look. A knob press starts no
  turn then either.
* **A second microphone that nothing uses** (a webcam's, say) cannot be read until something records from it. While
  nothing is linked to it, it is told the mute and does not keep the face from saying muted, as long as another
  microphone is read to be muted. Once something links to it, it is read at the next look (two seconds while the face
  says muted).
* **Holding the knob opens the microphone only if the face was already steady red when you pressed it** (for a second or
  more, and without a break while you held it). Otherwise it mutes: holding it on the warning never opens the
  microphone, even if the mute takes while the knob is down, and so does holding it while a ringing alarm has the face.
  `mark1 mute toggle` goes by the same rule, `mark1 mute off` takes the mute back whatever the face shows, and
  `mark1 status` says `muted` and `mic_may_be_open`.
* Only the capture nodes of sound cards and Bluetooth microphones are muted: every program that records through PipeWire
  then hears silence. A program that opens the ALSA device itself, past PipeWire, is not stopped.

**Holding the knob cannot do this with the stock firmware** (1.4.2 and older): it opens the faceplate's own menu
after two seconds and sends nothing. Ours does it: see below.

## Our firmware

[firmware/mark1](../firmware/mark1/README.md) holds the faceplate's firmware, 1.6.0; each release carries it as
`mark1-faceplate-firmware.hex`. Beside the knob hold, the daemon
uses it when it finds it (`thalovant-devices mark1 status` shows `firmware` and `fast_link`):

* **The faster line** (`mark1.fast_link`, on): 19200 baud with an answer for every command, instead of 9600 with a
  pause guessed after each. A command that gets no answer is sent again.
* **The faceplate runs its own movements:** a waiting notification (`eyes.flash`) and a ringing alarm (`eyes.pulse`).
* **The mouth dims at night** (`mark1.night.mouth_level`, 3 of 16).
* **The eyes brighten with the voice** while the assistant speaks (`mark1.eyes.speech_glow`, by day).
* With **1.6**: speaking draws lips that glide between shapes and open as far as the voice is loud
  (`mark1.mouth.lips`); changes of eye colour fade (`mark1.eyes.fade_ms`); messages scroll faster
  (`mark1.mouth.scroll_ms`); and if this program stops talking to it (it crashed, or the Pi hung), the face goes to
  sleep after `mark1.sleep_after` seconds; when the Pi is shut down, it falls asleep at once.

With older firmware the daemon behaves as before.

Flashing (done on a Pi 3, 2026-11-26): `avrdude` with `linuxgpio` support is needed (Debian's lacks it; 8.1 builds
with `-D HAVE_LINUXGPIO=ON`), programmer = reset GPIO22, SCK 27, MOSI 24, MISO 17, part `atmega328p`. Dump the
flash twice first and compare (`-U flash:r:…`). Stop `thalovant-mark1`, write the new hex **alone**
(`-U flash:w:firmware.hex:i`), release the reset pin (`pinctrl set 22 ip pn`) and ask `system.version`. Do not carry
any of the old image over: the stock firmware uses more than 30 KB, the top of flash is its tail and not a boot loader
(keeping it left the Arduino silent).

## A Pi 3's limits

* **Heat.** Without cooling a Pi 3 B reached 80 C within seconds of full load and slowed itself down; it is not worth
  overclocking in the Mark 1's case. Remote speech keeps the load low.
* **Not tried:** `mark1.reset_gpio: 4` (an Arduino reset pulse from the daemon).
* **Stock firmware:** how closely lines may follow each other was never measured. `protocol.settle_seconds` leaves the
  time for the Arduino's echo of the last line plus 20 %; if text or the clock ever arrives garbled, raise it (it is
  one function).
