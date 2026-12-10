#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

RUNNER_USER="${RUNNER_USER:-github-runner}"
ADMIN_GROUP="${ADMIN_GROUP:-agi-runner-admins}"
INSTALL_DIR="${INSTALL_DIR:-/opt/actions-runner}"
SERVICE="${SERVICE:-github-actions-runner-agi.service}"
REPOSITORY_URL="${REPOSITORY_URL:-https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm}"
RUNNER_NAME="${RUNNER_NAME:-agi-cpu-shared}"
RUNNER_LABELS="${RUNNER_LABELS:-arm-agi-crb,ubuntu-26.04,neoverse-v3ae,agi-cpu-shared}"
TOKEN_FILE="${1:-}"
EXPECTED_TOKEN_FILE=/run/agi-runner-registration-token

if [ "$EUID" -ne 0 ]; then
  echo "Run as root." >&2
  exit 1
fi

# shellcheck source=/dev/null
source /etc/os-release
if [ "$ID" != ubuntu ] || [ "$VERSION_ID" != 26.04 ]; then
  echo "Expected Ubuntu 26.04; found ${PRETTY_NAME:-unknown}." >&2
  exit 1
fi
if [ "$(dpkg --print-architecture)" != arm64 ]; then
  echo "Expected the arm64 Debian architecture." >&2
  exit 1
fi
if [ "$(lscpu | sed -n 's/^Model name:[[:space:]]*//p')" != Neoverse-V3AE ]; then
  echo "Expected the Arm AGI Neoverse-V3AE CPU." >&2
  exit 1
fi

if [ "$TOKEN_FILE" != "$EXPECTED_TOKEN_FILE" ] || [ ! -s "$TOKEN_FILE" ] || [ ! -f "$TOKEN_FILE" ] \
  || [ -L "$TOKEN_FILE" ]; then
  echo "Usage: $0 $EXPECTED_TOKEN_FILE" >&2
  exit 1
fi
if [ "$(stat -c %u "$TOKEN_FILE")" -ne 0 ] \
  || [ "$(stat -c %a "$TOKEN_FILE")" -ne 600 ]; then
  echo "The registration-token file must be root-owned with mode 0600." >&2
  exit 1
fi

cleanup() {
  if [ -e "$TOKEN_FILE" ]; then
    shred --remove "$TOKEN_FILE" 2>/dev/null || rm -f "$TOKEN_FILE"
  fi
}
trap cleanup EXIT

if [ -e "$INSTALL_DIR/.runner" ]; then
  echo "A runner is already registered at $INSTALL_DIR." >&2
  exit 1
fi
if pgrep -u "$RUNNER_USER" >/dev/null 2>&1; then
  echo "The runner service account already has a live process; refusing token handoff." >&2
  exit 1
fi

# shellcheck disable=SC2016
runuser -u "$RUNNER_USER" -- bash -c '
  set -euo pipefail
  install_dir="$1"
  shift
  cd "$install_dir"
  ulimit -c 0
  token=
  IFS= read -r token || [ -n "$token" ]
  if [ "${#token}" -lt 20 ] || [[ "$token" =~ [[:space:]] ]]; then
    echo "Registration token is missing or malformed." >&2
    exit 1
  fi
  export ACTIONS_RUNNER_INPUT_TOKEN="$token"
  unset token
  exec ./config.sh "$@"
' bash "$INSTALL_DIR" \
  --unattended \
  --url "$REPOSITORY_URL" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --work _work \
  < "$TOKEN_FILE"

chown "$RUNNER_USER:$ADMIN_GROUP" \
  "$INSTALL_DIR/.runner" \
  "$INSTALL_DIR/.credentials" \
  "$INSTALL_DIR/.credentials_rsaparams"
chmod 0640 "$INSTALL_DIR/.runner"
chmod 0600 "$INSTALL_DIR/.credentials" "$INSTALL_DIR/.credentials_rsaparams"

systemctl enable --now "$SERVICE"
sleep 3

listener_count="$( (pgrep -u "$RUNNER_USER" -f "^$INSTALL_DIR/bin/Runner.Listener run$" || true) | wc -l)"
if [ "$listener_count" -ne 1 ]; then
  echo "Unexpected runner listener count: $listener_count" >&2
  systemctl --no-pager --full status "$SERVICE" || true
  exit 1
fi

systemctl --no-pager --full status "$SERVICE"
echo "runner_listener_count=$listener_count"
echo "registration_status=complete"
