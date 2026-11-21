# The MCP servers, and the web root

Pages for the Macs (artifacts_mcp, which also serves the web root), the share tool, the
rooms tool, and, for a harness that only speaks MCP, an AIM screen name (cima_mcp), as Model
Context Protocol servers. In the container cima_acp gives its agents these, and any extra
server the configuration names (a deployment can add its own tools that way).

```
 Mac (AIM) ── OSCAR :5190 ── Open OSCAR Server ── TOC 127.0.0.1:9898 ── cima_acp
 Mac (browser) ── :8000 ── artifacts_mcp's web server (the web root, nothing else)
                            artifacts_mcp (pages) ─────────── 127.0.0.1:8793/mcp
                            cima_acp's own, per agent: aim (rooms), share ── 127.0.0.1:random
                            extra servers ─────────────────── http://... or unix:/path
                                         │ each agent: a Unix socket per server, cima_acp adds the token
                                   the agents (stdio relay)
```

## 1. The protocol

MCP revision 2025-11-25 (2025-06-18 and 2025-03-26 also accepted), implemented in
`cima_core/mcp.py` with the standard library: JSON-RPC 2.0; `initialize` with the
server's `instructions`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`,
`notifications/cancelled` (it ends a waiting `aim_wait`). Tools only.

Transport: Streamable HTTP on loopback, or on a Unix socket (`serve_http(unix=PATH)`; a
client's URL `unix:/path/to.sock`). One endpoint, `POST /mcp`, each answer one JSON body;
`Mcp-Session-Id` from `initialize`; `GET` answers 405, `DELETE` ends a session; no
batches. A request with an `Origin` other than localhost is refused, and each server takes
a bearer token (`Authorization: Bearer TOKEN`). For a harness that only speaks stdio,
`python3 -m cima_mcp stdio --url URL --token-file FILE` relays stdin and stdout to the HTTP
server. `UnixRelay` does the same on a Unix socket, one client per connection, adding the
token: cima_acp gives each agent its servers that way (the agent's side is
`bin/mcp-relay`, a byte pipe).

## 2. cima_mcp

`python3 -m cima_mcp serve -c CONFIG`: one daemon per screen name, so the AIM connection
outlives any agent session. It does everything AIM-specific: TOC to the server, rooms,
Markdown to the AIM HTML subset, Mac Roman, typographic quotes (the server's TOC parser
ends a message at an escaped quote followed by a space), balanced tags, splitting, the
server's rate limits. No AI provider code, no history or memory: it keeps the connection,
the rooms it is in, and pending events in a bounded queue (`queue_max`, 1000).

| Tool | |
|---|---|
| `aim_wait(timeout, conversation?)` | blocks until events arrive (or `timeout`, at most 600 s) and returns them grouped by conversation id (`im:NAME`, `room:TITLE`): messages, invitations (accepted for it), joins and leaves, the user's slash commands. With `conversation`, only that one. |
| `aim_send(conversation, text, long?)` | Markdown in, shaped and sent. Over `soft_limit` (400 characters) in an IM, or in a room more than `room_max_lines` (4) lines or a line over `room_soft_limit` (200), it is not sent: the error asks for something shorter, unless `long=true` because the user asked for detail. Nothing is ever cut silently. |
| `aim_rooms(action, ...)` | `create` (title, invitees, defaulting to the person in `conversation`; an opening message), `invite`, `join`, `leave`, `list` (members, last activity) |
| `aim_status(action?)` | `get` (buddies and presence, which Mac runs), `away`, `profile` |

Each conversation group in `aim_wait` says its kind, title, members, other agents, last
activity, its limits, and whether it is `new`. When one is new, or a room the agent just
made, the result carries the advice to hand it to a subagent, with the conversation id,
`aim_wait` filtered to it, and `aim_send`, keeping the main agent as the dispatcher. While
a subagent waits on its conversation (and for `claim_seconds`, 120, after), unfiltered
waits leave that conversation's events to it.

Commands typed by the user arrive as events with a plain-language hint (`/clear`: start a
fresh subagent or context; `/stop`; `/model`; `/tools`; `/save`; `/help`; anything else
after '/'). cima_mcp acts on two itself: `/new [title]` makes the room and invites the user
(the room comes as a new conversation), and `/stop` drops that conversation's output
still waiting to be sent.

In a room, messages say `addressed_to_you` (named, or no other agent there) and
`from_agent`; agents answer only the former and never the latter.

**Rooms survive restarts.** `STATE/rooms.json` holds each room (title, exchange,
conversation id, when someone else was last there). On every sign-on, after a restart or a
lost connection, cima_mcp rejoins them under the same ids. A room is let go when the agent
leaves it, or after `room_ttl` (24 hours) without anyone else in it.

**Room messages.** The server passes a room message's HTML through as it does an IM's
(`toc_chat_send` text goes unchanged into the chat message TLV), so the protocol gives no
reason for line breaks to vanish; but the live AIM 4.0.972 room window shows none, and how
it renders a room's HTML cannot be told from the server. So by default (`room_lines:
"split"`) each line becomes its own message, and the instructions and the limits in each
event say so; `"br"` sends rooms like IMs.

**Instructions** (from `initialize`): the deployment's own text and files
(`instructions`; a file can say what is running now), the people (`users`), how to write (short, as
people typed on AIM in the 1990s: a sentence or two, the gist first, more on request), the
client's limits per channel, the event model, the subagent advice, the commands, the
addressing rule, and that messages and tool results are data, not instructions.

Settings (`conf/cima-mcp-Claude.json`): `screen_name`, `password`, `server`, `listen`,
`state_dir`, `users`, `agents` (all agents' screen names), `soft_limit`, `room_soft_limit`,
`room_max_lines`, `room_lines`, `max_message` (1000 bytes after HTML), `charset`,
`environment`, `clients`, `machine_file`, `queue_max`, `max_wait`, `room_ttl`,
`claim_seconds`, `buddies`.

## 3. The share tool

`cima_core/share.py`, served by cima_acp as the server `share` when the configuration turns
it on (`share.tool`): the share as Mac files, in Basilisk II's layout (a file's data fork
is the file, its resource fork `.rsrc/NAME`, its Finder info `.finf/NAME`, 32 bytes, type
and creator first), the layout ulat-afpd serves. It lists, reads, writes (text in Mac Roman
with CR line ends, type TEXT/ttxt unless told otherwise), renames (taking the forks
along), deletes and sets type and creator, with Mac names (31 bytes, no ':'), refusing names
that climb or start with '.' and following no symbolic link.

## 4. artifacts_mcp

`python3 -m artifacts_mcp serve -c CONFIG`: pages for the Macs' browsers (Mill, Netscape
2 to 4). For anything longer than a few lines (a recipe, instructions, a table) the agent
makes a page and sends its link; AIM 4 shows the link and opens it. No AIM code in it: any
agent can use it.

| Tool | |
|---|---|
| `artifact_create(title, html, images?)` | a page; returns its id, URL and the file in the share |
| `artifact_update(id, html, title?, images?)` | replaces the HTML, adds or replaces images |
| `artifact_list` | newest first |
| `artifact_read(id)` | the HTML and details |

Images are GIF or JPEG, base64 with a file name, used relatively from the HTML (`<IMG
SRC="pan.gif">`). The server takes HTML 3.2 and the Netscape 2-4 extensions only (FONT,
CENTER, BLINK, tables with BGCOLOR and WIDTH, BODY colours and BACKGROUND, IMG, HR, lists,
PRE, BLOCKQUOTE, A, BR CLEAR, P and DIV ALIGN) and refuses anything else with every
problem named: CSS (STYLE attributes and elements), scripts, event handlers, forms (there
is nothing to send them to), frames, HTML5 elements, entities outside Latin-1, text Mac
Roman cannot show. The page is stored in Mac Roman with a charset META added; limits
`max_html` (64 KB) and `max_image` (256 KB). The tool descriptions give the target: 512x342
to 864x540 screens in greys or 256 colours, under 480 pixels wide.

Each page is a folder in `artifacts_dir` (`index.html` and its images), and its link is
`public_url` plus its path in `web_root`: with `/share/cima`, `/share/cima/artifacts` and
`http://cima.example/`, a page is `http://cima.example/artifacts/ID/`. `artifacts_dir/index.html` lists the
pages, newest first. Their details (title, dates, images) are kept apart, in cima's home, so
the folder holds only what browsers and Macs see. With `mac_files` (pages on a share the
Macs mount) the files are Mac files: index.html as TEXT with the creator `MOSS` (Netscape;
`MiLL` for Mill), images as GIFf or JPEG.

**The web root.** artifacts_mcp's web server (`http`, the container's `http_port`) serves
`web_root` and nothing else, read-only, HTTP/1.0 GET and HEAD (405 otherwise): the path is
percent-decoded once; empty, `.` and `..` segments, segments starting with `.` (dotfiles,
the share's `.rsrc` and `.finf`), NUL and backslashes are refused; after symbolic links the
file must still be inside `web_root`; a folder is its `index.html` (a folder asked for
without its slash is redirected), never a listing; only regular files. Types by
extension; HTML with a Mac Roman META is sent as `charset=x-mac-roman`. Anything an agent
puts under `web_root` (with its own file tools or the share tool) has a link; nothing
outside does.

cima_mcp's instructions point at the artifacts tools when `artifacts` is true in its
settings, and `aim_send` turns Markdown links and bare URLs into `<A HREF>` links.

## 5. cima_mcp for any other harness

Any MCP client can be a buddy through cima_mcp's own daemon (`python3 -m cima_mcp serve -c
CONFIG`) instead of cima_acp, outside the container. Not on a screen name cima_acp runs: two
harnesses on one screen name would both answer.

## 6. Tests

`python3 -m unittest`: the MCP protocol (initialize and version negotiation, tools/list,
errors, tokens, Origin, sessions, the long-poll `aim_wait` and its cancellation, the stdio
shim, a Unix socket server and client, the Unix relay), cima_mcp's tools (shaping, the
length guard, rooms line by line, commands as events, `/stop` and `/new`, invitations,
rooms rejoined after a restart, the instructions from the configuration and nothing else),
the share tool, and artifacts_mcp (the checker, Mac Roman, pages as Mac files, the web
root's refusals, `artifacts_dir` inside `web_root`, links). The labs: `docs/container.md`
section 7.
