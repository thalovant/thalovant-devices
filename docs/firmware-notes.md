# The Mark 1 firmware, as it is

What `thalovant-devices` relies on, and where it differs from the protocol notes
(`protocols.txt` in the firmware repository and in `ovos-PHAL-plugin-mk1`). Written from the firmware source
([OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware), v1.4.2) and checked
against its port, [ovos-virtual-mark1](https://github.com/OscillateLabsLLC/ovos-virtual-mark1). The daemon has since run
against a real Mark 1 (stock 1.4.0, then ours), but the points below were not each checked on it.

This is about the **stock** firmware. Ours ([firmware/mark1](../firmware/mark1/README.md)) adds commands and a
faster line, and the daemon falls back to what follows with anything older.

## Where the notes are wrong

* **`eyes.spin=0` does not spin for ever.** `eyes.spin=N` is a *timed* spin: after N milliseconds it ends and
  leaves the eyes **dark**, so `spin=0` is a flicker and a black ring. Spinning until something else is shown is
  `eyes.spin` with no argument. (`protocol.eyes_spin`.)
* **The version command is `system.version`**, not `version`. The reply is `Mycroft Mark 1 v1.4.2` (the boot banner
  adds ` - Connected`).
* **Every line sent is echoed** as `Command: <line>`. A reader that looks for `mycroft.stop` *inside* a line sees a button press
  whenever somebody's notification says `mycroft.stop`. Lines are matched whole here, and echoes are never events.
* **`eyes.level` makes the firmware print two lines**, `update` and the number, every time brightness changes (ours too). The
  number alone is not an event; one that is not ours is somebody turning the brightness in the menu, and is kept.

## Things the firmware does that matter

* A line is a command. Text must never carry a newline: `protocol.sanitize_text` keeps only what the mouth's
  font (ASCII 32 to 95, lower case drawn as capitals) can draw and folds accents (é becomes E).
* The Arduino's serial buffer is 64 bytes, and it spends about (length + 11) bytes of its own time on a line (the
  echo). Lines stay under 60 characters and `protocol.settle_seconds` waits for it. A picture wider than 16 LEDs goes as
  two or more lines side by side (`cP=0`, no `$` continuation), which also means the mouth never goes blank between two pictures.
* `mouth.text=` scrolls one LED every 150 ms and **never stops**: text that fits (32 LEDs or fewer) is centred and stays
  for ever, longer text loops. The daemon measures it (`protocol.text_width`, from the firmware's glyph widths) and
  resets the mouth when it has been read.
* `mouth.viseme=` is ignored while text or a picture is showing; the daemon shows `mouth.talk` first.
* While anything is on the mouth the boot spin of the eyes is cancelled; a firmware that has just started is spinning.
* `eyes.volume=` clears itself after three seconds; the daemon clears it sooner with `eyes.reset`.
* While the eyes are squinting or looking, any other eye animation first undoes that (`widen`, `unlook`), which the
  director relies on and does not fight.
* The menu (hold the knob two seconds) blocks the mouth until it closes; its choices arrive as `unit.reboot`,
  `unit.shutdown`, `unit.setwifi`, `unit.enable-ssh`, `unit.disable-ssh`, `unit.factory-reset`, `mycroft.mark1.demo`.
