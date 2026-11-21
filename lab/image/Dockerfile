# The lab's tools: Debian 13 with Python 3 (the client) and dnsmasq (a resolver for the
# client, as a deployment's is for its Macs).
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 dnsmasq-base \
	&& rm -rf /var/lib/apt/lists/*
