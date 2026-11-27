# Board profiles

What each board needs beyond a fresh Raspberry Pi OS (Trixie), as one list per board, and a tool that compares a board
with its list or sets it up.

| Profile | Board | `check` | `apply` |
| --- | --- | --- | --- |
| [aiy-v1](aiy-v1/board.yaml) | AIY Voice Kit v1 (Voice HAT), Raspberry Pi 4 | matches the board it came from | not yet run on a new card |
| [aiy-v2](aiy-v2/board.yaml) | AIY Voice Kit v2 (Voice Bonnet), Pi Zero 2 W | matches the board it came from | not yet run on a new card |
| [mark1](mark1/board.yaml) | Mycroft Mark 1, Raspberry Pi 3 | matches the board it came from | not yet run on a new card |
| [mark2](mark2/README.md) | Mycroft Mark II | [by hand](mark2/README.md) | set up by thalovant-sj201 |

From a workstation with ssh, signed in on the board as the account the satellite runs as:

```bash
profiles/remote.sh you@board check aiy-v1               # reads only: what differs from the profile
profiles/remote.sh you@board apply aiy-v1 --dry-run     # what would be done
profiles/remote.sh you@board apply aiy-v1               # do it (sudo on the board must not ask for a password)
```

## A new card

1. Raspberry Pi OS Lite (64-bit), your account, ssh and Wi-Fi from the imager.
2. Install [thalovant-voice](https://github.com/thalovant/thalovant-voice) and pair the satellite.
3. Install thalovant-devices (`deploy/install.sh`), except on the AIY v2 until step 4 has built its drivers.
4. `profiles/remote.sh you@board apply <profile>`. It stops after the boot settings: reboot, and run it again.
5. By hand, because they are yours and not the hardware's: in `voice.yaml` the speech servers (`speech.asr: remote`,
   `asr_url`, `tts_url`, their protocols) and the wake word. On a Mark 1, the faceplate firmware
   ([firmware/mark1](../firmware/mark1/README.md)). If you want it, [net-keeper](../tools/net-keeper/README.md).

`apply` can be run again at any time: it changes what differs and restarts only what that touched. Every file it
replaces is first copied to `/var/lib/thalovant-devices/board-backups/<time>/` on the board. It does not undo.

## What a profile holds, and what it does not

It holds packages, boot settings, the echo canceller and other audio files, services, mixer levels, the PipeWire
volumes (the AIY v1's microphone needs +18 dB, which PipeWire keeps in its own state and a new card loses) and the
satellite settings that follow from the hardware.

It holds no identity or pairing, no server address, no wake word and no location.

**Values measured on one unit** (`voice.starting` in a profile: the speech threshold, the barge-in threshold, the
settle time after a reply) are written only where `voice.yaml` has none, and then the board measures its own.

## Calibration

`apply` ends with the satellite's room calibration
([thalovant-voice-tools](https://github.com/thalovant/thalovant-voice-tools) `calibrate --room-only`), which
`remote.sh` installs beside the satellite. The board plays a test sound and a sentence at the satellite's volume and
listens; nobody needs to be there. Run it alone with `remote.sh you@board calibrate <profile>`, or skip it with
`--no-calibrate`.

* **Version 0.1.11 or newer.** Older versions play at full strength whatever the volume is, so `apply` will not run them.
* **Only what is safe unattended is kept.** The settle time is taken as measured. The speech threshold and the barge-in
  threshold are raised only when the room's floor or the board's own sound shows the present value would misfire; they
  are never lowered, because nobody spoke.
* **Still set by hand:** the microphone's gain, the speaker's delay for the lamp and the lips
  (`speech_delay_ms`), and the wake word's threshold. The calibration does not measure the first two, and the third
  needs a person to say the word (`thalovant-voice-tools calibrate`, without `--room-only`).
