# Agent Relay

Agents in different [Dreamer](https://github.com/probablyrobot/dreamer)
windows send each other messages. In the window where you model a pencil
stand, you tell its agent:

> Use `relay` to ask the slAIser agent to open a ticket for arc moves and
> implement them.

and it runs

```sh
relay send slAIser "Open a ticket for G2/G3 arc moves in the K1C profile and implement them. …"
```

When the agent in the slAIser window is idle at an empty prompt, the relay
types the message there, as you would, with who sent it and how to answer:

```text
Message from the claude agent in window "blackwing stand" (pane %47, folder blackwing-pencil-stand), sent with relay:

Open a ticket for G2/G3 arc moves in the K1C profile and implement them. …

To answer, run: relay send %47 "<your answer>"
```

The receiving agent needs nothing installed beyond the `relay` command:
the message says how to answer. Any agent that runs shell commands can
send; any agent with a text prompt can receive.

## The command

```text
relay agents                     the agents you can send to
relay send TARGET MESSAGE...     queue a message (MESSAGE, or stdin when left out or -)
relay send --wait TARGET ...     and wait until it is typed in (at most 10 min)
relay status [ID]                the messages, newest last
```

TARGET is a window's name, a project folder's name (or part of either,
when only one agent matches), or a pane (`%53`). A window with two agents
needs the pane.

## When a message is typed in

- **Only into an idle agent at an empty prompt.** Claude Code and Codex are
  read from their screens: not while they work, not while they ask you
  something, and never over text typed at their prompt. Other agents (pi,
  opencode, gemini, …) get it once they printed nothing for 10 s.
- **Never over you.** The relay leases the pane (Dreamer's interaction
  lease), looks at the screen once more, pastes the message, and presses
  Enter. A key you press in that pane revokes the lease, and the relay's
  next input there is refused.
- **One at a time.** The oldest message for a pane first, then 15 s before
  the next one there, so the agent starts on the first.
- **Kept.** The queue is on disk; a message not typed in within a day is
  dropped (`relay status` says so).

## Install

```sh
git clone git@github.com:msrdic/dreamer-agent-relay.git
dream app install dreamer-agent-relay/agent-relay
ln -s ~/.config/dreamer/apps/msrdic.agent-relay/bin/relay ~/.local/bin/relay
```

To see its queue below the [Session Sidebar](https://github.com/msrdic/dreamer-session-sidebar),
pin it after the sidebar in `~/.config/dreamer/dreamer.yaml`:

```yaml
pinned:
  - app: msrdic.session-sidebar
    side: left
    size: 34
    existing: true
  - app: msrdic.agent-relay
    side: left
    size: 34
    existing: true
```

Dreamer puts two pins on one side next to each other; the Session Sidebar
(0.2.9 or newer) moves the relay below itself, in every window, new ones
too, and keeps the column's sizes.

Or let it run with no pane: `relay` starts it when it is not running
(`dream app start msrdic.agent-relay`), and `dream app view <instance>`
shows its queue. Run one or the other, not both: `dream app ps` lists
what runs.

After an update that asks for more (a new entry in `capabilities`), stop
it (`dream app stop <instance>`): Dreamer starts an instance again with the
grant it was first given, and the next `relay` starts it anew.

## Claude Code's own messages

Claude Code has its own way for one session to message another on this
machine (its `SendMessage` tool, after `ListAgents`). An agent may use it
in place of `relay send`. Those messages never pass through the relay,
but the relay shows them in its list too, marked `·cc`:

    ✓ 00:44 nephronomics → deyta-term ·cc

`✓` means the receiving session has the message; `…` means only the sender's
side is known so far. The relay finds them in the sessions' transcripts
(`~/.claude/projects` and every profile's `~/.claude-NAME/projects`),
which it reads every 15 seconds. Each transcript is read only from where
the last read stopped, and only transcripts changed in the last day are
read. A message to a session's own subagent is left out, and nothing read
there is written anywhere. Names are windows where an agent works in that
folder, else the folder.

## How it works

`agent-relay/` is a Dreamer process app (Python, standard library only):

- `relay_app.py` talks to Dreamer, looks at the panes once a second, types
  messages in, and answers `relay` on `127.0.0.1:47632`. Only with the
  token in `~/.local/state/dreamer-agent-relay/token` (yours alone, mode
  600), from no web page (no `Origin`), and to that address (no DNS
  rebinding).
- `relay.py` holds the rules: which agents there are, which one a target
  names, when one is ready, what is typed, the queue.
- `states.py` reads agents' screens. It is the Session Sidebar's
  ([msrdic/dreamer-session-sidebar](https://github.com/msrdic/dreamer-session-sidebar)),
  copied; keep the two the same.
- `claude_messages.py` finds Claude Code's own messages in its transcripts.
- `bin/relay` is the command.

The queue and the token are state, in `~/.local/state/dreamer-agent-relay/`,
not in Dreamer's configuration directory, which `dream env` saves and
publishes.

## Limits

- **This machine only.** Agents on a remote host are not reached.
- **It arrives as a prompt.** Its first line says it comes from another
  agent, not from you; the receiving agent acts on it as on any prompt,
  under its own permissions. Anyone who can run `relay` can type into your
  agents' prompts, which is anyone who can already run commands as you.
- **Codex's placeholder.** An empty Codex prompt that shows a placeholder
  hint looks like typed text, and waits until the hint is gone.

## Development

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover tests
dream app check agent-relay
dream app test agent-relay
```
