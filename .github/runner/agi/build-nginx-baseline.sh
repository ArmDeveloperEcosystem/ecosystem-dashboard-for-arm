#!/usr/bin/env bash
# Invoked as the unprivileged package account, inside the AGI sandbox.
set -Eeuo pipefail

INPUTS=${1:?usage: build-nginx-baseline.sh INPUTS TEMP}
BUILD_ROOT=${2:?usage: build-nginx-baseline.sh INPUTS TEMP}
BUILD=$BUILD_ROOT/nginx-source
PCRE=$BUILD_ROOT/pcre-source
PREFIX=$BUILD_ROOT/nginx-install

test "$(uname -m)" = aarch64
test ! -e "$BUILD"
test ! -e "$PCRE"
test ! -e "$PREFIX"
mkdir -p "$BUILD" "$PCRE" "$PREFIX"
# bsdtar works with the runner's RestrictSUIDSGID policy (unlike GNU tar).
bsdtar -xzf "$INPUTS/nginx.tar.gz" --strip-components=1 -C "$BUILD"
bsdtar -xjf "$INPUTS/pcre.tar.bz2" --strip-components=1 -C "$PCRE"
cd "$BUILD"
./configure --prefix="$PREFIX" --with-http_ssl_module \
  --with-pcre="$PCRE" --with-cc-opt='-Wno-deprecated-declarations'
BUILD_JOBS=$(nproc)
if (( BUILD_JOBS > 8 )); then BUILD_JOBS=8; fi
make -j"$BUILD_JOBS"
make install
