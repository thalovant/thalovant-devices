# Mark 1 faceplate firmware: hold the knob to mute

`hold-to-mute.patch` changes the faceplate's Arduino firmware (1.4.2) into 1.4.3: holding the knob for three seconds
sends `mic.mute.toggle` to the Pi, and the faceplate's own menu opens after seven seconds instead of two.

The patched source is [OpenVoiceOS/mycroft-mark1-firmware](https://github.com/OpenVoiceOS/mycroft-mark1-firmware)
(Apache-2.0) at commit `8f4dd29`.

## Build

```bash
git clone https://github.com/OpenVoiceOS/mycroft-mark1-firmware && cd mycroft-mark1-firmware
git checkout 8f4dd29
git apply /path/to/thalovant-devices/firmware/mark1/hold-to-mute.patch
pip install platformio
pio run -e pro16MHzatmega328          # .pio/build/pro16MHzatmega328/firmware.hex
```

## Flash

Read [the Mark 1 notes](../../docs/mark1.md) first: back the chip up, and write the new image alone.
