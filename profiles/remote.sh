#!/usr/bin/env bash
# Check a board against its profile, or set it up, from a workstation with ssh.
#
#   profiles/remote.sh user@host check aiy-v1
#   profiles/remote.sh user@host apply aiy-v1 [--dry-run] [--overclock] [--force]
#
# The satellite's account is the one you sign in as. Nothing is left on the board but what the profile puts there.
#
# SPDX-FileCopyrightText: 2026 Thalovant
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

usage() { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
case "${1:-}" in -h|--help) usage 0 ;; esac
[ $# -ge 3 ] || usage
TARGET="$1"; COMMAND="$2"; BOARD="$3"; shift 3
case "$TARGET" in -*) echo "the target is user@host, not an option: $TARGET" >&2; exit 2 ;; esac
case "$COMMAND" in check|apply) ;; *) usage ;; esac
case "$BOARD" in *[!a-z0-9-]*|""|-*) echo "not a profile name: $BOARD" >&2; exit 2 ;; esac
for option in "$@"; do
  case "$option" in --dry-run|--overclock|--force) ;; *) echo "unknown option: $option" >&2; usage ;; esac
done
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SSH=(ssh -o BatchMode=yes -- "$TARGET")

REMOTE_DIR="$("${SSH[@]}" 'mktemp -d')"
trap '"${SSH[@]}" "rm -rf $(printf %q "$REMOTE_DIR")" || true' EXIT
tar -C "$ROOT" --exclude=__pycache__ -czf - profiles drivers | "${SSH[@]}" "tar -C $(printf %q "$REMOTE_DIR") -xzf -"

RUN="python3 -u -B $(printf %q "$REMOTE_DIR/profiles/board.py") $COMMAND $BOARD --user \"\$(id -un)\""
[ "$COMMAND" = check ] || RUN="sudo $RUN"
for option in "$@"; do RUN="$RUN $(printf %q "$option")"; done
"${SSH[@]}" "$RUN"
