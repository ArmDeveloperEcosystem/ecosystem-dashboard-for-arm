#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
VERIFY="$SCRIPT_DIR/verify-installed-packages.sh"
installed_version=$(dpkg-query -W -f='${Version}' bash)

run_verify() {
  bash "$VERIFY" "$@"
}

run_verify "bash=$installed_version" coreutils

expect_failure() {
  local description="$1"
  shift
  if run_verify "$@"; then
    echo "$description unexpectedly passed" >&2
    exit 1
  fi
}

expect_failure "Missing package verification" \
  ecosystem-dashboard-package-that-does-not-exist
expect_failure "Version mismatch verification" \
  bash=0.invalid
expect_failure "Wildcard package verification" \
  'ba?h'
expect_failure "Option-like package verification" \
  '-bash'
expect_failure "Empty version verification" \
  'bash='
expect_failure "Empty verification"

echo "AGI installed-package verification tests passed"
