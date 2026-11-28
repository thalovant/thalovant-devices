#!/bin/sh
# Build the faceplate firmware in a container: build.sh OUTPUT_DIRECTORY (needs podman or docker).
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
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
    # The source of this image, to publish beside it: these files and the Arduino core they were built with (NOTICE.md).
    bundle=/tmp/bundle/mark1-faceplate-firmware-source
    core=/root/.platformio/packages/framework-arduino-avr
    mkdir -p $bundle/arduino-core/cores $bundle/arduino-core/variants
    tar --exclude=.pio -cf - . | tar -C $bundle -xf -
    cp -r $core/cores/arduino $bundle/arduino-core/cores/
    cp -r $core/variants/eightanaloginputs $bundle/arduino-core/variants/
    cp $core/package.json $bundle/arduino-core/
    tar -C /tmp/bundle --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf - mark1-faceplate-firmware-source \
        | gzip -n > /out/mark1-faceplate-firmware-source.tar.gz
    grep -E "^(RAM|Flash):|warning:" /out/build.log | head -30'
