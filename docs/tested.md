# What has been tried on real boards

On 2026-11-23 to 27, on Debian 13: a Mark 1 (Pi 3 B), an AIY Voice Kit v1 (Pi 4, Voice HAT) and an AIY Voice Kit v2
(Pi Zero 2 W, Voice Bonnet).

* **Mark 1:** the stock 1.4.0 firmware and ours up to 1.6.0, flashed on the board; the eyes, the mouth, the knob's
  volume and the knob hold; the faster line under load; recovery after the daemon was killed and after the faceplate
  was reset; countdowns, alarm and cancel pictures and a ringing timer (sent by the daemon and answered by the
  faceplate).
* **AIY v1:** the lamp (read back from its pin), the button and hold-to-mute (the pin pulled low from the Pi).
* **AIY v2:** the Bonnet's drivers, sound, the LED's colours (by eye), the button, hold-to-mute (the pin pulled low).

Not tried yet:

* On a board, the mute as it is from 0.13.2: reading the microphone back, writing the node directly, and the
  "may be open" lamp and face. It was run against PipeWire 1.4.2 and WirePlumber 0.5.8 in a virtual machine with
  virtual sound cards. How long a look takes on a Pi Zero 2 W has not been measured.
* How the faces and lamp patterns added since 0.9.0 look: nobody has confirmed them by eye.
* The failed-request signal (only a spoken request counts), a snoozed alarm and a ringing alarm with a name.
* `mark1.reset_gpio`, the register driver of Google's own image (`aiy.sysfs`), an LED of your own on `led.gpio`, and
  a Raspberry Pi 5.
* The stock firmware's real tolerance for lines sent back to back (`protocol.settle_seconds` is worked out, not
  measured). Our firmware answers each command instead.

Known limits: a satellite that has lost its list of alarms can make old ones look just set; the lamp ticks for a timer
only while it is the next thing due.
