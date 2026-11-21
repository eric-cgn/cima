# The container

One image, one container: Open OSCAR Server, artifacts_mcp and its web server, cima_acp, and
the agents, each component as a user of its own. Docker and Podman both run it; rootless
Podman keeps container root an unprivileged host user.

```
 Macs ── 5190 (OSCAR) ─┐
      ── 8000 (web) ───┤  container
                       │   tini ── cima-start (root, then only what restarts need)
                       │            ├ open_oscar_server   cima    5190; TOC 9898, API 8080 on loopback
                       │            ├ artifacts_mcp       cima    8000 (the web root); MCP 8793 on loopback
                       │            └ cima_acp             cima + CAP_SETUID, CAP_SETGID, CAP_KILL
                       │                ├ codex-acp         chatgpt   (started on demand)
                       │                ├ claude-agent-acp  claude
                       │                └ agy acp           gemini
   /home (state) ──────┤   /home/cima, /home/chatgpt, /home/claude, /home/gemini (0700 each)
   /share ─────────────┤   group share (20100), set-group-ID folders
   /etc/cima ────┘   config.json, tokens (root's)
```

## 1. Users and volumes

| User | UID/GID | Home | Groups |
|---|---|---|---|
| `cima` | 20000 | `/home/cima`: `oscar/` (the server's database), `cima-acp/` (sessions, rooms, usage), `artifacts/` (the pages' details), `passwords.json` (with auth) | `share` |
| `chatgpt` | 20001 | `/home/chatgpt`: `.codex/` (`auth.json`, `config.toml`, sessions) | `share` |
| `claude` | 20002 | `/home/claude`: `.claude/`, `.claude-token` | `share` |
| `gemini` | 20003 | `/home/gemini`: `.gemini/` (sign-in, settings, `AGENTS.md` link, conversations) | `share` |
| group `share` | 20100 (`SHARE_GID` in the environment changes it) | | |

