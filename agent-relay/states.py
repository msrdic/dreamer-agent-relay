"""What an agent's screen says: working, waiting for you, or idle at its prompt.

Copied from the Session Sidebar (msrdic/dreamer-session-sidebar), where it
is tested; keep the two the same. The relay uses agent_of, screen_state and
prompt_box: a message is typed only into an agent idle at an empty prompt.
"""

import re

WORKING, BLOCKED, IDLE = "working", "blocked", "idle"

BUSY_MS = 3000  # a plain program that printed within this long is working

SHELLS = {"zsh", "bash", "fish", "sh", "dash", "ksh", "tcsh", "nu", "xonsh", "login"}
OTHER_AGENTS = {"pi", "opencode", "gemini", "aider", "cursor-agent", "amp"}

# Claude Code's title starts with a spinner while it works (braille in older
# versions, a turning half circle in newer ones) and with ✳ when it waits.
CLAUDE_BUSY_TITLE = re.compile(r"^[⠀-⣿◐-◓] ")
# Its activity line above the prompt: "✻ Thinking… (12s · ↓ 1.2k tokens)".
CLAUDE_ACTIVITY = re.compile(r"^[*·✢✳✶✻✽]\s+\S.*…(\s+\(\d+[smh]|\s*$)")
# A numbered or bare Yes/No choice, with or without the ❯ cursor.
CHOICE = re.compile(r"^\s*❯?\s*(\d\.\s*)?(yes|no)\b", re.I)
# Codex's spinner in its title, and its working timer: "(12s • esc to interrupt)".
CODEX_BUSY_TITLE = re.compile(r"(^| )[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]( |$)")
# While its helpers work, Claude's main line above the prompt box reads
# "✻ Waiting for 2 background agents to finish", without the trailing "…".
CLAUDE_HELPERS = re.compile(r"^\s*[*·✢✶✻✽]\s+Waiting for [1-9]\d* background agents? to finish\s*$")
# An activity summary that ends "· 1 MCP task still running" (it can wrap).
CLAUDE_MCP_TASK = re.compile(r"·\s+[1-9]\d*\s+MCP\s+tasks?\s+still\s+running\s*$")
CODEX_TIMER = re.compile(r"\((\d+[hm] )*\d+s( • [^)]*to interrupt)?\)")


def program(command):
    return (command or "").lstrip("-").rsplit("/", 1)[-1]


def is_shell(command):
    return program(command) in SHELLS


def is_app_pane(command):
    return program(command).startswith("dreamer-")


def agent_of(command, title=""):
    """claude, codex, another agent's name, or None for anything else.
    Claude Code from its native installer runs as its version (2.1.346)."""
    p = program(command)
    if p == "claude" or re.match(r"^\d+\.\d+\.\d+", p):
        return "claude"
    if p == "codex":
        return "codex"
    if p in OTHER_AGENTS:
        return p
    if (title or "").startswith("✳") or CLAUDE_BUSY_TITLE.match(title or ""):
        return "claude"
    return None


# ---- Parts of a screen ----------------------------------------------------------------

def is_rule(line):
    """A horizontal rule: a line of ─, or one that starts with three or more
    (Claude writes a session's name into its rule)."""
    s = line.strip()
    n = len(s) - len(s.lstrip("─"))
    return n > 0 and (n == len(s) or n >= 3)


def last_lines(lines, n):
    """The last n lines that are not empty."""
    return [l for l in lines if l.strip()][-n:]


def below_last_rule(lines):
    rules = [i for i, l in enumerate(lines) if is_rule(l)]
    return lines[rules[-1] + 1:] if rules else lines


def prompt_box(lines):
    """Claude's prompt box: what is between the last two rules."""
    rules = [i for i, l in enumerate(lines) if is_rule(l)]
    if len(rules) < 2:
        return []
    return lines[rules[-2] + 1:rules[-1]]


def above_prompt_box(lines):
    """The last line that is not empty above Claude's prompt box."""
    rules = [i for i, l in enumerate(lines) if is_rule(l)]
    if len(rules) < 2:
        return None
    before = last_lines(lines[:rules[-2]], 1)
    return before[0] if before else None


def mcp_task_running(lines):
    """An activity summary saying an MCP task still runs. The summary starts
    at column 0 and its wrapped lines are indented, so text typed into the
    prompt cannot pass for one."""
    recent = last_lines(lines, 12)
    if any(w in text(recent) for w in ("esc to cancel", "do you want to proceed?")):
        return False
    for i, l in enumerate(recent):
        if not re.match(r"^[*·✢✶✻✽][ \t]+\S", l):
            continue
        summary = l
        for more in recent[i + 1:i + 4]:
            if not more[:1].isspace():
                break
            summary += " " + more.strip()
        if CLAUDE_MCP_TASK.search(summary):
            return True
    return False


