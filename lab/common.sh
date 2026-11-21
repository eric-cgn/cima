# Shared by the labs: the architecture (LAB_ARCH, else the Docker host's), the cima
# image for it (built if missing, and kept in Docker), the lab's images, and the
# container's run options (as docs/container.md runs it: read-only, every capability dropped but
# those cima-start needs, no new privileges, the seccomp profile, 2 GB).
case ${LAB_ARCH:-$(docker version -f '{{.Server.Arch}}')} in
arm64|aarch64) ARCH=arm64 ;;
*) ARCH=amd64 ;;
esac
. build/image/version.sh
IMAGE=localhost/cima:$IMAGE_VERSION-$ARCH
docker image inspect "$IMAGE" >/dev/null 2>&1 || IMAGE_ARCH=$ARCH IMAGE_KEEP=1 build/image/build.sh
TOOLS=cima-lab:tools-$ARCH
docker image inspect "$TOOLS" >/dev/null 2>&1 ||
	docker build -q --platform "linux/$ARCH" -t "$TOOLS" lab/image >/dev/null
LABIMG=cima-lab:agents-$ARCH
CTX=$(mktemp -d)
cp lab/agents/Dockerfile tests/fake_acp.py lab/client.py lab/inside.py "$CTX/"
docker build -q --platform "linux/$ARCH" --build-arg IMAGE="$IMAGE" -t "$LABIMG" "$CTX" >/dev/null
rm -rf "$CTX"
CAPS="--cap-drop all --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add FSETID
	--cap-add KILL --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add NET_ADMIN"
RUNOPTS="--platform linux/$ARCH --read-only --tmpfs /tmp --tmpfs /run $CAPS
	--security-opt no-new-privileges --security-opt seccomp=$PWD/conf/seccomp.json
	--memory 2g --memory-swap 2g"
