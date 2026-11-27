# AIY Voice Kit v2 on a Pi Zero 2 W (512 MB): the setup that worked

The first board brought up with thalovant-voice (2026-11-23). The satellite runs at about 210 MB with remote speech, leaving
about 170 MB free, and speaks, hears the hub's answers and lights the button LED.

This records that first ALSA setup. Since 2026-11-26 the same board runs PipeWire with echo cancellation and barge-in
on; those settings are not in this directory, and the points below about barge-in and `aiy_in`/`aiy_out` apply to the
ALSA setup only.

1. **Boot config** (`/boot/firmware/config.txt`): `gpu_mem=16`, the display driver off (it reserves 256 MiB of the 512),
   `dtoverlay=disable-bt`, `dtoverlay=cma,cma-size=16777216` (`cma-16` is not a valid parameter and silently gives 256 MiB),
   `arm_freq=1100` (1300 throttles at 80 C without a heatsink; 1300 at `over_voltage=3` hangs the board).
2. **The Bonnet's drivers**: `../install.sh`, then reboot.
3. **The installer**: `install.sh '<setup link>' --skip-models --no-start --lang en-US` (skips the 296 MB local recogniser and
   the local synthesiser that cannot fit), then `update-voice` (the bundled voice is older than the remote-speech settings).
4. **`voice.yaml`**: this directory's file. The installer refuses to overwrite a hand-written one: move it aside before the
   first run, and put it back without the installer's "Managed by" first line afterwards.
5. **Name the audio devices**: `aiy_in` and `aiy_out`, not `default`. The installer pulls in PipeWire's ALSA plugin, whose
   `99-pipewire-default.conf` makes `default` talk to a PipeWire that is not running ("Host is down").
6. **systemd drop-ins** (`~/.config/systemd/user/`):
   * `thalovant-voice.service.d/alsa-buffer.conf`: `Environment=PA_ALSA_PERIODSIZE=1024`. PortAudio on ALSA opens capture
     with a few milliseconds of buffer, and the wake word takes 18 ms between reads, so every read overflowed (about 4 a second).
   * `thalovant-voice-tts.service.d/remote-speech.conf`: `ExecStart=` then `ExecStart=/bin/sleep infinity`, so the installer's
     local synthesiser costs nothing.
7. **Audio quality** (measured, because "sounds weird" cannot be heard from a terminal):
   * **Sample-rate converter.** ALSA's built-in default is linear interpolation. Converting 22.05 kHz speech to the card's 48 kHz it
     leaves an alias image only **6.5 dB** below a 9 kHz tone (harsh, metallic "s" and "t"). `speexrate_medium` leaves **-118 dB**.
     `../install.sh` installs the plugin (two files out of `libasound2-plugins`, whose 50 dependencies are not wanted on 512 MB)
     and `asound-aiy-voicebonnet.conf` selects it for playback and capture.
   * **Whole sentences.** `speech.first_chunk_max_chars: 0`. The satellite otherwise cut a reply into pieces made one by one; the server
     pads each with 250 ms of silence and a fresh intonation, so "In Montreal it is 3 degrees | and cloudy, feels like minus 3; |
     high 12, low 0." had pauses of 340 and 250 ms mid-sentence. Cost: the first word is about a second later.
   * **Underruns: none** (30 s of a PortAudio callback at 22.05 kHz with the satellite running: 0 of 647 blocks; slowest callback 7 ms).
   * **Speed and pitch are right** (0.998 of the source's pitch through the speaker).
   * Not changed, because it was asked to stay at 10%: at a satellite level of 10% the speech is scaled digitally to a tenth, so the
     amplifier's hiss is relatively louder. The usual cure is a higher satellite level with the codec's speaker volume turned down.
8. **No echo cancellation**, so `wake.barge_in: false` or it wakes to its own voice; the microphone input boost is 4
   (`../aiy-bonnet-audio`), the speech threshold 250.

What this exposed for the installer: a board profile has to set the speech tier, skip the local models and synthesiser, name
the audio devices and the capture buffer, and turn barge-in off; see the platform plan.
