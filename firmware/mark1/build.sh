#!/bin/sh
# Build the faceplate firmware in a container: build.sh OUTPUT_DIRECTORY (needs podman or docker).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=${1:?usage: build.sh OUTPUT_DIRECTORY}
mkdir -p "$out" "${PIO_CACHE:-$HOME/.cache/thalovant-mark1-pio}"
engine=$(command -v podman || command -v docker)
"$engine" run --rm -v "$here":/src:ro,z -v "$(cd "$out" && pwd)":/out:z \
    -v "${PIO_CACHE:-$HOME/.cache/thalovant-mark1-pio}":/root/.platformio:z docker.io/library/python:3.12-slim sh -c '
    set -e
    pip install -q --root-user-action=ignore --disable-pip-version-check platformio==6.2.0
    mkdir /work && cd /src && tar --exclude=.pio -cf - . | tar -C /work -xf - && cd /work
    pio run -e pro16MHzatmega328 > /out/build.log 2>&1 || { grep -i error /out/build.log | head -30; exit 1; }
    cp .pio/build/pro16MHzatmega328/firmware.hex .pio/build/pro16MHzatmega328/firmware.elf /out/
    # where the heap begins and ends, for the memory check of the simulator tests
    /root/.platformio/packages/toolchain-atmelavr/bin/avr-nm /out/firmware.elf | grep -E " (__brkval|__heap_start)$" > /out/symbols.txt
    grep -E "^(RAM|Flash):|warning:" /out/build.log | head -30'
