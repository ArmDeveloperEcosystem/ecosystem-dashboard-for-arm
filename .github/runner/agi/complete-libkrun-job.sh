#!/usr/bin/env bash
set -euo pipefail

# Runs as the control account, before the ephemeral listener removes .runner.
# This records job completion, not a successful package result.
install_dir=/opt/actions-runner-libkrun
# BEGIN_JOB_COMPLETION_SIGNAL
admitted=$install_dir/.agi-admitted
completed=$install_dir/.agi-completed
[[ -f "$admitted" && ! -L "$admitted" && ! -e "$completed" && ! -L "$completed" ]] \
  || { echo "Missing or conflicting AGI job admission." >&2; exit 1; }
mv -T -- "$admitted" "$completed"
# END_JOB_COMPLETION_SIGNAL
