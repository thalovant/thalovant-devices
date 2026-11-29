# Board profiles

What each board needs beyond a fresh Raspberry Pi OS (Trixie), as one list per board, and a tool that compares a board
with its list or sets it up.

| Profile | Board | `check` | `apply` |
| --- | --- | --- | --- |
| [aiy-v1](aiy-v1/board.yaml) | AIY Voice Kit v1 (Voice HAT), Raspberry Pi 4 | matches the board it came from | not yet run on a new card |
| [aiy-v2](aiy-v2/board.yaml) | AIY Voice Kit v2 (Voice Bonnet), Pi Zero 2 W | matches the board it came from | not yet run on a new card |
| [mark1](mark1/board.yaml) | Mycroft Mark 1, Raspberry Pi 3 | matches the board it came from | not yet run on a new card |
| [mark2](mark2/README.md) | Mycroft Mark II | no: [settings notes only](mark2/README.md) | not by this tool |

From a workstation with ssh, signed in on the board as the account the satellite runs as:

```bash
profiles/remote.sh you@board check aiy-v1               # reads only: what differs from the profile
profiles/remote.sh you@board apply aiy-v1 --dry-run     # what would be done
profiles/remote.sh you@board apply aiy-v1               # do it (sudo on the board must not ask for a password)
```

## A new card

1. Raspberry Pi OS Lite (64-bit), your account, ssh and Wi-Fi from the imager.
2. [Install Thalovant Voice](https://docs.thalovant.com/manage/install-thalovant-voice/) (thalovant-voice
   **0.12.67 or newer**) and pair the satellite.
   On the AIY v2 (512 MB) install it without the local models, as its
   [first setup](../drivers/aiy-voicebonnet/profile-zero2w-512mb/README.md) says (`--skip-models`).
3. In `voice.yaml`, set what is yours and not the hardware's: the speech servers, if speech is made elsewhere
   (`speech.asr: remote`, `asr_url`, `tts_url`, their protocols), and the wake word. Do this before step 5: the board's
   own synthesiser is switched off only when `tts_url` names another computer.
4. Install thalovant-devices (`deploy/install.sh`, see the [README](../README.md#install)), except on the AIY v2 until
   step 5 has built its drivers.
5. `profiles/remote.sh you@board apply <profile>`. It stops after the boot settings: reboot, and run it again.
6. On a Mark 1, the faceplate firmware ([firmware/mark1](../firmware/mark1/README.md)). If you want it,
   [net-keeper](../tools/net-keeper/README.md).

## What `apply` does and does not do

It can be run again at any time: it changes what differs and restarts only what that touched.

| Exit | Meaning |
| --- | --- |
| 0 | done |
| 2 | not (wholly) done, for example the satellite is not paired yet or is too old; the message says why |
| 3 | reboot the board, then run it again |

* **Kept copies.** Every file it replaces is first copied to `/var/lib/thalovant-devices/board-backups/<time>/` on the
  board. It does not undo.
* **`voice.yaml`** is changed only after the installed satellite's own loader has accepted the new file, and not at all on
  a satellite older than the profile needs. The comment block at its top stays; **other comments are lost** (the kept
  copy has them).
* **`/etc/thalovant/devices.yaml`** is replaced only while it says nothing of your own. Otherwise it is left as it is,
  and `apply` says what to add.
* **`config.txt`** lines in the way are commented out, not deleted; new ones go in one marked block.
* **The speaker's level** is not touched before the satellite is paired, nor where it is the satellite's volume
  (`audio.master_volume`).
* **PipeWire's volumes** are saved on the sound card. Right after a start `wpctl set-volume` can change the node alone,
  which nothing saves, so `apply` waits for the card, sets the level and reads it back from it; where it does not get
  there, it says so. (A level the card holds and the node never got is not something `apply` can see.)

## What a profile holds, and what it does not

It holds packages, boot settings, the echo canceller and other audio files, services, mixer levels, the PipeWire
volumes (the AIY v1's microphone needs +18 dB, which PipeWire keeps in its own state and a new card loses) and the
satellite settings that follow from the hardware.

It holds no identity or pairing, no server address, no wake word and no location.

**Values measured on one unit** (`voice.starting` in a profile: the speech threshold, the barge-in threshold, the
settle time after a reply) are written where `voice.yaml` has nothing, or once over the installer's untouched values.
A value you chose stays. After pairing again, the new `voice.yaml`'s installer values count as chosen; delete
`/var/lib/thalovant-devices/board-voice.json` on the board to have them set again.

## Calibration

The satellite does it itself (thalovant-voice **0.12.69 or newer**): on its first start, and when the microphone or
speaker changes, which setting a board up does, it plays a short test sound and a sentence at its own volume, by day,
and raises `wake.follow_up_settle_ms` and `wake.barge_in_threshold` where the room asks. It never goes under what
`voice.yaml` says, so the profile's starting values are the floor.

**Still set by hand:** the microphone's gain, the speech threshold, the speaker's delay for the lamp and the lips
(`speech_delay_ms`), and the wake word's threshold. `thalovant-voice calibrate` measures the two thresholds with a
person speaking.
