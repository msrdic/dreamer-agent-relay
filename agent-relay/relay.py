"""The relay's rules, apart from talking to Dreamer: which agents there are,
which one a message is for, when it may be typed in, and what is typed.

Python's standard library only. tests/test_relay.py tests it.
"""

import json
import os
import re
import time
import urllib.parse
import uuid

import states

QUIET_MS = 10_000  # an agent whose screen the relay cannot read: idle after this long quiet
COOLDOWN_S = 15  # after typing into a pane, wait this long before the next message there
EXPIRE_S = 24 * 3600  # a message not delivered within a day is dropped

PENDING, DELIVERED, FAILED, EXPIRED = "pending", "delivered", "failed", "expired"


# ---- The agents -------------------------------------------------------------------------

def folder_name(cwd):
    """The last name of a folder: from a file:// URL or a plain path."""
    if not cwd:
        return ""
    path = urllib.parse.unquote(urllib.parse.urlparse(cwd).path) if cwd.startswith("file:") else cwd
    return os.path.basename(path.rstrip("/")) or "/"


def agents(topology, terminals, folders=None):
    """Every pane that runs an agent: pane, agent, window, session, folder.
    folders: pane -> folder, for panes whose cwd Dreamer does not know."""
    windows = {w["id"]: w for w in topology.get("windows") or []}
    sessions = {}
    for s in topology.get("sessions") or []:
        for w in s.get("windows") or []:
            sessions[w] = s.get("name", "")
    out = []
    for t in terminals:
        if t.get("dead"):
            continue
        agent = states.agent_of(t.get("command"), t.get("title"))
        if not agent:
            continue
        w = windows.get(t.get("window")) or {}
        out.append({
            "pane": t["pane"], "agent": agent,
            "window": w.get("name") or t.get("window_name") or "",
            "window_id": t.get("window"),
            "session": sessions.get(t.get("window"), t.get("session_name", "")),
            "folder": folder_name(t.get("cwd")) or (folders or {}).get(t["pane"], ""),
            "title": t.get("title") or "",
        })
    out.sort(key=lambda a: (a["session"], a["window"], a["pane"]))
    return out


class Ambiguous(ValueError):
    def __init__(self, target, matches):
        self.matches = matches
        super().__init__("`%s` names %d agents: %s" % (target, len(matches), ", ".join(
            "%%%d (%s)" % (a["pane"], a["window"]) for a in matches)))


def resolve(target, known):
    """The agent a target names: %N (a pane), a window's name, or a folder's
    name, ignoring case. A window with several agents: name its pane.
    Raises LookupError (none) or Ambiguous."""
    t = target.strip()
    m = re.fullmatch(r"%?(\d+)", t)
    if m:
        hit = [a for a in known if a["pane"] == int(m.group(1))]
        if hit:
            return hit[0]
        raise LookupError("no agent runs in pane %%%s" % m.group(1))
    low = t.lower()
    for field in ("window", "folder"):
        hit = [a for a in known if a[field].lower() == low]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            raise Ambiguous(t, hit)
    hit = [a for a in known if low in a["window"].lower() or low in a["folder"].lower()]
    if len(hit) == 1:
        return hit[0]
    if len(hit) > 1:
        raise Ambiguous(t, hit)
    raise LookupError("no agent's window or folder is called `%s`" % t)


# ---- When a message may be typed in ---------------------------------------------------

def prompt_text(agent, lines):
    """What is typed at the agent's prompt now ("" when empty), or None when
    no prompt is seen."""
    if agent == "claude":
        box = [l.strip() for l in states.prompt_box(lines) if l.strip()]
        if not box or not box[0].startswith("❯"):
            return None
        return " ".join([box[0][1:].strip()] + box[1:]).strip()
    if agent == "codex":
        at = [i for i, l in enumerate(lines) if l.lstrip().startswith("›")]
        if not at:
            return None
        return lines[at[-1]].lstrip()[1:].strip()
    return None


def readiness(agent, lines, title, quiet_ms):
    """(ready, why not): whether a message may be typed in now. Claude Code
    and Codex: idle on screen, at an empty prompt. Other agents: quiet for
    QUIET_MS, as their screens are not read."""
    if agent in ("claude", "codex"):
        state, _why, _shown = states.screen_state(agent, lines, title)
        if state == states.BLOCKED:
            return False, "it waits for an answer from you"
        if state == states.WORKING:
            return False, "it is working"
        typed = prompt_text(agent, lines)
        if typed is None:
            return False, "its prompt is not shown"
        if typed:
            return False, "something is typed at its prompt"
        return True, ""
    if (quiet_ms or 0) < QUIET_MS:
        return False, "it printed in the last %d s" % (QUIET_MS // 1000)
    return True, ""


# ---- What is typed ----------------------------------------------------------------------

def message_text(msg):
    """The text typed into the receiving agent's prompt: who sent it, the
    message, and how to answer."""
    s = msg.get("sender")
    if s and s.get("pane") is not None:
        where = " in window \"%s\"" % s["window"] if s.get("window") else ""
        folder = ", folder %s" % s["folder"] if s.get("folder") else ""
        head = "Message from the %s agent%s (pane %%%d%s), sent with relay:" % (
            s.get("agent") or "", where, s["pane"], folder)
        head = head.replace("the  agent", "the agent")
        foot = "To answer, run: relay send %%%d \"<your answer>\"" % s["pane"]
    else:
        head, foot = "Message sent with relay from a shell:", ""
    parts = [head, "", msg["text"].strip()]
    if foot:
        parts += ["", foot]
    return "\n".join(parts)


# ---- The queue --------------------------------------------------------------------------

def new_message(text, to, sender, now=None):
    return {"id": uuid.uuid4().hex[:8], "text": text, "to": to, "sender": sender,
            "status": PENDING, "why": "", "created": time.time() if now is None else now, "delivered": None}


def due(queue, now, last_typed):
    """The pending messages that may be tried now: the oldest per pane, not
    in a pane typed into less than COOLDOWN_S ago. Expires old ones."""
    out, seen = [], set()
    for m in sorted(queue, key=lambda m: m["created"]):
        if m["status"] != PENDING:
            continue
        if now - m["created"] > EXPIRE_S:
            m["status"], m["why"] = EXPIRED, "not delivered within a day"
            continue
        pane = m["to"]["pane"]
        if pane in seen:
            continue
        seen.add(pane)
        if now - last_typed.get(pane, 0) < COOLDOWN_S:
            continue
        out.append(m)
    return out


def trim(queue, keep=200):
    """At most `keep` messages: the pending ones, then the newest of the rest."""
    pending = [m for m in queue if m["status"] == PENDING]
    rest = sorted((m for m in queue if m["status"] != PENDING), key=lambda m: m["created"])
    return pending + rest[max(0, len(rest) - (keep - len(pending))):]


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save(path, queue):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(queue, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
