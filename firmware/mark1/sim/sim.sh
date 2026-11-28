#!/bin/sh
# Run a script against a firmware build on a simulated chip:  sim.sh BUILD_DIRECTORY < script
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
set -eu
here=$(cd "$(dirname "$0")" && pwd)
build=$(cd "${1:?usage: sim.sh BUILD_DIRECTORY < script}" && pwd)
engine=$(command -v podman || command -v docker)
image=thalovant-mark1-sim
"$engine" image inspect "$image" >/dev/null 2>&1 || printf 'FROM docker.io/library/debian:trixie-slim\nRUN apt-get update -qq && apt-get install -y -qq gcc libc6-dev libsimavr-dev libelf-dev pkg-config >/dev/null\n' | "$engine" build -q -t "$image" - >/dev/null
exec "$engine" run --rm -i -v "$here":/sim:ro,z -v "$build":/build:ro,z "$image" sh -c \
    'gcc -O2 -o /tmp/faceplate_sim /sim/faceplate_sim.c $(pkg-config --cflags --libs simavr 2>/dev/null || echo -lsimavr) -lelf && exec /tmp/faceplate_sim /build/firmware.elf'
