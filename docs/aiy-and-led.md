# The AIY Voice Bonnet and a GPIO LED

The settings most people change, in `/etc/thalovant/devices.yaml` (every one is listed there, commented):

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

Holding the button mutes the microphone, and holding it again unmutes it
([muting the microphone](#muting-the-microphone)).

## What each lamp shows

| The satellite is | Lamp |
| --- | --- |
| hearing you | steady and bright, from the moment of the wake word or the press (`color`); after a short white flash on the multicolor LED driver |
| thinking | a quick pulse, 0.9 s (blue on the Bonnet: `thinking_color`) |
| speaking | moving with the sound, bright on the loud parts, dim in the gaps (teal on the Bonnet: `speaking_color`); without the satellite's speech timeline a slow breath |
| waiting | off, after a 0.4 s fade |
| muted (the button held for 3 s, or from the dashboard) | solid, red on the Bonnet, until held again (an alarm still blinks) |
| the microphone may be open: a mute that is not seen to hold | two quick flashes a second, orange on the Bonnet (one flash a second with Google's own driver, `aiy.sysfs`; an alarm still blinks) |
| silent: the volume is muted or at zero | a steady dim light, purple on the Bonnet, for as long as that lasts; other signals blink over it ([sound off](#sound-off)) |
| ringing an alarm or a timer (`extras`) | blinking, red on the Bonnet |
| out of reach: the hub is down, or the satellite is (`extras`) | two short blinks every eight seconds, amber on the Bonnet (one flash with Google's own driver, `aiy.sysfs`) |
| holding an unread notification (`extras`) | blinking, 0.6 s lit and 0.6 s dark, yellow on the Bonnet |
| starting (`extras`) | a slow dim breath, blue on the Bonnet |
| told a spoken request failed (`extras`) | three quick blinks, red on the Bonnet |
| changing the volume (`extras`) | for a moment as bright as the volume is loud, white on the Bonnet |
| running a timer (`extras`) | a short dim blink every five seconds, every second in the last ten, blue on the Bonnet |

The starting, offline, notification and timer signals and the sound-off light are dimmed at night (`night_start`,
`night_end`, `night_brightness`: 22:00 to 06:00 at 0.35; a signal that is already faint keeps enough light to be seen,
and 0 turns these off at night, except the sound-off light, which like a mute and its warning is never made dark). A waiting notification keeps the lamp from a running timer until the timer's last ten seconds, and
the lamp ticks for a timer only while it is the next thing due (an alarm or a reminder due first has the satellite
name that instead).

The white flash at the wake word, and a turn's colours flowing into each other, are for a Bonnet on the kernel's own
LED driver (`/sys/class/leds/…/multi_intensity`); on Google's image (`aiy.sysfs`) the chip changes at once.

To move with the sound the satellite must describe its speech: give its unit
`Environment=THALOVANT_SPEECH_SYNC_FILE=%h/.local/state/thalovant/speech-sync.json`, keep that folder writable by its
owner only (`chmod 700`), and set `THALOVANT_SPEECH_SYNC_DELAY_MS` to your speaker's delay (measured through
PipeWire: about 120 on a Pi 4 with the Voice HAT, 270 on a Zero 2 W with the Bonnet).

Every pattern starts when its state does, so the lamp is at full brightness the moment something changes, and brightness
is gamma-corrected so that a breath looks even. `pulse: false` keeps the lamp steady for the whole turn, with no fade.

`wakeword_only: true` lights the lamp only while the satellite is *hearing* you, not while it thinks or speaks.
(That is what the OVOS plugins did in practice, because they turned the lamp off at the end of recording; their READMEs, and
this daemon's default, say on until the turn ends.) `extras: false` leaves only the turn's light and the two mutes'
(the microphone's, its warning included, and the sound's).

## Finding the speaker, and the wake word test

With thalovant-voice 0.13.5 or newer the dashboard can ask a speaker to show itself ("Find my speaker", ten
seconds) and can run a wake word test (a minute, during which the speaker only measures and acts on nothing said).
The state file says so (`find`, `wake_try`), and the lamp shows it:

| Asked for | One-colour lamp (AIY v1, a plain LED) | The Bonnet's RGB lamp |
| --- | --- | --- |
| find | four flashes of 0.1 s, half a second dark, again | white blinking, every 0.4 s |
| a wake word test | a slow low breath | the same breath in white |
| a try that would have woken it | full for 0.6 s | cyan for 0.6 s |
| find, with the microphone muted | the muted light, dipping to a quarter twice a second | the same, in red |

* A ringing alarm comes first, then the muted microphone's lights, then find, then the test, then everything else.
  Because somebody asked, `extras: false` and night dimming do not apply, and no passing signal draws over them.
* A muted lamp that is being found never goes dark and still counts as "muted" on show: a three-second hold works as
  it does at rest.
* The lamp times them itself, from the first time it sees them and never longer than the satellite says, so a
  satellite that stops in the middle leaves nothing running.
* A press during find stops it (the satellite sees to that) and starts no turn.
* With Google's own driver (`aiy.sysfs`) the chip makes the test's breath itself, and it dips to dark.
* The daemon says what its lamp can show in `/run/thalovant-aiy/shows.json` (`/run/thalovant-led/` for a plain LED).
  Without that file, from an older daemon, the satellite tells the dashboard it has no light.

## The microphone turned on from the dashboard

Where somebody at the speaker allowed it (`thalovant-voice config remote mic-unmute on`, thalovant-voice 0.13.6 or
newer), the dashboard can turn on again a microphone it muted. The speaker chimes first, and the lamp says so for
five seconds: long flashes with a short dark between them (white and red in turn on the Bonnet), before anything but
a ringing alarm and the mute's own lights. It is never done over the board's mute: while the button's mute is wanted,
`shows.json` says `"mute": true` and the satellite refuses. The daemon writes that file again every five seconds, and
without a fresh one the satellite does not open the microphone. While the chime plays, a press stops it, and a hold
mutes the board's microphone rather than turning anything on.

## Muting the microphone

Holding the button for `mute_hold_seconds` (3) mutes the board's PipeWire capture nodes: every program that records
through PipeWire then hears silence (one that opens the ALSA device itself is not stopped). It needs PipeWire.

* **Solid means the microphone was read to be muted**: both mute flags set, as `pw-dump` shows them, on every capture
  node that can be heard. What `wpctl get-volume` shows is not enough: a start of PipeWire or WirePlumber can leave the node open under a
  `[MUTED]` sound card, where `wpctl set-mute` again changes nothing. The daemon then writes the node directly.
* **Your choice is kept** across restarts of the daemon, of PipeWire, of WirePlumber and of the board, and enforced
  again each time: the daemon looks every two seconds while muted. **In between, the microphone is not guaranteed to be
  closed**: after a restart a new node can be open, under a lamp still solid, until the next look (about two seconds on
  an idle board, longer on a loaded one). It is a PipeWire setting, not a switch that cuts the microphone.
* **Two quick flashes mean the microphone may be open** though you muted it: PipeWire is still starting or is not
  running, the node did not take the mute, or nothing has recorded from it since it started (such a node cannot be
  read until something records from it, usually the satellite). While they last and nothing changes, the daemon looks
  less often, every 8 seconds at most, and notices a change at its next look. A press starts no turn then either.
* **A second microphone that nothing uses** (a webcam's, say) cannot be read until something records from it. While
  nothing is linked to it, it is told the mute and does not keep the lamp from being solid, as long as another
  microphone is read to be muted. Once something links to it, it is read at the next look (two seconds while the lamp
  is solid).
* **A hold unmutes only if the lamp was already solid when you pressed the button** (for a second or more, and without a
  break while you held it). Otherwise it mutes: holding it on the flashes never opens the microphone, even if the mute
  takes while the button is down. The same goes while a ringing alarm has the lamp, and for an alarm that begins after the hold and before the microphone
  is open: nobody can see it is muted then.
  The two microphone lights are never dark, whatever `brightness` says: at least a faint glow.
* **The satellite is told** when a mute is seen to take, at a start of the board or of the satellite too: it plays its
  two notes then (`sounds: mute_sound` in its settings), and does not measure its room on a silent microphone. Where
  it does not answer, it is sent again every ten seconds, six times in all.

### Muted from the dashboard

The dashboard can mute a satellite's microphone, never turn it on. That mute is the satellite's own (it hears silence;
the board's capture nodes are not touched) and is said in its state file (`mic.remote`, thalovant-voice 0.13.4 or newer;
an older one says nothing, and the lamp shows nothing).

* The lamp is the muted one, solid, red on the Bonnet. A press starts no turn.
* **One hold of three seconds turns the microphone on**, under the same rule as the board's own mute: only if the lamp
  was already solid when you pressed (for a second or more, and without a break while you held it). Otherwise the hold
  mutes the board's microphone as well, and the next one turns both on.
* With both mutes standing, one such hold turns both on. A hold that began before the dashboard's mute was shown turns
  on only the board's own; the lamp stays solid.
* The satellite is asked once, there and then, about the mute the lamp showed (one made from the dashboard since is
  another, and stays). If it does not answer, the lamp is solid again within about twelve seconds: hold again, or run `thalovant-voice config mic on` on the computer. A start of the daemon, of the satellite or of the board
  never turns it on.
* A plain LED (`led`), and an AIY button with `mute_hold_seconds: 0` or `button: none`, show it and cannot lift it:
  `thalovant-voice config mic on`.

## Sound off

The sound is off when the satellite's state file says its volume is muted, or 0 percent: a knob or a key turned all the
way down, "mute", or, where the speaker's own level is the volume (`audio.master_volume`), that level at zero. The lamp
then shows, wherever it would be dark, a steady light at 40 % of full as the eye sees it (13 % of the LED's power),
purple on the Bonnet; the muted microphone's is the full light.

* It is also what shows while an answer is "spoken": nobody hears it, so there is no speaking breath. Hearing and
  thinking look as usual.
* A ringing alarm comes first (it is heard whatever the volume says), then the muted microphone, whose light is the only
  one there is.
* **The other signals blink over it, and it fills their gaps**, so it is there however long they last: a waiting
  notification, a running timer's ticks, the hub out of reach and a failed request keep their own colour and rhythm,
  with the sound-off light where the lamp would be dark between two blinks (purple between yellow, blue, amber or red
  on the Bonnet). On a one-colour LED a blink over the glow is at least twice as bright as the glow as the eye sees it
  (4.6 times the power): by day 80 % (a timer's tick and the offline blink are brighter than usual: at their own
  brightness the tick, 45 %, would be lost in the 40 % glow), at night 50 % over a 25 % glow. With
  `night_brightness: 0` the offline, notification and timer blinks stay off at night, and the light is steady.
  On Google's own driver (`aiy.sysfs`) the daemon times these blinks itself, the chip's patterns being unable to blink
  one colour over another: the hub-out-of-reach blink is then the double one, not the chip's single flash.
* The starting breath and the moment that shows a new volume have the lamp to themselves.
* It needs no setting, and is read again after any restart. A satellite that does not report its volume, or is not
  running, shows nothing of it.
* It is the satellite's volume. Muting a sink the satellite does not treat as its volume (a `wpctl set-mute` by hand,
  without `audio.master_volume`) is not seen.

## The Bonnet (`aiy`)

**On Raspberry Pi OS the Bonnet needs its drivers first**: the stock 6.18 kernel has none of them (the audio codec, the card, the LED
driver). `drivers/aiy-voicebonnet/install.sh` adds them with DKMS; see that directory's README. After it, the LED is a standard
Linux multicolor LED (`/sys/class/leds/rgb:status`), which the daemon uses (`aiy.multicolor`); the older register-file
interface of Google's own image (`aiy.sysfs`) is still understood.

The RGB LED in the button is a KTD2026. On Google's own image its kernel driver exposes
`/sys/class/leds/ktd202x:led1/device/registers`, and `thalovant-devices` writes the same register lines the `aiy` Python
package does (`tflash`, `pwm1`, `trise`, `tfall` for a pattern, `ledN` and `chN_enable` for the three colours), so the
`aiy` package, which is unmaintained and needs `RPi.GPIO`, is not needed. A pattern is set once; the chip does the
breathing, so the lamp stays smooth however busy the Pi is.

The button is on GPIO 23, pulled up, pressed to ground (as `aiy.board.Board` has it). A press asks the satellite
(`button: action` is its big button: stops a ringing alarm, cuts a reply, else starts a turn) and lights the lamp at
once, without waiting for the satellite to say it is listening.

A Voice HAT (the first kit) has no RGB driver and its button LED is a plain LED on GPIO 25. Nothing can tell that pin
from any other, so it is only driven when you say so: `aiy.enabled: "true"` in `devices.yaml`, then
`sudo systemctl enable --now thalovant-aiy`. Its button is on GPIO 23 as well.

## A plain LED (`led`)

`led.gpio` is the BCM pin number; the LED is driven by software PWM through gpiozero.
`active_high: false` for an LED wired to the supply. Nothing is driven until `gpio` is set.

## Permissions

The daemons run as root: a GPIO line, a sysfs file and the satellite's `0600` control file are all
root's to reach. The units are hardened (read-only filesystem, no new privileges); see
`debian/thalovant-devices.thalovant-aiy.service`.
