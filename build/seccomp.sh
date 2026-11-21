#!/bin/sh
# conf/seccomp.json: Docker's default seccomp profile, pinned, with the identity changes
# narrowed to the container's own users (cima_start/seccomp.py).
#   build/seccomp.sh
set -eu
cd "$(dirname "$0")/.."
URL=https://raw.githubusercontent.com/moby/moby/v27.5.1/profiles/seccomp/default.json
SHA=9c1025c88ccaa517b648da571961838744ea2137f176bfe6a48b21294cae9c76
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
curl -fsSL -o "$TMP" "$URL"
echo "$SHA  $TMP" | shasum -a 256 -c - >/dev/null
python3 -m cima_start.seccomp "$TMP" >conf/seccomp.json
echo "conf/seccomp.json from moby v27.5.1 (Apache-2.0)"
