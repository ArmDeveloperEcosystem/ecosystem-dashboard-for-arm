#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
STAGER="$SCRIPT_DIR/stage-libkrun-registration-token.py"
LEASE_ID=${1:-}

if [[ "$#" -ne 1 || ! "$LEASE_ID" =~ ^[A-Za-z0-9_-]{16,64}$ ]]; then
  echo "Usage: $0 <random-lease-id>" >&2
  exit 2
fi
if [[ $(id -u) -eq 0 ]]; then
  echo "Registration token leasing must use a non-root account." >&2
  exit 1
fi

umask 077
LEASE_FILE="/dev/shm/agi-libkrun-lease-$(id -u)-$LEASE_ID"
ACK_FILE="$LEASE_FILE.promoted"

# Invoked by the EXIT trap.
# shellcheck disable=SC2317,SC2329
cleanup() {
  local original_status=$? cleanup_status=0
  rm -f -- "$ACK_FILE" || cleanup_status=1
  if ! python3 "$STAGER" \
    --cleanup-lease --missing-ok --lease-file "$LEASE_FILE" \
    >/dev/null 2>&1; then
    cleanup_status=1
  fi
  trap - EXIT
  if ((original_status != 0)); then
    exit "$original_status"
  fi
  exit "$cleanup_status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

TOKEN_STAGE=$(python3 "$STAGER" --lease-file "$LEASE_FILE")
[[ "$TOKEN_STAGE" =~ \
  ^/dev/shm/agi-libkrun-[0-9]+-[A-Za-z0-9_-]+/registration-token$ ]]
printf '%s\n' "$TOKEN_STAGE"

for ((attempt = 0; attempt < 180; attempt += 1)); do
  if [[ -e "$ACK_FILE" || -L "$ACK_FILE" ]]; then
    test -f "$ACK_FILE" && test ! -L "$ACK_FILE"
    test "$(stat -c '%u:%a' "$ACK_FILE")" = "$(id -u):600"
    test "$(cat "$ACK_FILE")" = promoted
    exit 0
  fi
  sleep 1
done

echo "Token promotion was not acknowledged within 180 seconds." >&2
exit 1
