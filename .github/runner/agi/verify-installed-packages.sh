#!/usr/bin/env bash
set -euo pipefail

if [[ "$#" -eq 0 ]]; then
  echo "At least one literal Debian package specification is required." >&2
  exit 2
fi

verification_failed=false
for package_spec in "$@"; do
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
