# The cima image's pins: the ACP agents for cima_acp, pinned (each release at least two weeks old when chosen,
# 2026-11-19), and the Node.js that runs the npm ones.
NODE_VERSION=22.23.4
NODE_SHA256_amd64=1805bcd35e6815559bd2eb97db438d3fdb0eb3a5e6a977b7c1badca76337e9ce
NODE_SHA256_arm64=6287aa46b6c375d816e63ae66d024fbbfd70404825aabdfdf898a970871d2f4b
# Google's Antigravity CLI (agy), for the Gemini screen name: its own release, pinned.
# Google's manifest (https://antigravity.google/cli/install.sh) names only the latest
# release; its tarballs stay at their versioned URLs. 1.5.12, checked 2026-11-19
# (published 2026-11-18). SHA-512 as Google's manifest gives it.
AGY_VERSION=1.5.12
AGY_BASE=https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.12-5281398513336320
AGY_PATH_amd64=linux-x64/cli_linux_x64.tar.gz
AGY_SHA512_amd64=26de25fccb3fbf0b093e090ce14a14ac1df1ec3e90ef4ea6106887d3a81b0cc9edb0dadea7b9101d07f9606eba159062a6fb7b78e91b73f7520684a24db73428
AGY_PATH_arm64=linux-arm/cli_linux_arm64.tar.gz
AGY_SHA512_arm64=1030d89ce9e5cb39509e272cb89b71fde0e0d5d6527b7392525d5ef2683da54fb49230449107486d91c02ded39a678faaa649b2041304a6cf82a3a332d5819d9
DEBIAN_IMAGE=debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2
# The image's version: change it when anything above, the Dockerfile or the code changes
IMAGE_VERSION=1
