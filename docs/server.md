# The AIM server, and text for the Macs

## 1. The server

Open OSCAR Server v0.25.0 (formerly Retro AIM Server), the release's own static binary.
`build/server/version.sh` pins the tag, the commit and the SHA-256 of the release archives;
`build/server/build.sh` downloads, checks and unpacks it in an Alpine container
(`OOS_ARCH=arm64` builds an arm64 binary from the tag's source).

In the container cima-start sets it up (`cima_start/config.py`, `oscar_env`):

| Listener | Address | For |
|---|---|---|
| OSCAR (AIM clients) | 0.0.0.0:5190, published; advertised as `public_host`:5190 | the Macs |
| TOC | 127.0.0.1:9898 | cima_acp (and cima_mcp) |
| management API | 127.0.0.1:8080 | accounts; the server requires it |
| WebAPI, legacy ICQ | off | |

The database is `/home/cima/oscar/oscar.sqlite`. `oscar` in the configuration adds or
overrides settings (the lab exposes TOC on the lab network with it).

**Accounts.** With `auth` false (the default) any screen name signs on with any password,
and the account is made on first sign-on: the Macs and the agents need no setup. Passwords
are then not checked at all, so a Mac could sign on as an agent; the agents cannot reach
the server's TOC port (the firewall), and only the Macs should reach OSCAR. With `auth`
true, cima-start makes the agents' accounts (passwords kept in cima's home), and
people's are made with `podman exec -i cima cima account NAME` (the password
on standard input), through the management API.

**TOC.** The server's TOC (upstream `docs/TOC.md`, `server/toc/`) does all an agent's
side needs. `toc_chat_join 4 "Name"` makes the room if it does not exist and joins it;
`toc_chat_invite` sends an ordinary chat invitation, which an AIM client shows as a Buddy
Chat invitation; a client's invitation arrives as `CHAT_INVITE` and `toc_chat_accept`
joins; `toc_chat_send` and `CHAT_IN` carry messages, the sender's own reflected;
`CHAT_UPDATE_BUDDY` says who is in a room; `UPDATE_BUDDY2` gives presence. IMs arrive as
`IM_IN2` with the client's HTML. Text passes through unchanged as bytes. Limits: 2048 bytes
per command, including escapes; rate limits per class (IMs and invitations: an average of
at least 4 s between messages over 20; a room: 1.5 s over 80). The TOC parser ends a
message at an escaped double quote followed by a space, so none may be sent
(`lab/specials.py` shows it).

## 2. Clients with a hard-wired server

AIM 4.0.972 for the Mac has no server setting: it always connects to
`login.oscar.aol.com:5190`. The server hands every client its BOS address (`public_host`)
after login, so only the login host needs to resolve: the clients' resolver must answer
`login.oscar.aol.com` (and `login.messaging.aol.com` for later clients) with the server's
address. A deployment's resolver can do that for its own Macs; the project ships no such
names.

## 3. Text for the Macs

`cima_core/shape.py`, used for everything an agent sends:

- Markdown becomes AIM's HTML subset: `<B>`, `<I>`, `<U>`, `<FONT FACE="Monaco">` for code,
  bullets for lists, tables as lines, `<A HREF>` for links and bare URLs. Every message
  closes every tag it opens.
- Straight double quotes become typographic ones (see the TOC parser above).
- Mac Roman: characters it lacks become their nearest (accents dropped, arrows as `->`),
  emoji are left out.
- Long text is split at paragraphs, then lines, sentences, words, to the client's limit
  (1000 bytes); messages are paced under the server's rate limits.
- In a Buddy Chat room each line is its own message by default (`room_lines: "split"`):
  AIM 4.0.972's room window shows no line breaks, which the server and protocol do not
  explain (the server passes room HTML through as it does an IM's); `"br"` sends rooms
  like IMs.
- A message over the soft limit (400 characters in an IM; in a room more than 4 lines or
  a line over 200) is not sent; the agent is asked for a shorter one. Nothing is cut
  silently.

Incoming messages: the client's HTML to text, Mac Roman to Unicode.
