# The pinned Open OSCAR Server release (formerly Retro AIM Server; MIT).
# Upstream: https://github.com/mk6i/open-oscar-server (github.com/mk6i/retro-aim-server redirects there).
# Tag v0.25.0 (commit 1ab851e83e58c7c0f8a68c670676b95fa43451c9, 2026-10-21), checked 2026-11-19.
OOS_VERSION=0.25.0
OOS_COMMIT=1ab851e83e58c7c0f8a68c670676b95fa43451c9
OOS_BASE=https://github.com/mk6i/open-oscar-server/releases/download/v$OOS_VERSION
# The release's own archives, with their SHA-256 (as in open-oscar-server_0.25.0_checksums.txt)
OOS_TB_amd64=open_oscar_server.$OOS_VERSION.linux.x86_64.tar.gz
OOS_SHA256_amd64=35d0f9bbab43761769b2d789485bdae25892acc0d1f2c8f3cf6361f28d0081ea
# arm64 (the lab on an arm64 Docker host): the release's "arm64_arm7" archive holds a
# 32-bit ARM binary, so the lab builds this from the tag's source instead
OOS_SRC=open-oscar-server-$OOS_VERSION-src.tar.gz
OOS_SRC_URL=https://github.com/mk6i/open-oscar-server/archive/refs/tags/v$OOS_VERSION.tar.gz
OOS_SRC_SHA256=436643d4547a0f38ee7f4028433932359e5cdffba1922da15f86d477d638fb0d
GO_IMAGE=golang:1.27.3-alpine
# The image the archive is checked and unpacked in
ALPINE_IMAGE=alpine:3.22
