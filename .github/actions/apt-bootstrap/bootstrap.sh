#!/usr/bin/env bash
set -euo pipefail

PACKAGES=""
EXTRA_PACKAGES=""
RETRIES=5
INITIAL_BACKOFF_SECONDS=5
QUIET=false
UPDATE_ONLY=false
NO_INSTALL_RECOMMENDS=false
VERIFY_INSTALLED=false
APT_UPDATE_TIMEOUT_SECONDS="${APT_UPDATE_TIMEOUT_SECONDS:-600}"
APT_INSTALL_TIMEOUT_SECONDS="${APT_INSTALL_TIMEOUT_SECONDS:-1800}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --packages)
      PACKAGES="${2-}"
      shift 2
      ;;
    --extra-packages)
      EXTRA_PACKAGES="${2-}"
      shift 2
      ;;
    --retries)
      RETRIES="${2-5}"
      shift 2
      ;;
    --initial-backoff-seconds)
      INITIAL_BACKOFF_SECONDS="${2-5}"
      shift 2
      ;;
    --quiet)
      QUIET="${2-false}"
      shift 2
      ;;
    --update-only)
      UPDATE_ONLY="${2-false}"
      shift 2
      ;;
    --no-install-recommends)
      NO_INSTALL_RECOMMENDS="${2-false}"
      shift 2
      ;;
    --verify-installed)
      VERIFY_INSTALLED="${2-false}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$VERIFY_INSTALLED" in
  true|false)
    ;;
  *)
    echo "--verify-installed must be true or false" >&2
    exit 2
    ;;
esac

FULL_PACKAGES="$PACKAGES"
if [[ -n "${EXTRA_PACKAGES// }" ]]; then
  if [[ -n "${FULL_PACKAGES// }" ]]; then
    FULL_PACKAGES="${FULL_PACKAGES} ${EXTRA_PACKAGES}"
  else
    FULL_PACKAGES="${EXTRA_PACKAGES}"
  fi
fi

if [[ "$VERIFY_INSTALLED" == "true" ]]; then
  if [[ "$UPDATE_ONLY" == "true" ]]; then
    echo "--verify-installed and --update-only cannot be combined" >&2
    exit 2
  fi
  if [[ -z "${FULL_PACKAGES// }" ]]; then
    echo "--verify-installed requires at least one package" >&2
    exit 2
  fi

  read -r -a package_array <<< "$FULL_PACKAGES"
  verification_failed=false
  for package_spec in "${package_array[@]}"; do
    package_name="${package_spec%%=*}"
    expected_version=""
    if [[ "$package_spec" == *=* ]]; then
      expected_version="${package_spec#*=}"
      if [[ -z "$expected_version" ]]; then
        echo "Package version must not be empty: $package_spec" >&2
        verification_failed=true
        continue
      fi
    fi
    if [[ ! "$package_name" =~ ^[a-z0-9][a-z0-9+.-]*(:[a-z0-9][a-z0-9-]*)?$ ]]; then
      echo "Invalid literal Debian package name: $package_name" >&2
      verification_failed=true
      continue
    fi

    record=$(dpkg-query -W -f='${binary:Package}\t${db:Status-Abbrev}\t${Version}' -- "$package_name" 2>/dev/null || true)
    installed_name=""
    status=""
    installed_version=""
    IFS=$'\t' read -r installed_name status installed_version <<< "$record"
    if [[ "$installed_name" != "$package_name" || "$status" != "ii " || -z "$installed_version" ]]; then
      echo "Required literal preprovisioned package is not installed: $package_name" >&2
      verification_failed=true
      continue
    fi
    if [[ -n "$expected_version" && "$installed_version" != "$expected_version" ]]; then
      echo "Preprovisioned package version mismatch: $package_name expected=$expected_version actual=$installed_version" >&2
      verification_failed=true
      continue
    fi
    echo "Verified preprovisioned package: $package_name=$installed_version"
  done

  if [[ "$verification_failed" == "true" ]]; then
    exit 100
  fi
  exit 0
fi

apt_update() {
  sudo apt-get clean
  sudo rm -rf /var/lib/apt/lists/*
  local cmd=(
    timeout
    --signal=TERM
    --kill-after=60s
    "${APT_UPDATE_TIMEOUT_SECONDS}s"
    sudo apt-get
    -o Acquire::Retries=3
    -o Acquire::http::No-Cache=true
    -o Acquire::https::No-Cache=true
    update
  )
  if [[ "$QUIET" == "true" ]]; then
    "${cmd[@]}" >/dev/null
  else
    "${cmd[@]}"
  fi
}

attempt=1
backoff="$INITIAL_BACKOFF_SECONDS"
until apt_update; do
  if (( attempt >= RETRIES )); then
    echo "apt-get update failed after ${RETRIES} attempts" >&2
    exit 100
  fi
  echo "apt-get update failed on attempt ${attempt}; retrying in ${backoff}s" >&2
  sleep "$backoff"
  attempt=$((attempt + 1))
  backoff=$((backoff * 2))
done

if [[ "$UPDATE_ONLY" == "true" || -z "${FULL_PACKAGES// }" ]]; then
  exit 0
fi

read -r -a package_array <<< "$FULL_PACKAGES"
install_cmd=(
  timeout
  --signal=TERM
  --kill-after=60s
  "${APT_INSTALL_TIMEOUT_SECONDS}s"
  sudo env
  DEBIAN_FRONTEND=noninteractive
  APT_LISTCHANGES_FRONTEND=none
  apt-get
  install
  -y
)
if [[ "$NO_INSTALL_RECOMMENDS" == "true" ]]; then
  install_cmd+=(--no-install-recommends)
fi
install_cmd+=("${package_array[@]}")

if [[ "$QUIET" == "true" ]]; then
  attempt=1
  backoff="$INITIAL_BACKOFF_SECONDS"
  until "${install_cmd[@]}" >/dev/null; do
    if (( attempt >= RETRIES )); then
      echo "apt-get install failed after ${RETRIES} attempts" >&2
      exit 100
    fi
    echo "apt-get install failed on attempt ${attempt}; retrying in ${backoff}s" >&2
    sleep "$backoff"
    attempt=$((attempt + 1))
    backoff=$((backoff * 2))
  done
else
  attempt=1
  backoff="$INITIAL_BACKOFF_SECONDS"
  until "${install_cmd[@]}"; do
    if (( attempt >= RETRIES )); then
      echo "apt-get install failed after ${RETRIES} attempts" >&2
      exit 100
    fi
    echo "apt-get install failed on attempt ${attempt}; retrying in ${backoff}s" >&2
    sleep "$backoff"
    attempt=$((attempt + 1))
    backoff=$((backoff * 2))
  done
fi
