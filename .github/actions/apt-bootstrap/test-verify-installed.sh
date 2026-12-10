#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BOOTSTRAP="$SCRIPT_DIR/bootstrap.sh"
installed_version=$(dpkg-query -W -f='${Version}' bash)

run_bootstrap() {
  bash "$BOOTSTRAP" "$@"
}

run_bootstrap \
  --packages "bash=$installed_version" \
  --extra-packages "coreutils" \
  --verify-installed true

expect_failure() {
  local description="$1"
  shift
  if run_bootstrap "$@"; then
    echo "$description unexpectedly passed" >&2
    exit 1
  fi
}

expect_failure "Missing package verification" \
  --packages ecosystem-dashboard-package-that-does-not-exist \
  --verify-installed true
expect_failure "Version mismatch verification" \
  --packages bash=0.invalid \
  --verify-installed true
expect_failure "Wildcard package verification" \
  --packages 'ba?h' \
  --verify-installed true
expect_failure "Option-like package verification" \
  --packages '-bash' \
  --verify-installed true
expect_failure "Empty version verification" \
  --packages bash= \
  --verify-installed true
expect_failure "Empty verification" \
  --verify-installed true
expect_failure "Conflicting verification modes" \
  --packages bash \
  --verify-installed true \
  --update-only true
expect_failure "Invalid verification mode" \
  --packages bash \
  --verify-installed typo

echo "apt-bootstrap verify-installed tests passed"
