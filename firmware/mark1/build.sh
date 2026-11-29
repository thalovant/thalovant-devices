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
    core=/root/.platformio/packages/framework-arduino-avr
    # In the source archive of a release the Arduino core is here, in arduino-core/, and is the one built, changes and
    # all. It is put into a copy of the tools that lasts as long as this container: the shared cache is not touched.
    if [ -d arduino-core ]; then
        pio pkg install -e pro16MHzatmega328 > /out/tools.log 2>&1 || { tail -20 /out/tools.log; exit 1; }
        cp -a /root/.platformio /tmp/platformio
        export PLATFORMIO_CORE_DIR=/tmp/platformio
        core=$PLATFORMIO_CORE_DIR/packages/framework-arduino-avr
        for part in cores/arduino variants/eightanaloginputs; do
            mv "$core/$part" "$core/$part.fetched"
            cp -r "arduino-core/$part" "$core/$part"
        done
        echo "building with the Arduino core in arduino-core/"
    fi
    pio run -e pro16MHzatmega328 > /out/build.log 2>&1 || { grep -i error /out/build.log | head -30; exit 1; }
    cp .pio/build/pro16MHzatmega328/firmware.hex .pio/build/pro16MHzatmega328/firmware.elf /out/
    # where the heap begins and ends, for the memory check of the simulator tests
    ${PLATFORMIO_CORE_DIR:-/root/.platformio}/packages/toolchain-atmelavr/bin/avr-nm /out/firmware.elf | grep -E " (__brkval|__heap_start)$" > /out/symbols.txt
    # The source of this image, to publish beside it: these files and the Arduino core they were built with (NOTICE.md).
    bundle=/tmp/bundle/mark1-faceplate-firmware-source
    mkdir -p $bundle/arduino-core/cores/arduino $bundle/arduino-core/variants/eightanaloginputs
    tar --exclude=.pio --exclude=./arduino-core -cf - . | tar -C $bundle -xf -
    cp -r $core/cores/arduino/. $bundle/arduino-core/cores/arduino/
    cp -r $core/variants/eightanaloginputs/. $bundle/arduino-core/variants/eightanaloginputs/
    cp $core/package.json $bundle/arduino-core/
    tar -C /tmp/bundle --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf - mark1-faceplate-firmware-source \
        | gzip -n > /out/mark1-faceplate-firmware-source.tar.gz
    grep -E "^(RAM|Flash):|warning:" /out/build.log | head -30'
