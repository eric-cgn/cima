#!/bin/sh
# Fetch the pinned Open OSCAR Server release: linux/amd64, static. Run on a Docker host.
# Downloads are kept in CIMA_DOWNLOADS (default ~/.cache/cima).
#   build/server/build.sh
# Downloads the release archive (version.sh), checks its SHA-256, unpacks it in an Alpine
# container that checks the binary is static and runs, and writes build/server/out/:
#   open_oscar_server-<version>-linux-$ARCH         the binary
#   open_oscar_server-<version>-linux-$ARCH.sha256  its checksum
#   LICENSE                                         upstream's licence (MIT)
# OOS_ARCH=arm64 builds an arm64 binary from the tag's source instead (the lab on an arm64
# Docker host: the release has no 64-bit ARM binary).
# Nothing here is committed except these scripts.
set -eu
cd "$(dirname "$0")"
. ./version.sh
ARCH=${OOS_ARCH:-amd64}
case $ARCH in
amd64) TB=$OOS_TB_amd64 SHA=$OOS_SHA256_amd64 URL=$OOS_BASE/$OOS_TB_amd64 TARGET=out
	CTXNAME=oos.tar.gz ;;
arm64) TB=$OOS_SRC SHA=$OOS_SRC_SHA256 URL=$OOS_SRC_URL TARGET=out-source CTXNAME=oos-src.tar.gz ;;
*) echo "OOS_ARCH must be amd64 or arm64" >&2; exit 1 ;;
esac
DL=${CIMA_DOWNLOADS:-${XDG_CACHE_HOME:-$HOME/.cache}/cima}/open-oscar-server
[ -f "$DL/$TB" ] || { mkdir -p "$DL"; curl -fsSL -o "$DL/$TB" "$URL"; }
SUM=$(shasum -a 256 "$DL/$TB" | cut -d' ' -f1)
[ "$SUM" = "$SHA" ] || { echo "$DL/$TB: checksum $SUM, expected $SHA" >&2; exit 1; }
CTX=$(mktemp -d)
trap 'rm -rf "$CTX"' EXIT
cp Dockerfile "$CTX/"
cp "$DL/$TB" "$CTX/$CTXNAME"
mkdir -p out
DOCKER_BUILDKIT=1 docker build --platform "linux/$ARCH" --build-arg ALPINE_IMAGE="$ALPINE_IMAGE" \
	--build-arg GO_IMAGE="$GO_IMAGE" --target "$TARGET" --output type=local,dest="$CTX/out" "$CTX"
OUT=open_oscar_server-$OOS_VERSION-linux-$ARCH
cp "$CTX/out/open_oscar_server" "out/$OUT"
cp "$CTX/out/LICENSE" out/LICENSE
(cd out && shasum -a 256 "$OUT" | tee "$OUT.sha256")
