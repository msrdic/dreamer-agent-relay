"""Messages Claude Code sessions send each other with Claude Code's own tool.

Claude Code has a built-in way for one session to message another on the
same machine (its SendMessage tool), which does not go through the relay.
Nothing of it reaches Dreamer, but both ends are written to the sessions'
transcripts under ~/.claude*/projects, so the relay reads them there to show
those messages beside its own:

- the sender's transcript has a SendMessage call whose result says the
  message is "in that session's inbox" (messages to the session's own
  subagents use the same tool and are left out);
- the receiver's transcript has the text in <cross-session-message
  from-name="..."> ... </cross-session-message>: in a user turn that starts
  "Another Claude session sent a message:" when the session was waiting, or
  in a queued_command attachment when it arrived while the session worked.

A message seen at both ends is shown once. Nothing here is written anywhere:
the list is read again from the transcripts after a restart.
"""

import calendar
import glob
import json
import os
import re
import time

RECEIVED = "Another Claude session sent a message:"
TAG = re.compile(r'<cross-session-message\b([^>]*)>\n?(.*?)\n?</cross-session-message>', re.S)
ATTR = re.compile(r'([\w-]+)="([^"]*)"')
SENT_MARK = "in that session's inbox"
MAX_LINE = 4 * 1024 * 1024  # longer lines are pasted files and tool output, never a message


def utc(iso):
    """Seconds since the epoch from a transcript's ISO time, which is UTC."""
    try:
        return float(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")))
    except (TypeError, ValueError):
        return 0.0


def key(text):
    """What a message is matched on at its two ends: its words, the first 300 characters."""
    return " ".join((text or "").split())[:300]


class Transcript:
    """One transcript file, read from where the last read stopped."""

    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.calls = {}  # SendMessage tool_use id -> its input, until its result is read
        self.sent = []
        self.received = []

    def read(self):
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size < self.offset:  # rewritten: read it again
            self.__init__(self.path)
        if size == self.offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        end = data.rfind(b"\n") + 1  # a line still being written waits for the next read
        self.offset += end
        for line in data[:end].splitlines():
            if len(line) <= MAX_LINE:
                self.take(line)

    def take(self, line):
        try:
            entry = json.loads(line)
        except ValueError:
            return
        if not isinstance(entry, dict) or entry.get("isCompactSummary"):
            return
        content = (entry.get("message") or {}).get("content")
        folder = os.path.basename((entry.get("cwd") or "").rstrip("/"))
        at = utc(entry.get("timestamp"))
        attached = entry.get("attachment")
        if isinstance(attached, dict) and attached.get("type") == "queued_command":
            self.got(received(attached.get("prompt"), queued=True), at, folder)
            return
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_use" and block.get("name") == "SendMessage":
                self.calls[block.get("id")] = block.get("input") or {}
            elif kind == "tool_result" and block.get("tool_use_id") in self.calls:
                asked = self.calls.pop(block["tool_use_id"])
                if SENT_MARK in result_text(block.get("content")):
                    self.sent.append({"at": at, "from": folder, "to": str(asked.get("to") or ""),
                                      "summary": str(asked.get("summary") or ""),
                                      "text": str(asked.get("message") or "")})
            elif kind == "text" and entry.get("type") == "user":
                self.got(received(block.get("text")), at, folder)

    def got(self, message, at, folder):
        if not message:
            return
        message.update(at=at, to=folder)
        same = (message["from"], key(message["text"]))
        if any((m["from"], key(m["text"])) == same for m in self.received):
            return  # one message, written at both its arrival and its reading
        self.received.append(message)


def result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text") or "" for b in content if isinstance(b, dict))
    return ""


def received(text, queued=False):
    """{"from": name, "text": ...} for a received cross-session message, else None."""
    if not isinstance(text, str):
        return None
    if not (text.lstrip().startswith("<cross-session-message") if queued else text.startswith(RECEIVED)):
        return None
    m = TAG.search(text)
    if not m:
        return None
    attrs = dict(ATTR.findall(m.group(1)))
    return {"from": attrs.get("from-name") or attrs.get("from") or "", "text": m.group(2)}


def pair(sent, got):
    """The messages, each once: matched on the text at both ends.

    Each is {"at", "from", "to", "summary", "text", "status"}: "read" when the
    receiving session has it, "sent" when only the sender's side is known.
    """
    left = {}
    for g in got:
        left.setdefault(key(g["text"]), []).append(g)
    out = []
    for s in sent:
        match = left.get(key(s["text"]))
        if match:
            g = match.pop(0)
            out.append(dict(s, to=g["to"] or s["to"], status="read", read=g["at"]))
        else:
            out.append(dict(s, status="sent"))
    for rest in left.values():
        for g in rest:
            out.append({"at": g["at"], "from": g["from"], "to": g["to"], "summary": "",
                        "text": g["text"], "status": "read", "read": g["at"]})
    # A resumed session's transcript starts with the old one's entries: the
    # same message, read in two files, is one message.
    once, seen = [], set()
    for m in sorted(out, key=lambda m: m["at"]):
        k = (m["at"], m["from"], key(m["text"]))
        if k not in seen:
            seen.add(k)
            once.append(m)
    return once


def roots(home):
    """The project folders of every Claude Code profile: ~/.claude and ~/.claude-NAME."""
    return [p for p in [os.path.join(home, ".claude", "projects")]
            + sorted(glob.glob(os.path.join(home, ".claude-*", "projects"))) if os.path.isdir(p)]


class Reader:
    """Every transcript changed within max_age seconds, read as it grows."""

    def __init__(self, home, max_age):
        self.home = home
        self.max_age = max_age
        self.files = {}

    def scan(self, now=None):
        now = time.time() if now is None else now
        seen = set()
        for root in roots(self.home):
            for path in glob.glob(os.path.join(root, "*", "*.jsonl")):  # sessions, not subagents
                try:
                    if now - os.path.getmtime(path) > self.max_age:
                        continue
                except OSError:
                    continue
                seen.add(path)
                t = self.files.get(path) or self.files.setdefault(path, Transcript(path))
                t.read()
        for gone in set(self.files) - seen:
            del self.files[gone]
        sent = [m for t in self.files.values() for m in t.sent if now - m["at"] <= self.max_age]
        got = [m for t in self.files.values() for m in t.received if now - m["at"] <= self.max_age]
        return pair(sent, got)