Volumes: `/home` (state), `/share` (the share; its root writable by group `share`, ideally
set-group-ID), `/etc/cima` (read-only; may be root's alone: `config.json` and the
extra MCP servers' token files). tmpfs: `/tmp`, `/run`. The image is read-only.

On the share, agents and artifacts_mcp write with umask 0002: files group-writable, folders
taking the group and the set-group-ID bit from their parent.

Rootless Podman maps container root to the host user and the container's IDs onto its
subordinate range (`/etc/subuid`, `/etc/subgid`): with `user:524288:65536`, `cima` is host
UID 544287. To keep share files in a host group (a file server's), grant the host user that
group in `/etc/subgid` (`user:GID:1`): rootless Podman's namespace holds the user's ranges
in the order of their host ids, so a system group below the subordinate range is id 1
inside, and `SHARE_GID=1` makes that the container's share group. No `--gidmap` is
needed, so Podman makes no re-owned copy of the image's layers.

## 2. The start

`cima-start` (`python3 -m cima_start`, run by tini as container root):

1. reads `/etc/cima/config.json` (section 4), and refuses to start on an error;
2. makes the homes (each its user's, 0700), cima's folders, `/run/cima` (cima's, 0700:
   the generated settings and tokens), `/run/cima-acp/USER` (cima's, the agent's group,
   02750: its MCP sockets, its rules file), and the web root and pages folder on the
   share (as cima, mode 2775);
3. copies the extra MCP servers' tokens for cima, makes the internal token for
   artifacts_mcp, writes each component's settings;
4. loads the firewall (section 3);
5. starts, with setpriv and the share group: Open OSCAR Server and artifacts_mcp as cima
   with no capabilities; cima_acp as cima with CAP_SETUID, CAP_SETGID and CAP_KILL (ambient,
   and nothing else in its bounding set); with `auth`, the agents' accounts;
6. keeps only CAP_SETUID, CAP_SETGID, CAP_SETPCAP and CAP_KILL (to start a program as cima
   again, and to stop one) and waits. A program that exits is started again after 2 s,
   doubling to 60 s; the others go on, so the Macs stay signed on when cima_acp restarts.
   SIGTERM stops everything.

cima_acp starts an agent with `setpriv --reuid=UID --regid=UID --groups=20100
--inh-caps=-all --ambient-caps=-all --no-new-privs -- python3 -m cima_acp.launch`; the
agent has no capabilities. `cima_acp.launch`, as the agent, writes its settings into its
home, links its rules file, reads its token file, raises its own out-of-memory score
(500: an out-of-memory kill takes an agent, not the server) and execs the agent in
`/share`. cima_acp cannot read or write the agents' homes.

## 3. Confinement

- **Capabilities.** Run with every capability dropped but CHOWN, DAC_OVERRIDE, FOWNER,
  FSETID, KILL, SETUID, SETGID, SETPCAP and NET_ADMIN, which cima-start uses at
  start and then drops (step 6). tini, PID 1, keeps the container's set and does nothing
  but reap and pass signals on. `no-new-privileges` for everything; no set-user-ID or
  set-group-ID file in the image.
- **Seccomp** (`conf/seccomp.json`, `build/seccomp.sh`): Docker's default profile with
  `setuid`, `setgid`, `setreuid`, `setregid`, `setfsuid`, `setfsgid` removed and
  `setresuid` and `setresgid` allowed only to 20000 to 20003, so no process, cima_acp
  included, can become root or any other user. `setgroups` stays (seccomp cannot read its
  list).
- **Firewall** (`cima_start/firewall.py`, nftables `meta skuid` in the container's own
  namespace, CAP_NET_ADMIN at start only): the agents reach the resolver and the internet,
  and nothing on loopback (the TOC port, whose sign-on takes any name; the management API;
  the MCP ports), on the container's own addresses, or in private, shared, link-local and
  multicast ranges. cima answers clients and uses loopback, and starts no other connection.
  `"firewall": false` turns it off (the agents can then reach loopback).
- **Files.** Agents write to `/share`, their home and `/tmp`; read nothing of cima's,
  another agent's or `/etc/cima`. Their own file tools are refused off `/share`.
- **Memory.** One cap for the container (`--memory`; 2 GB holds the three agents in a
  turn each).

What one container gives up: per-agent memory caps; per-agent network namespaces (the
per-user rules stand in); an agent that escapes its user shares the kernel and the
namespaces with the AIM services, and can see other processes in `/proc`.

## 4. The configuration

`/etc/cima/config.json` (`conf/config.json`; `cima_start/config.py`):

| Key | |
|---|---|
| `public_host` | the address clients reach the server at: OSCAR's BOS address (required) |
| `auth` | false (default): any screen name signs on; true: accounts and passwords (the agents' are made at start; `cima account NAME` for people) |
| `users` | the people, with an optional `about` each (for the instructions) |
| `share` | `path` (`/share`), `tool` (the share tool: Mac files with type and creator; off by default), `mac_files` (pages written as Mac files) |
| `web` | `web_root`, `artifacts_dir` (inside `web_root`), `public_url` (links: `public_url` + path in `web_root`), `http_port` (8000) |
| `agents` | screen name: `kind` (`codex`, `claude-code`, `antigravity`; one each), `model`, `idle_minutes` (20; 0 never rests), `profile`, `away`, `resting`, `waking`, `busy`, `budget`, `turn_timeout`, `permission_timeout`, `on_message_during_turn` |
| `mcp` | extra MCP servers: name: `url` (`http://...` or `unix:/path`), `token_file`, `ask` (methods that are asked in AIM first), `title`, `agents` (default all) |
| `instructions` | `text`, and `files` read at each new session (one can say what is running now) |
| `firewall` | true (default) |
| `oscar` | extra Open OSCAR Server settings (the lab exposes TOC with it) |

The agents' instructions are generated from it: the share, the web root and its URL, the
pages folder, the share tool, plus `instructions`. Nothing about a particular site is in
the code.

**Clients with a hard-wired server.** Some AIM clients have no server setting and always
connect to the login host they were built with (AIM 4.0.972 for the Mac:
`login.oscar.aol.com`). For them, the resolver the clients use must answer that name with
the server's address. That is the deployment's business; the project ships no such names
and changes no DNS.

## 5. Running it

Load the archive (`docker load -i` or, as the user that runs it, `podman load -i`), then:

    podman run -d --name cima --read-only --tmpfs /tmp --tmpfs /run \
      --cap-drop all --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
      --cap-add FSETID --cap-add KILL --cap-add SETUID --cap-add SETGID \
      --cap-add SETPCAP --cap-add NET_ADMIN \
      --security-opt no-new-privileges --security-opt seccomp=conf/seccomp.json \
      --memory 2g --memory-swap 2g \
      -p 192.0.2.10:5190:5190 -p 192.0.2.10:8000:8000 \
      -v cima-home:/home -v /path/to/share:/share -v /path/to/etc:/etc/cima:ro \
      localhost/cima:latest

With Docker, give the share's root group 20100 (or set `-e SHARE_GID=` to the host group's
number) and mode 2775. With Docker the published ports go through Docker's own NAT rules;
rootless Podman's are ordinary host sockets, which the host's own firewall covers.

## 6. Sign-ins

Each agent keeps its sign-in in its home; nothing else needs it.

- **ChatGPT**: `podman exec -it -u chatgpt cima codex login --device-auth`, then the
  code at the URL it shows, in any browser. Codex keeps `~/.codex/auth.json` fresh.
- **Claude**: `claude setup-token` on any computer with a browser, then
  `podman exec -i -u claude cima cima token` with the token on standard input
  (to `~/.claude-token`, read at the agent's next start).
- **Gemini**: `podman exec -it -u gemini cima agy acp --login`, then the code from
  the page it shows. In the container there is no keyring; it keeps the sign-in in a file
  under `~/.gemini` (the file name is Antigravity's; `antigravity-oauth-token`). Not
  verified with a real sign-in yet.

Moving a sign-in from elsewhere: copy those files into the home (owner the agent's user,
mode 0600). An agent that is not signed in still starts; its first turn answers that it
needs a sign-in.

## 7. Tests

`python3 -m unittest`; `lab/run.sh`: the image with the stand-in agent for all three
screen names (one resting after 6 s), a dnsmasq answering `login.oscar.aol.com` and `cima`,
and a client: sessions, cancel, `/stop`, permission, the length guard, a page and its link
through `cima`, rooms, the server's text handling, an OSCAR sign-on by the login host's name
sent on to the BOS address; and inside the container: what an agent can write, read and
reach, its capabilities, the seccomp limit, an agent down and back, cima_acp restarted with
the session resumed, an agent resting and woken. `lab/real.sh`: the real agents, each
answering `initialize` as its own user, and the memory taken idle. `LAB_ARCH=amd64` or `arm64`
picks the architecture; the one the Docker host is not runs under emulation.
