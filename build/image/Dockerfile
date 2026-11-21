# The cima image: one container with Open OSCAR Server, artifacts_mcp (and its web
# server), cima_acp and the agents (codex-acp with the Codex CLI, claude-agent-acp with
# Claude Code, Google's agy), each component as its own user. Debian 13 slim, Node.js,
# Python 3, tini, setpriv, nftables. Built by build.sh on a Docker host.
# The agents have their own licences and terms: build the image yourself; it is not
# published.
ARG DEBIAN_IMAGE=debian:trixie-slim
FROM ${DEBIAN_IMAGE} AS fetch
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils \
	&& rm -rf /var/lib/apt/lists/*

FROM fetch AS node
ARG NODE_VERSION NODE_ARCH NODE_SHA256
RUN curl -fsSL -o /tmp/node.tar.xz \
		https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz \
	&& echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
	&& mkdir /opt/node && tar xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 \
	&& rm -rf /opt/node/include /opt/node/share /opt/node/lib/node_modules/corepack

FROM node AS npm
WORKDIR /opt/agents
COPY package.json package-lock.json ./
RUN PATH=/opt/node/bin:$PATH npm ci --omit=dev --no-audit --no-fund \
	&& PATH=/opt/node/bin:$PATH node node_modules/@agentclientprotocol/codex-acp/dist/index.js --version \
	&& rm -rf /root/.npm \
		node_modules/@anthropic-ai/claude-agent-sdk-linux-*-musl \
		node_modules/@openai/codex-linux-*/vendor/*/codex-resources/voice

FROM fetch AS agy
ARG AGY_URL AGY_SHA512
RUN curl -fsSL -o /tmp/agy.tar.gz "${AGY_URL}" \
	&& echo "${AGY_SHA512}  /tmp/agy.tar.gz" | sha512sum -c - \
	&& mkdir -p /opt/agents/bin && tar xzf /tmp/agy.tar.gz -C /tmp antigravity \
	&& mv /tmp/antigravity /opt/agents/bin/agy && chmod 0755 /opt/agents/bin/agy

FROM ${DEBIAN_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 \
		tini nftables util-linux \
	&& rm -rf /var/lib/apt/lists/* /var/cache/debconf/*-old /usr/share/doc /usr/share/man \
	&& find / -xdev -type f -perm /6000 -exec chmod ug-s {} + \
	&& groupadd -g 20100 share \
	&& for u in cima:20000 chatgpt:20001 claude:20002 gemini:20003; do \
		n=${u%%:*}; i=${u#*:}; groupadd -g "$i" "$n"; \
		useradd -u "$i" -g "$i" -G share -d "/home/$n" -M -s /usr/sbin/nologin "$n"; \
	done \
	&& mkdir -p /share /home /run/cima /run/cima-acp
# No set-user-ID or set-group-ID programs: everything runs with no-new-privileges, and the
# only identity changes are cima-start's and cima_acp's (setpriv; the seccomp profile
# allows only the users above).
COPY --from=node /opt/node /opt/node
COPY --from=npm /opt/agents /opt/agents
COPY --from=agy /opt/agents/bin /opt/agents/bin
COPY oscar/open_oscar_server oscar/LICENSE /opt/open-oscar-server/
COPY code /opt/cima
RUN chmod 0755 /opt/cima/bin/* \
	&& ln -s /opt/cima/bin/cima /usr/local/bin/cima \
	&& ln -s /opt/node/bin/node /usr/local/bin/node \
	&& printf '#!/bin/sh\nexec /opt/node/bin/node /opt/agents/node_modules/@openai/codex/bin/codex.js "$@"\n' \
		>/usr/local/bin/codex \
	&& printf '#!/bin/sh\nexec /opt/agents/node_modules/@anthropic-ai/claude-agent-sdk-linux-*/claude "$@"\n' \
		>/usr/local/bin/claude \
	&& ln -s /opt/agents/bin/agy /usr/local/bin/agy \
	&& chmod 0755 /usr/local/bin/codex /usr/local/bin/claude \
	&& python3 -m compileall -q /opt/cima
ENV PATH=/usr/local/bin:/usr/bin:/bin PYTHONPATH=/opt/cima LANG=C.UTF-8
EXPOSE 5190 8000
VOLUME ["/home", "/share"]
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "python3", "-m", "cima_start"]
