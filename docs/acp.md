# cima_acp: AIM buddies driven by ACP agents

Each screen name (Claude, ChatGPT, Gemini) is an agent that speaks the Agent Client
Protocol, and cima_acp is its client: it owns the AIM connection and drives the agent, so a
message can interrupt a turn and the buddy's presence says whether the agent is really
there.

```
 Mac (AIM) ── Open OSCAR Server ── TOC ── cima_acp ── setpriv, stdio, ACP ── codex-acp   (ChatGPT, as chatgpt)
                                            │                              ├ claude-agent-acp (Claude, as claude)
                                            │                              └ agy acp          (Gemini, as gemini)
                                            └─ per agent: its MCP servers as Unix sockets in /run/cima-acp/USER
                      (aim: its rooms; share: the share tool; artifacts: pages; any extra one)
```

## 1. The protocol

ACP version 1 (schema v1.33.0, agentclientprotocol.com): JSON-RPC 2.0 over the agent's
stdin and stdout. cima_acp calls `initialize` (no file system, no terminal offered),
`authenticate` (when the agent's settings name a method),
`session/new`, `session/resume` or `session/load`, `session/prompt`,
`session/set_config_option`; sends `session/cancel`; answers `session/request_permission`;
reads `session/update`.

## 2. How a conversation runs

- **Sessions.** Each AIM conversation (an IM window, a Buddy Chat room) is one ACP session
  of that screen name's agent. Its id is kept in `STATE/NAME/sessions.json`; after a
  restart the session is resumed (`session/resume`) or loaded (`session/load`, whose replay
  is not sent to AIM), else a new one is made. Rooms are rejoined under the same
  conversation id (cima_mcp's rooms.json), so a room keeps its session too.
- **The system part.** cima_acp's instructions (the environment, the Macs' clients, writing
  as people did on AIM, the client's limits, rooms) go in `session/new`'s `systemPrompt`
  (`override` if the agent offers it, else `append`), or else at the head of the first
  message. Each message starts with a bracketed line saying where it is from.
- **Replies.** `agent_message_chunk` text goes to AIM paragraph by paragraph as it comes,
  shaped as before (AIM HTML, Mac Roman, typographic quotes, balanced tags, links,
  splitting, rate limits; in a room one message per line). A paragraph over the soft
  limit is not sent; when the turn ends the agent is asked to write it again, shorter.
- **A message during a turn** cancels the turn (`session/cancel`), drops what that turn
  still had waiting to go out, and the new message is prompted with anything else that
  came. `on_message_during_turn: "queue"` waits for the turn instead.
- **Permission.** Only the methods on an MCP server's `ask` list are asked (a deployment
  can add a server whose disruptive methods, a restart, a shutdown, a network change, are
  listed there): a `session/request_permission` that mentions one,
  wherever it appears in the request, so a call wrapped in Codex's code-mode `exec` counts
  too. It becomes a question in the conversation ("I'd like to: TITLE. OK? (yes or no)");
  the user's next message answers it, and no answer within `permission_timeout` (120 s) is
  a no. A request naming a path off the share (its `locations`, or the usual file tools'
  path arguments) is refused without asking. Everything else is allowed without asking
  (`allow_always` where offered). The agents are also set up not to ask in the first
  place: Claude's sessions allow `mcp__NAME` for each of its servers and the file tools on
  the share; Codex's settings approve those servers' tools and turn code mode off.
- **Commands.** `/stop` cancels the turn; `/clear` starts a new session; `/model [name]`
  uses the session's model option (`configOptions`, category model) if the agent has one,
  else says it can't; `/new [title]` makes a room with its own session; `/help` and
  `/tools` are answered by cima_acp; `/save` goes to the agent.
- **Presence and rest.** An agent starts when a message comes for it (an IM, a room
  message meant for it, a command, an invitation) and stops after `idle_minutes` (20)
  without a turn; while stopped its buddy shows the away message `resting` ("NAME is
  resting; send a message to wake it."). Messages that come while it starts wait and go
  in as one prompt; if the start takes over 4 s the user is told once (`waking`). The
  session is resumed, so the conversation carries on. An agent that crashed shows `away`
  ("NAME isn't here right now.") and is started again (2 s, doubling to 60 s) while
  messages wait, else rests. `idle_minutes: 0` keeps an agent always running. A turn in
  progress changes nothing by default; `busy` sets an away message for it (AIM sends an
  away message as an automatic reply, so it is off).
- **Provider reachable.** Before an agent starts, and every 60 s while it can't, cima_acp
  checks that the agent's provider answers on port 443 (chatgpt.com, api.anthropic.com,
  Google's OAuth and Code Assist hosts), as the agent's own user, so through the same
  firewall. No request is sent. While a provider is unreachable the buddy shows away
  ("NAME can't reach its provider right now. Please try again later."), and a message for
  it gets that answer instead of waiting.
- **Rooms.** All screen names sign on to the same server, which has one set of rooms; each
  is in the rooms it made (`/new`, or its rooms tool) or was invited to, and in no other.
  It rejoins after a restart only those. In a room with another agent it is prompted only
  by messages naming it (or when it is the only agent there); it never answers an agent,
  and it invites another agent only when the user asks.
- **Tools.** Each session gets its MCP servers (the screen name's `mcp`, default all):
  `aim` (cima_acp's own, per screen name: `aim_rooms` and `aim_status`), `share` (the share
  tool, when on), `artifacts`, and the configured ones. In the container each is a Unix
  socket in the agent's sockets folder; the agent's stdio relay (`bin/mcp-relay`) connects
  to it and cima_acp adds the server's token, so the agent never holds one. Run without
  `run_as` (the tests), HTTP where the agent takes it, else cima_acp's own stdio relay.

## 3. The agents

In the image (`build/image/`), pinned: Node.js 22.23.4, codex-acp 2.5.0 with the Codex CLI
0.165.0, claude-agent-acp 0.101.0 with Claude Code (`package-lock.json` pins the rest),
Google's Antigravity CLI 1.5.12 (its own release, checked by SHA-512). `lab/real.sh` starts
each as its user with no sign-in: each answers `initialize` with ACP 1.

| Screen name | `kind` | Agent | Sign-in |
|---|---|---|---|
| ChatGPT | `codex` | codex-acp (the ACP project's adapter for OpenAI's Codex CLI) | ChatGPT, through Codex's own login |
| Claude | `claude-code` | claude-agent-acp (Claude Code through the Claude Agent SDK) | Claude subscription token |
| Gemini | `antigravity` | `agy acp`, Google's Antigravity CLI in its own ACP mode | Google account |

Each runs as its own user with `HOME` its home (`/home/chatgpt`, `/home/claude`,
`/home/gemini`; `CODEX_HOME` and `CLAUDE_CONFIG_DIR` inside it), working folder `/share`,
an environment of its own (no API keys), and its own tools cut down:
- **codex**: `CODEX_CONFIG`, and the same in `.codex/config.toml` (rewritten at each
  start), turn off the shell, code mode and every browser, computer-use, plugin and image
  tool (Codex 0.165's feature names); sandbox workspace-write (its working folder, the
  share); live web search; its MCP servers' tools approved; `NO_BROWSER=1`.
- **claude-code**: `_meta.claudeCode.options` in `session/new`: built-in tools
  `WebFetch`, `WebSearch`, `Read`, `Write`, `Edit`, `Glob`, `Grep` only (Read, Write and
  Edit allowed without asking on the share), every other built-in disallowed, no settings
  files. Its token: `~/.claude-token`, read by cima_acp.launch into
  `CLAUDE_CODE_OAUTH_TOKEN`.
- **antigravity**: `.gemini/antigravity-cli/settings.json` (rewritten at each start) with
  permission rules denying `command(*)`, `unsandboxed(*)`, `execute_url(*)` and
  `download_url(*)` (no shell, no browser), allowing `read_url(*)` and `mcp(NAME/*)` for
  its servers without asking, file access in its workspace only (the share), the terminal
  sandbox on; its swarm plugin off; telemetry and auto-update off. It has no ACP system
  prompt; the instructions go in its global rules file, `.gemini/AGENTS.md`: a link to the
  copy cima_acp writes in its sockets folder before each new session.

**Why Antigravity for Gemini.** Google ended personal sign-in for the Gemini CLI on
2026-06-18 (it now answers "unsupported, use Antigravity"). Antigravity's CLI has an ACP
mode of its own (`agy acp`, ACP 1, sessions loaded and resumed), which Google documents
for connecting editors to it. Only that mode is used, as documented, with no third-party
bridge: Antigravity's terms restrict other uses of its Google sign-in.

**Why codex-acp for ChatGPT.** It uses OpenAI's own Codex CLI and its own ChatGPT
sign-in (with a device code, so no browser is needed where it runs), with no agent in
between. (goose, which can front the same codex-acp, was dropped.)

Any other ACP agent (cima_acp's own settings, outside the container: the tests):
`"kind": "command", "command": [...], "env": {...}`.

## 4. Settings

In the container cima-start writes cima_acp's settings from the container's
configuration (`docs/container.md` section 4). cima_acp's own file has `server`,
`state_dir`, `users`, `mcp` (url, token_file, ask, title), `share`, `share_tool`, `web`,
`instructions`, and `screen_names`, each with: `password`, `kind`, `command`, `env`,
`env_files` (variable: file; relative to the home with run_as), `mcp`, `model`, `profile`,
`away`, `resting`, `waking`, `busy`, `idle_minutes`, `run_as` (user, uid, gid, groups),
`home`, `sockets`, `on_message_during_turn`, `permission_timeout`, `turn_timeout`,
`budget.per_day_prompts`, `auth_method`, `session_meta`, and the shaping limits. SIGHUP
starts screen names added, stops those removed and restarts those changed.

## 5. Tests

`python3 -m unittest`: `tests/test_acp.py` runs cima_acp against `tests/fake_acp.py`, a
stand-in ACP agent: a session per conversation, resumed after a restart; a new message
cancelling the turn; `/stop`, `/clear`, `/model`; a permission round trip for a method on
an ask list, and its timeout; nothing asked without one; the too-long retry; away while
the agent is down and the waiting message answered when it is back; resting when idle and
woken by a message (two messages in one prompt, the session resumed); paths off the share
refused; the spawn command; each kind's settings naming its servers; a room made by the
agent; reload adding and removing screen names. The labs: `docs/container.md` section 7.
