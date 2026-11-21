# Open OSCAR Server: the release's own static binary, unpacked and checked.
# Built by build.sh on a Docker host.
ARG ALPINE_IMAGE=alpine:3.22
ARG GO_IMAGE=golang:1.27.3-alpine
FROM ${ALPINE_IMAGE} AS unpack
RUN apk add --no-cache file
COPY oos.tar.gz /tmp/
WORKDIR /src
RUN tar xzf /tmp/oos.tar.gz --strip-components=1
RUN grep -q 'MIT License' LICENSE && file open_oscar_server | tee /dev/stderr | grep -q 'statically linked' \
	&& ./open_oscar_server -version

FROM scratch AS out
COPY --from=unpack /src/open_oscar_server /open_oscar_server
COPY --from=unpack /src/LICENSE /LICENSE

# arm64, for the lab: built from the tag's source, static
FROM ${GO_IMAGE} AS source
COPY oos-src.tar.gz /tmp/
WORKDIR /src
RUN tar xzf /tmp/oos-src.tar.gz --strip-components=1 \
	&& CGO_ENABLED=0 GOFLAGS=-trimpath go build -ldflags "-s -w" -o open_oscar_server ./cmd/server \
	&& grep -q 'MIT License' LICENSE && ./open_oscar_server -version

FROM scratch AS out-source
COPY --from=source /src/open_oscar_server /open_oscar_server
COPY --from=source /src/LICENSE /LICENSE
