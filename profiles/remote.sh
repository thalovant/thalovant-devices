#!/usr/bin/env bash
# Check a board against its profile, or set it up, from a workstation with ssh (and gh, for the calibration tool).
#
#   profiles/remote.sh user@host check aiy-v1
#   profiles/remote.sh user@host apply aiy-v1 [--dry-run] [--overclock] [--force] [--no-calibrate]
#   profiles/remote.sh user@host calibrate aiy-v1
#
# `apply` installs the latest thalovant-voice-tools beside the satellite and calibrates the room at the end.
# The satellite's account is the one you sign in as. Nothing is left on the board but what the profile puts there.
set -euo pipefail

usage() { sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
case "${1:-}" in -h|--help) usage 0 ;; esac
[ $# -ge 3 ] || usage
TARGET="$1"; COMMAND="$2"; BOARD="$3"; shift 3
case "$TARGET" in -*) echo "the target is user@host, not an option: $TARGET" >&2; exit 2 ;; esac
case "$COMMAND" in check|apply|calibrate) ;; *) usage ;; esac
case "$BOARD" in *[!a-z0-9-]*|""|-*) echo "not a profile name: $BOARD" >&2; exit 2 ;; esac
for option in "$@"; do
  case "$option" in --dry-run|--overclock|--force|--no-calibrate) ;; *) echo "unknown option: $option" >&2; usage ;; esac
done
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SSH=(ssh -o BatchMode=yes -- "$TARGET")

WORK="$(mktemp -d)"
REMOTE_DIR="$("${SSH[@]}" 'mktemp -d')"
trap '"${SSH[@]}" "rm -rf $(printf %q "$REMOTE_DIR")" || true; rm -rf "$WORK"' EXIT
tar -C "$ROOT" --exclude=__pycache__ -czf - profiles drivers | "${SSH[@]}" "tar -C $(printf %q "$REMOTE_DIR") -xzf -"

ARGS=()
if [ "$COMMAND" = apply ]; then
  case " $* " in
    *" --no-calibrate "*|*" --dry-run "*) ;;
    *)
      if gh release download --repo thalovant/thalovant-voice-tools --pattern '*.whl' --dir "$WORK" 2>/dev/null; then
        WHEEL="$(basename "$(ls "$WORK"/*.whl)")"
        scp -q -- "$WORK/$WHEEL" "$TARGET:$REMOTE_DIR/$WHEEL"
        "${SSH[@]}" "chmod 755 $(printf %q "$REMOTE_DIR")"     # the satellite's account installs it
        ARGS+=(--tools-wheel "$REMOTE_DIR/$WHEEL")
      else
        echo "could not download thalovant-voice-tools (gh): the room is calibrated only if the board has it" >&2
      fi ;;
  esac
fi

RUN="python3 -u -B $(printf %q "$REMOTE_DIR/profiles/board.py") $COMMAND $BOARD --user \"\$(id -un)\""
[ "$COMMAND" = check ] || RUN="sudo $RUN"
for option in "$@" ${ARGS[@]+"${ARGS[@]}"}; do RUN="$RUN $(printf %q "$option")"; done
"${SSH[@]}" "$RUN"
