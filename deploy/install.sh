#!/usr/bin/env bash
# Install thalovant-devices on a Pi from a workstation with ssh (and curl, for a release).
#
#   deploy/install.sh user@host --tag v0.1.0 --enable mark1          install a release, enable the Mark 1 faceplate
#   deploy/install.sh user@host --deb dist/thalovant-devices_0.1.0_all.deb --enable aiy,led
#   deploy/install.sh user@host --check                              what is installed, running, and wrong
#
# Installing is repeatable. It restarts only what is already running; --enable turns a device on. A settings file
# you have changed is kept (dpkg would otherwise stop to ask, with nobody to answer).
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

usage() { sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
case "${1:-}" in -h|--help) usage 0 ;; esac
[ $# -ge 2 ] || usage
TARGET="$1"; shift
case "$TARGET" in -*) echo "the target is user@host, not an option: $TARGET" >&2; exit 2 ;; esac
TAG=""; DEB=""; ENABLE=""; CHECK=0
while [ $# -gt 0 ]; do
  case "$1" in
    --tag)    TAG="${2:?--tag needs a version}"; shift 2 ;;
    --deb)    DEB="${2:?--deb needs a file}"; shift 2 ;;
    --enable) ENABLE="${2:?--enable needs mark1, aiy or led (comma separated)}"; shift 2 ;;
    --check)  CHECK=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

for device in ${ENABLE//,/ }; do
  case "$device" in mark1|aiy|led) ;; *) echo "no such device: $device (mark1, aiy, led)" >&2; exit 2 ;; esac
done

SSH=(ssh -o BatchMode=yes -- "$TARGET")

if [ "$CHECK" = 1 ]; then
  "${SSH[@]}" 'dpkg-query -W thalovant-devices 2>/dev/null || { echo "thalovant-devices is not installed"; exit 1; }
    for unit in mark1 aiy led; do printf "%-6s enabled=%-9s active=%s\n" "$unit" "$(systemctl is-enabled thalovant-$unit 2>&1)" "$(systemctl is-active thalovant-$unit 2>&1)"; done
    sudo thalovant-devices check'
  exit $?
fi

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
if [ -z "$DEB" ]; then
  [ -n "$TAG" ] || { echo "say which release (--tag vX.Y.Z) or which file (--deb path)" >&2; exit 2; }
  case "$TAG" in v[0-9]*) ;; *) echo "a release is named vX.Y.Z, not $TAG" >&2; exit 2 ;; esac
  case "$TAG" in *[!v0-9.]*) echo "a release is named vX.Y.Z, not $TAG" >&2; exit 2 ;; esac
  DEB="$WORK/thalovant-devices_${TAG#v}_all.deb"
  curl -fsSL --proto '=https' -o "$DEB" \
    "https://github.com/thalovant/thalovant-devices/releases/download/$TAG/thalovant-devices_${TAG#v}_all.deb" \
    || { echo "could not download release $TAG: see https://github.com/thalovant/thalovant-devices/releases" >&2; exit 1; }
fi
[ -f "$DEB" ] || { echo "no such file: $DEB" >&2; exit 2; }

# A directory of our own on the Pi, so that nobody else can swap the file between the copy and the install.
REMOTE_DIR="$("${SSH[@]}" 'mktemp -d')"
trap '"${SSH[@]}" "rm -rf $(printf %q "$REMOTE_DIR")" || true; rm -rf "$WORK"' EXIT
scp -q -- "$DEB" "$TARGET:$REMOTE_DIR/thalovant-devices.deb"
"${SSH[@]}" "sudo apt-get update -qq && sudo apt-get install -y --no-install-recommends python3-yaml python3-serial python3-gpiozero >/dev/null && { sudo apt-get install -y python3-lgpio >/dev/null 2>&1 || true; } && sudo apt-get install -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold $(printf %q "$REMOTE_DIR")/thalovant-devices.deb"
for device in ${ENABLE//,/ }; do
  "${SSH[@]}" "sudo systemctl enable --now thalovant-$device"
done
"${SSH[@]}" 'sudo thalovant-devices check || true'
