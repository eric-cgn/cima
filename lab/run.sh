#!/bin/sh
# The end-to-end lab, in Docker: the cima container as docs/container.md runs it, with the
# lab's stand-in agent (tests/fake_acp.py) for ChatGPT, Claude and Gemini (Gemini resting
# after 6 s idle), a resolver that answers login.oscar.aol.com and cima with the container's
# address (as a deployment's resolver does for its Macs), and a client:
#   lab/user.py      Eric over TOC: sessions, cancel, /stop, permissions, pages, rooms
#   lab/specials.py  text through the real server
#   lab/login.py     an OSCAR sign-on by the login host's name, to the BOS address
#   lab/inside.py    in the container: isolation, capabilities, seccomp, an agent down and
#                    back, cima_acp restarted, an idle agent resting and woken
#   lab/run.sh       (LAB_ARCH=amd64 or arm64; the other runs under emulation)
# Each container: 2 GB at most, a hard timeout, removed at the end. Logs: lab/out/.
set -eu
cd "$(dirname "$0")/.."
. lab/common.sh
OUT=lab/out
mkdir -p "$OUT"
rm -rf "$OUT"/*
NET=cima-lab
IP=172.31.99.2
DNS=172.31.99.3

cleanup() {
	docker logs cima >"$OUT/agents.log" 2>&1 || true
	docker rm -f cima cima-dns cima-client >/dev/null 2>&1 || true
	docker volume rm cima-lab-home cima-lab-share cima-lab-etc >/dev/null 2>&1 || true
	docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker network create --subnet 172.31.99.0/24 "$NET" >/dev/null
# the share as a host keeps it: a set-group-ID folder of the share's group
docker volume create cima-lab-share >/dev/null
docker run --rm --platform "linux/$ARCH" -v cima-lab-share:/share "$TOOLS" \
	sh -c 'chown 0:20100 /share && chmod 2775 /share'
ETC=$OUT/etc
mkdir -p "$ETC"
cat >"$ETC/config.json" <<CONF
{
  "public_host": "$IP",
  "users": {"Eric": {}, "Tester": {}},
  "share": {"path": "/share", "tool": true},
  "web": {"web_root": "/share/www", "artifacts_dir": "/share/www/artifacts",
          "public_url": "http://cima:8000/"},
  "agents": {
    "ChatGPT": {"kind": "codex", "idle_minutes": 0,
                "command": ["python3", "/opt/lab/fake_acp.py", "--name", "ChatGPT"],
                "env": {"FAKE_ACP_DOWN": "/tmp/down-ChatGPT"}},
    "Claude": {"kind": "claude-code", "idle_minutes": 0,
               "command": ["python3", "/opt/lab/fake_acp.py", "--name", "Claude"]},
    "Gemini": {"kind": "antigravity", "idle_minutes": 0.1,
               "command": ["python3", "/opt/lab/fake_acp.py", "--name", "Gemini"]}
  },
  "mcp": {"air": {"url": "unix:/run/lab/air.sock", "ask": ["mac.restart"],
                  "title": "a stand-in"}},
  "instructions": {"text": "You run in the cima lab."},
  "oscar": {"TOC_LISTENERS": "0.0.0.0:9898"}
}
CONF
# the configuration as the deploy keeps it: root's alone (0700, 0600)
docker run --rm --platform "linux/$ARCH" -v cima-lab-etc:/etc/cima -v "$PWD/$ETC:/in:ro" \
	"$TOOLS" sh -c 'cp /in/config.json /etc/cima/ && chmod 700 /etc/cima &&
	chmod 600 /etc/cima/config.json'
docker run -d --name cima --network "$NET" --ip "$IP" $RUNOPTS \
	-v cima-lab-etc:/etc/cima:ro -v cima-lab-home:/home --mount type=volume,src=cima-lab-share,dst=/share,volume-nocopy \
	"$LABIMG" >/dev/null
docker run -d --name cima-dns --network "$NET" --ip "$DNS" --platform "linux/$ARCH" \
	--cap-add NET_ADMIN "$TOOLS" timeout 900 dnsmasq -k --no-resolv --no-hosts \
	--log-queries --log-facility=- --host-record=login.oscar.aol.com,$IP \
	--host-record=login.messaging.aol.com,$IP --host-record=cima,$IP >/dev/null
docker run --name cima-client --network "$NET" --dns "$DNS" --platform "linux/$ARCH" \
	-e CIMA_HOST="$IP" -e PYTHONDONTWRITEBYTECODE=1 -e LAB_DEBUG="${LAB_DEBUG:-}" \
	-v "$PWD:/src:ro" -w /src "$TOOLS" timeout 600 sh -c \
	'python3 lab/user.py; c=$?; python3 lab/specials.py '"$IP"' 9898 || c=1;
	 python3 lab/login.py login.oscar.aol.com 5190 '"$IP"' || c=1; exit $c' \
	2>&1 | tee "$OUT/client.log"
STATUS=$(docker wait cima-client 2>/dev/null || echo 1)
docker exec -e PYTHONDONTWRITEBYTECODE=1 cima timeout 600 python3 /opt/lab/inside.py \
	2>&1 | tee "$OUT/inside.log"
grep -q "^RESULT PASS" "$OUT/inside.log" || STATUS=1
docker logs cima-dns 2>&1 | grep -c "query\[A\] login.oscar.aol.com" >/dev/null &&
	echo "PASS the client asked the resolver for login.oscar.aol.com" ||
	{ echo "FAIL no query for login.oscar.aol.com"; STATUS=1; }
# no message text and no token in the container's log
if docker logs cima 2>&1 | grep -q -e 'hello there' -e 'hello room' -e 'are you back' \
	-e 'lab-token' -e "$(docker exec cima cat /run/cima/artifacts.token)"; then
	echo "FAIL the container's log holds message text or a token"
	STATUS=1
else
	echo "PASS the container's log holds no message text and no token"
fi
exit "$STATUS"
