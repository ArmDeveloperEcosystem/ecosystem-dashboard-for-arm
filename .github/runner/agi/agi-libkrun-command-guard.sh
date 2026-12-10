#!/usr/bin/env bash
set -Eeuo pipefail

SANDBOX=/usr/local/libexec/agi-libkrun-sandbox-exec

if [[ $# -lt 2 || "$1" != "$SANDBOX" ]]; then
  echo "Usage: $0 $SANDBOX /absolute/command [arguments...]" >&2
  exit 125
fi
if ! { true >&3; } 2>/dev/null; then
  echo "The trusted GitHub command stream is unavailable on file descriptor 3." >&2
  exit 125
fi

read -r command_token < /proc/sys/kernel/random/uuid
command_token="agi-${command_token//-/}"
if [[ ! "$command_token" =~ ^agi-[a-f0-9]{32}$ ]]; then
  echo "Unable to generate a safe GitHub workflow-command guard token." >&2
  exit 125
fi

commands_stopped=false
resume_commands() {
  local rc=$?
  trap - EXIT HUP INT TERM
  if [[ "$commands_stopped" == true ]]; then
    printf '::%s::\n' "$command_token" >&3
  fi
  exit "$rc"
}
trap resume_commands EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

printf '::stop-commands::%s\n' "$command_token" >&3
commands_stopped=true

# Keep package stdout and stderr on one ordered stream between stop and resume.
"$@" 2>&1
