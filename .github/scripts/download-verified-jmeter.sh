#!/usr/bin/env bash

set -euo pipefail

if [ "$#" -lt 4 ]; then
  echo "usage: $0 <destination> <sha512> <archive-root> <official-url> [official-url ...]" >&2
  exit 2
fi

destination=$1
expected_sha512=$2
archive_root=$3
shift 3

if [[ ! "$expected_sha512" =~ ^[0-9A-Fa-f]{128}$ ]]; then
  echo "invalid SHA-512 digest" >&2
  exit 2
fi

if [[ ! "$archive_root" =~ ^apache-jmeter-[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "invalid JMeter archive root: $archive_root" >&2
  exit 2
fi

mkdir -p "$(dirname "$destination")"

download_retries=${JMETER_DOWNLOAD_RETRIES:-3}
retry_delay=${JMETER_DOWNLOAD_RETRY_DELAY:-3}
connect_timeout=${JMETER_DOWNLOAD_CONNECT_TIMEOUT:-30}
max_time=${JMETER_DOWNLOAD_MAX_TIME:-120}
retry_max_time=${JMETER_DOWNLOAD_RETRY_MAX_TIME:-150}
origin_timeout=${JMETER_DOWNLOAD_ORIGIN_TIMEOUT:-180}
max_filesize=${JMETER_DOWNLOAD_MAX_FILESIZE:-200000000}
active_partial=""

# Invoked indirectly by the EXIT, INT, and TERM traps below.
# shellcheck disable=SC2329
cleanup_partial() {
  if [ -n "$active_partial" ]; then
    rm -f "$active_partial"
  fi
}

trap cleanup_partial EXIT
trap 'cleanup_partial; exit 130' INT TERM

verify_sha512() {
  local expected=$1
  local path=$2

  if sha512sum --help 2>&1 | grep -q -- '--strict'; then
    printf '%s  %s\n' "$expected" "$path" | sha512sum --check --strict
    return
  fi

  python3 - "$expected" "$path" <<'PY'
import hashlib
import pathlib
import sys

expected = sys.argv[1].lower()
path = pathlib.Path(sys.argv[2])
digest = hashlib.sha512()
with path.open("rb") as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
if digest.hexdigest() != expected:
    raise SystemExit(1)
PY
}

validate_archive() {
  local path=$1
  local root=$2

  python3 - "$path" "$root" <<'PY'
import pathlib
import posixpath
import sys
import tarfile

archive_path = pathlib.Path(sys.argv[1])
expected_root = sys.argv[2]

with tarfile.open(archive_path, "r:gz") as archive:
    members = archive.getmembers()
    if not members:
        raise SystemExit("JMeter archive is empty")
    for member in members:
        name = member.name
        path = pathlib.PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise SystemExit(f"unsafe archive member: {name}")
        if path.parts[0] != expected_root:
            raise SystemExit(f"unexpected archive root: {name}")
        if member.isdev() or member.isfifo():
            raise SystemExit(f"unsupported special archive member: {name}")
        if member.issym() or member.islnk():
            target = member.linkname
            if pathlib.PurePosixPath(target).is_absolute():
                raise SystemExit(f"absolute archive link target: {name}")
            resolved = pathlib.PurePosixPath(
                posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
            )
            if not resolved.parts or resolved.parts[0] != expected_root or ".." in resolved.parts:
                raise SystemExit(f"escaping archive link target: {name}")
PY
}

for url in "$@"; do
  case "$url" in
    "https://dlcdn.apache.org/jmeter/binaries/${archive_root}.tgz"|\
    "https://downloads.apache.org/jmeter/binaries/${archive_root}.tgz"|\
    "https://archive.apache.org/dist/jmeter/binaries/${archive_root}.tgz")
      ;;
    *)
      echo "refusing unapproved JMeter origin: $url" >&2
      continue
      ;;
  esac

  partial=$(mktemp "${TMPDIR:-/tmp}/jmeter-download.XXXXXX")
  active_partial=$partial
  if ! timeout --kill-after=10s "${origin_timeout}s" curl \
    --fail \
    --location \
    --proto '=https' \
    --proto-redir '=https' \
    --silent \
    --show-error \
    --retry "$download_retries" \
    --retry-delay "$retry_delay" \
    --retry-all-errors \
    --retry-max-time "$retry_max_time" \
    --connect-timeout "$connect_timeout" \
    --max-time "$max_time" \
    --max-filesize "$max_filesize" \
    --output "$partial" \
    "$url"; then
    echo "JMeter download failed from $url" >&2
    rm -f "$partial"
    active_partial=""
    continue
  fi

  if ! verify_sha512 "$expected_sha512" "$partial"; then
    echo "JMeter checksum verification failed for $url" >&2
    rm -f "$partial"
    active_partial=""
    continue
  fi

  if ! validate_archive "$partial" "$archive_root"; then
    echo "JMeter archive has an unexpected or unsafe root for $url" >&2
    rm -f "$partial"
    active_partial=""
    continue
  fi

  mv -f "$partial" "$destination"
  active_partial=""
  echo "Verified JMeter archive from $url"
  exit 0
done

rm -f "$destination"
echo "all approved JMeter origins failed verification" >&2
exit 1
