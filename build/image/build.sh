#!/bin/sh
# Build the cima image: linux/amd64 (IMAGE_ARCH=arm64 for arm64), on a Docker host.
#   build/image/build.sh
# Needs the server binary (build/server/build.sh, run here if missing). Writes
# build/image/out/cima-<version>-linux-$ARCH.tar.gz (localhost/cima:<version>
# and :latest, for `podman load` or `docker load`) and its .sha256. With IMAGE_KEEP=1 the
# image stays in Docker as localhost/cima:<version>-$ARCH (the labs use it).
set -eu
cd "$(dirname "$0")"
. ./version.sh
. ../server/version.sh
ARCH=${IMAGE_ARCH:-amd64}
case $ARCH in
amd64) NODE_ARCH=x64 ;;
arm64) NODE_ARCH=arm64 ;;
*) echo "IMAGE_ARCH must be amd64 or arm64" >&2; exit 1 ;;
esac
eval NODE_SHA256=\$NODE_SHA256_$ARCH AGY_PATH=\$AGY_PATH_$ARCH AGY_SHA512=\$AGY_SHA512_$ARCH
BIN=../server/out/open_oscar_server-$OOS_VERSION-linux-$ARCH
[ -x "$BIN" ] || OOS_ARCH=$ARCH ../server/build.sh
CTX=$(mktemp -d)
trap 'rm -rf "$CTX"' EXIT
cp Dockerfile package.json package-lock.json "$CTX/"
mkdir -p "$CTX/oscar" "$CTX/code"
cp "$BIN" "$CTX/oscar/open_oscar_server"
cp ../server/out/LICENSE "$CTX/oscar/LICENSE"
(cd ../.. && tar cf - --exclude __pycache__ cima_core cima_acp cima_mcp artifacts_mcp cima_start \
	bin LICENSE NOTICE LICENSES) | tar xf - -C "$CTX/code"
TAG=localhost/cima:$IMAGE_VERSION
DOCKER_BUILDKIT=1 docker build -q --platform "linux/$ARCH" \
	--build-arg DEBIAN_IMAGE="$DEBIAN_IMAGE" \
	--build-arg NODE_VERSION="$NODE_VERSION" --build-arg NODE_ARCH="$NODE_ARCH" \
	--build-arg NODE_SHA256="$NODE_SHA256" \
	--build-arg AGY_URL="$AGY_BASE/$AGY_PATH" --build-arg AGY_SHA512="$AGY_SHA512" \
	-t "$TAG-$ARCH" "$CTX" >/dev/null
docker image inspect "$TAG-$ARCH" --format "size: {{.Size}} bytes"
mkdir -p out
OUT=cima-$IMAGE_VERSION-linux-$ARCH.tar.gz
# the archive's names (no architecture), only for the save
docker tag "$TAG-$ARCH" "$TAG"
docker tag "$TAG-$ARCH" localhost/cima:latest
docker save "$TAG" localhost/cima:latest | gzip -6 >"out/$OUT"
docker rmi "$TAG" localhost/cima:latest >/dev/null
(cd out && shasum -a 256 "$OUT" | tee "$OUT.sha256")
ls -la "out/$OUT"
[ -n "${IMAGE_KEEP:-}" ] || docker rmi "$TAG-$ARCH" >/dev/null
