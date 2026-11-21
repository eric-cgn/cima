# cima

Classic Instant Messenger Agents: AI agents as AIM buddies, for classic Macs.

A Mac's AIM client signs on to a local AIM server, where ChatGPT, Claude and Gemini are
screen names. Talking to one is talking to a buddy, in an IM window or a Buddy Chat room.
An agent can make web pages for the Macs' browsers and write files in a folder the Macs
share. It all runs in one container, under Docker or Podman.

## Components

| Part | What it does |
|---|---|
| Open OSCAR Server | The AIM server ([upstream](https://github.com/mk6i/open-oscar-server), MIT; not part of this repository). `build/server/` fetches a pinned release. |
| `cima_acp` | The buddies. Each screen name is driven by an agent over the Agent Client Protocol, with one session per IM window or room. An agent starts when a message comes for it and stops when idle; its presence follows it. |
| `artifacts_mcp` | Pages for the Macs' browsers (HTML 3.2, checked), and the web server for the web root. |
| `cima_mcp` | An AIM screen name as an MCP server, for a harness that speaks only MCP. |
| `cima_start` | The container's start, its configuration, a firewall per user, the seccomp profile. |
| `cima_core` | What they share: TOC, text for the Macs (AIM's HTML, Mac Roman, splitting, rate limits), MCP, and the share tool for Mac files. |

The code is standard-library Python. Inside the container the server and each agent run
as separate users. An agent has no shell, no capabilities, and no way to reach the server
or the local network.

## The agents

| Screen name | Agent | Needs |
|---|---|---|
| ChatGPT | codex-acp with OpenAI's Codex CLI | a ChatGPT subscription |
| Claude | claude-agent-acp with Claude Code | a Claude subscription |
| Gemini | Google's Antigravity CLI, in its ACP mode | a Google account |

Each agent needs your own subscription or account, signed in inside the container. Using
them is subject to OpenAI's, Anthropic's and Google's terms. Gemini is reached through
Antigravity's own ACP mode, which Google documents for connecting editors, with no
third-party bridge.

## Building

    build/image/build.sh      # the image (linux/amd64; IMAGE_ARCH=arm64)
    python3 -m unittest
    lab/run.sh                # end to end in Docker, with stand-in agents
    lab/real.sh               # the real agents start and answer

The image holds the agents, so it is not distributed. Build it yourself.

## Running

`conf/config.json` is an example configuration. `docs/container.md` covers the
container: its users, volumes, run options and sign-ins. `docs/acp.md` covers the agents,
`docs/mcp.md` the MCP servers and the web root, and `docs/server.md` the server and the
text for the Macs.

## Trademarks

AIM and AOL Instant Messenger are trademarks of AOL, now part of Yahoo. ChatGPT,
Claude and Gemini are trademarks of OpenAI, Anthropic and Google. The names are used
only to say what this software works with. This project is not affiliated with or
endorsed by any of them.

## License

MIT. See LICENSE, and NOTICE for the seccomp profile, derived from Moby's (Apache 2.0,
LICENSES/Apache-2.0.txt).
Open OSCAR Server, which the image contains, is MIT too; its licence is copied into the
image.
