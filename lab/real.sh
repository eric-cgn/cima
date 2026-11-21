#!/bin/sh
# The real agents in the cima image, with no sign-in: each starts as its own user
# and answers initialize (codex-acp, claude-agent-acp, agy). Then the memory each takes
# idle, by user, and the container's. In the container cima-real (2 GB, removed after).
#   lab/real.sh             (LAB_ARCH=amd64 or arm64; the other runs under emulation)
set -eu
cd "$(dirname "$0")/.."
. lab/common.sh
OUT=lab/out
mkdir -p "$OUT/etc-real"
cleanup() {
	docker logs cima-real >"$OUT/real.log" 2>&1 || true
	docker rm -f cima-real >/dev/null 2>&1 || true
	docker volume rm cima-real-home cima-real-share cima-real-etc >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker volume create cima-real-share >/dev/null
docker run --rm --platform "linux/$ARCH" -v cima-real-share:/share "$TOOLS" \
	sh -c 'chown 0:20100 /share && chmod 2775 /share'
cat >"$OUT/etc-real/config.json" <<'CONF'
{"public_host": "127.0.0.1", "users": {"Eric": {}},
 "share": {"path": "/share", "tool": true},
 "web": {"web_root": "/share/cima", "artifacts_dir": "/share/cima/artifacts",
         "public_url": "http://cima.example/"},
 "agents": {"ChatGPT": {"kind": "codex", "idle_minutes": 0},
            "Claude": {"kind": "claude-code", "idle_minutes": 0},
            "Gemini": {"kind": "antigravity", "idle_minutes": 0}}}
CONF
docker run --rm --platform "linux/$ARCH" -v cima-real-etc:/etc/cima \
	-v "$PWD/$OUT/etc-real:/in:ro" "$TOOLS" sh -c 'cp /in/config.json /etc/cima/ &&
	chmod 700 /etc/cima && chmod 600 /etc/cima/config.json'
docker run -d --name cima-real $RUNOPTS -v cima-real-etc:/etc/cima:ro \
	-v cima-real-home:/home --mount type=volume,src=cima-real-share,dst=/share,volume-nocopy \
	"$IMAGE" >/dev/null
STATUS=0
for n in ChatGPT Claude Gemini; do
	i=0
	until docker logs cima-real 2>&1 | grep -q "$n: agent up" || [ $i -ge 90 ]; do
		sleep 2
		i=$((i + 1))
	done
	if docker logs cima-real 2>&1 | grep -q "$n: agent up"; then
		echo "PASS $(docker logs cima-real 2>&1 | grep "$n: agent up" | head -1 | sed 's/^INFO //')"
	else
		echo "FAIL $n: its agent did not answer initialize"
		docker logs cima-real 2>&1 | grep "$n" | tail -5
		STATUS=1
	fi
done
sleep 30
docker exec cima-real python3 -c '
import os, re
users = {20000: "cima (server side)", 20001: "chatgpt", 20002: "claude", 20003: "gemini"}
rss = {}
for p in os.listdir("/proc"):
    if not p.isdigit():
        continue
    try:
        st = open("/proc/%s/status" % p).read()
    except OSError:
        continue
    uid = int(re.search(r"^Uid:\s+(\d+)", st, re.M).group(1))
    m = re.search(r"^VmRSS:\s+(\d+)", st, re.M)
    if m:
        rss[uid] = rss.get(uid, 0) + int(m.group(1))
for uid, name in users.items():
    print("  idle, %-18s %6.0f MB" % (name, rss.get(uid, 0) / 1024))
'
docker stats --no-stream --format '  the container: {{.MemUsage}}' cima-real
docker image inspect "$IMAGE" --format '  the image: {{.Size}} bytes'
exit $STATUS
