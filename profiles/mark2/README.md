# Mycroft Mark II

This repository does not set a Mark II up: its audio board, ring, buttons and fan need board support that is not part of
it, and there is no `board.py` profile for it. What follows are the satellite settings that follow from the hardware,
as read from one running board on 2026-11-27 (they assume the board support's PipeWire node names).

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
