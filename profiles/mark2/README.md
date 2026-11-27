# Mycroft Mark II

The Mark II's board support is [thalovant-sj201](https://github.com/thalovant/thalovant-sj201): the kernel module, the
device-tree overlays, microphone tuning, the audio graph, the ring, the buttons and the fan. To rebuild one: Raspberry
Pi OS Lite (64-bit), sj201's `deploy/install.sh`, then thalovant-voice. There is no `board.py` profile for it, so that
two tools never write the same files.

Captured from the running board on 2026-11-27, for whoever rebuilds it.

## Satellite settings that follow from the hardware

```yaml
audio:
  backend: pipewire
  input: sj201_source.asr
  output: alsa_output.platform-soc_sound.pro-output-0
  master_volume: true          # the speaker's own level is the volume
wake:
  barge_in: true
  barge_in_threshold: 0.45     # measured on one unit: its own voice scored at most 0.006 on the wake model
  head_skip_below: 0.01        # less processor time on a Pi 4
```

## On that board only

These are not part of sj201 or of the satellite, and a new card loses them:

| What | Where |
| --- | --- |
| The satellite runs at a higher priority | `~/.config/systemd/user/thalovant-voice.service.d/10-nice.conf` (`Nice=-5`) |
| The satellite and the synthesiser have systemd watchdogs | `…/thalovant-voice.service.d/90-watchdog.conf` and the same under `thalovant-voice-tts` |
| Fan trip points | `/etc/systemd/system/sj201-fan-curve.service.d/10-cooler-trips.conf` |
| Clock settings in `/boot/firmware/config.txt` | `arm_freq=1800`, `over_voltage=4`, `gpu_freq=750`, `initial_turbo=60` |
| A trial of a second recogniser, which replaces the satellite's start command | `…/thalovant-voice.service.d/50-second-listener.conf` and `~/thalovant-second-listener` |
| Tuning left from the board's earlier OVOS install | `99-ovos` files under `/etc` and `~/.config`, and `ovos-*.service.d` |

The board also runs an older `sj201-init` package (0.1.8) with newer files copied over it, so a rebuild from a current
sj201 release will not be file for file what it runs today.
