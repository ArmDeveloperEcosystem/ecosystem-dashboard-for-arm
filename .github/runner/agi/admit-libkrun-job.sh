#!/usr/bin/env bash
set -Eeuo pipefail

CONFIG=${1:-/etc/agi-libkrun-admission.conf}

fail() {
  echo "AGI runner admission denied: $*" >&2
  exit 1
}

[[ -r "$CONFIG" ]] || fail "missing root-owned admission configuration"
# shellcheck source=/dev/null
source "$CONFIG"

[[ "${GITHUB_REPOSITORY:-}" == "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm" ]] || \
  fail "unexpected repository"
[[ "${GITHUB_WORKFLOW_REF:-}" == \
  "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-libkrun-pilot.yml@refs/heads/agi/runner-pilot" ]] || \
  fail "unexpected caller workflow or ref"
[[ "${GITHUB_REF:-}" == "refs/heads/agi/runner-pilot" ]] || fail "unexpected Git ref"
[[ "${GITHUB_SHA:-}" == "$EXPECTED_SHA" ]] || fail "workflow SHA is not the reviewed commit"
[[ "${GITHUB_EVENT_NAME:-}" == "push" ]] || fail "unexpected event"
[[ "${GITHUB_JOB:-}" == "test-libkrun" ]] || fail "unexpected job"
[[ "${GITHUB_ACTOR:-}" =~ ^(ranimandepudi|pareenaverma)$ ]] || fail "actor is not allowlisted"
[[ "${GITHUB_TRIGGERING_ACTOR:-}" =~ ^(ranimandepudi|pareenaverma)$ ]] || \
  fail "triggering actor is not allowlisted"
[[ "${RUNNER_NAME:-}" == "$EXPECTED_LABEL" ]] || fail "runner name does not match one-time label"
[[ "${RUNNER_OS:-}" == "Linux" ]] || fail "unexpected runner OS"
[[ "${RUNNER_ARCH:-}" == "ARM64" ]] || fail "unexpected runner architecture"
[[ -r "${GITHUB_EVENT_PATH:-}" ]] || fail "workflow event payload is unavailable"

python3 - "$GITHUB_EVENT_PATH" "$EXPECTED_LABEL" "$EXPECTED_SHA" <<'PY'
import json
import pathlib
import sys

payload = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
if payload.get("ref") != "refs/heads/agi/runner-pilot":
    raise SystemExit("AGI runner admission denied: push payload has an unexpected ref")
if payload.get("after") != sys.argv[3]:
    raise SystemExit("AGI runner admission denied: push payload SHA does not match reviewed SHA")
if sys.argv[2] != f"agi-libkrun-{sys.argv[3]}":
    raise SystemExit("AGI runner admission denied: runner label is not derived from reviewed SHA")
PY

echo "agi_runner_admission=approved"