def text(lines):
    return "\n".join(lines).lower()


# ---- Each agent's screen --------------------------------------------------------------

def claude(lines, title):
    """(state, why, shown): shown when the screen itself shows the state,
    not only the absence of anything else."""
    if CLAUDE_BUSY_TITLE.match(title or ""):
        return WORKING, "working", True
    below = text(below_last_rule(lines))
    # A question or a form: its footer says how to answer and how to cancel.
    if "esc to cancel" in below and ("enter to select" in below or "enter to confirm" in below):
        return BLOCKED, "asks you", True
    # The footer under the prompt box says how to interrupt it while it works.
    if "esc to interrupt" in below or any(CLAUDE_ACTIVITY.match(l) for l in last_lines(lines, 12)):
        return WORKING, "working", True
    above = above_prompt_box(lines)
    if above and CLAUDE_HELPERS.match(above):
        return WORKING, "waits for its agents", True
    if mcp_task_running(lines):
        return WORKING, "MCP task running", True
    box = prompt_box(lines)
    if any(l.lstrip().startswith("❯") for l in box) and "enter to select" not in text(box):
        return IDLE, "", True
    recent = text(lines)
    if "do you want to proceed?" in recent and any(CHOICE.match(l) for l in lines):
        return BLOCKED, "asks permission", True
    if ("do you want to" in recent or "would you like to" in recent) and "❯" in recent \
            and not any(l.strip() == "❯" for l in lines):
        return BLOCKED, "asks you", False
    return IDLE, "", (title or "").startswith("✳")


def codex(lines, title):
    if "action required" in (title or "").lower():
        return BLOCKED, "asks you", True
    if CODEX_BUSY_TITLE.search(title or ""):
        return WORKING, "working", True
    prompts = [i for i, l in enumerate(lines) if l == "›" or l.startswith("› ")]
    after = text(lines[prompts[-1] + 1:]) if prompts else text(lines)
    asks = ("press enter to confirm or esc to cancel", "enter to submit answer",
            "enter to submit all", "allow command?")
    if any(a in after for a in asks):
        return BLOCKED, "asks you", True
    recent = text(lines)
    if "[y/n]" in recent or "yes (y)" in recent:
        return BLOCKED, "asks you", False
    before = lines[:prompts[-1]] if prompts else lines
    if any(CODEX_TIMER.search(l) for l in last_lines(before, 6)):
        return WORKING, "working", True
    return IDLE, "", bool((title or "").strip())


def screen_state(agent, lines, title):
    if agent == "claude":
        return claude(lines, title)
    if agent == "codex":
        return codex(lines, title)
    return None  # judged by its output, like any program


# ---- Following panes over time --------------------------------------------------------

class Pane:
    def __init__(self):
        self.state = IDLE
        self.why = ""
        self.seen = True
        self.since = 0
        self.command = None
        self.held = False  # a working → idle change waiting to be confirmed
        self.done = "done"  # what finished: "done" (an agent) or "finished" (a program)


def follow(p, t, screen, active, now):
    """Update pane p from terminal.list's entry t and, for an agent, its
    screen (state, why, shown). active: its window is the one shown."""
    agent = agent_of(t.get("command"), t.get("title"))
    before, ended = p.state, False
    if p.command is not None and not is_shell(p.command) and not is_app_pane(p.command) \
            and is_shell(t.get("command")):
        ended = True  # the program ended and left its shell
    p.command = t.get("command")
    if screen is not None:
        state, why, shown = screen
    elif is_shell(p.command) or is_app_pane(p.command) or t.get("dead"):
        state, why, shown = IDLE, "", False
    else:
        busy = t.get("quiet_ms", BUSY_MS) < BUSY_MS
        word = "working" if agent else "running " + program(p.command)
        state, why, shown = (WORKING, word, False) if busy else (IDLE, "", False)
    # An agent that stops showing work for one read may only be between
    # steps: hold working once, unless the screen shows it waiting.
    if before == WORKING and state == IDLE and not shown and not ended and not p.held:
        p.held = True
        return p
    p.held = False
    if state != before:
        p.since = now
    if state != IDLE:
        p.seen = True
    elif (before in (WORKING, BLOCKED) and agent) or ended:
        # An agent's turn or a program finished (a program that only went
        # quiet did not): seen only when it happened in front of you.
        p.seen = active
        p.since = now
        p.done = "finished" if ended and not agent else "done"
    if active:
        p.seen = True
    p.state, p.why = state, why
    return p


def describe(p):
    """(level, words): blocked, done, working or idle, and what to say."""
    if p.state == IDLE:
        return ("idle", "") if p.seen else ("done", p.done)
    return p.state, p.why


LEVELS = {"blocked": 4, "done": 3, "working": 2, "idle": 1}

