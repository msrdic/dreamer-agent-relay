"""Agent Relay: agents in different windows send each other messages.

A Dreamer process app (docs/app-protocol.md in Dreamer) that runs with no
pane. `relay send` (bin/relay) hands it a message on the loopback address;
it keeps the message in a queue on disk, and once a second looks at the
agent it is for. When that agent is idle at an empty prompt, the relay
leases its pane, looks once more, pastes the message, and presses Enter.
You typing there revokes the lease, and the relay stops at once.

Python's standard library only. The rules are in relay.py.
"""

import base64
import hmac
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True  # no cache files in the installed package
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claude_messages  # noqa: E402
import relay  # noqa: E402

APP_ID = "msrdic.agent-relay"
PORT = 47632
HOME_DIR = os.path.realpath(os.path.expanduser("~"))
# The queue and the token are state, not settings: never in Dreamer's
# configuration directory, which is saved and published with your setup.
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME_DIR, ".local", "state"),
                     "dreamer-agent-relay")
QUEUE = os.path.join(STATE, "queue.json")
TOKEN = os.path.join(STATE, "token")
# Run by Dreamer for real, not replayed by `dream app test` (which sets no
# runtime directory): only then the queue, the endpoint, and typing.
LIVE = [bool(os.environ.get("DREAMER_RUNTIME_DIR"))]
POLL_S = 1.0
CLAUDE_EVERY_S = 15.0  # how often Claude Code's transcripts are read for its own messages
PASTE_SETTLE_S = 0.4  # between pasting a message and pressing Enter

# ---- Talking to Dreamer --------------------------------------------------------------

out_lock = threading.Lock()
calls = {}
call_ids = [0]


def send(message):
    with out_lock:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class Refused(RuntimeError):
    def __init__(self, error):
        self.code = error.get("code")
        super().__init__(error.get("message") or "refused")


def call(method, params=None):
    """One API method's result; raises Refused, or RuntimeError when unanswered."""
    with out_lock:
        call_ids[0] += 1
        n = call_ids[0]
    waiting = calls[n] = [threading.Event(), None]
    send({"type": "call", "id": n, "method": method, "params": params or {}})
    answered = waiting[0].wait(5)
    calls.pop(n, None)
    if not answered:
        raise RuntimeError("Dreamer did not answer %s" % method)
    answer = waiting[1] or {}
    if answer.get("error"):
        raise Refused(answer["error"])
    return answer.get("result") or {}


# ---- Folders Dreamer does not know -------------------------------------------------

def folder_of_process(pid, cache={}):
    """The last name of the folder a process works in, from the system: for a
    pane whose program never said (Claude Code), after Dreamer restarted."""
    if not pid:
        return ""
    hit = cache.get(pid)
    if hit and time.time() - hit[1] < 30:
        return hit[0]
    folder = None
    try:
        folder = os.readlink("/proc/%d/cwd" % pid)  # Linux
    except OSError:
        try:
            r = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"],
                               capture_output=True, timeout=3)
            folder = next((l[1:] for l in r.stdout.decode("utf-8", "replace").splitlines()
                           if l.startswith("n")), None)
        except (OSError, subprocess.TimeoutExpired):
            pass
    name = relay.folder_name(folder) if folder else ""
    cache[pid] = (name, time.time())
    return name


# ---- State -----------------------------------------------------------------------------

lock = threading.Lock()
queue = []  # the messages, as relay.new_message makes them
known = {"agents": [], "terminals": {}, "at": 0.0}  # the last look at the panes
last_typed = {}  # pane -> when a message was typed there
problem = [None]  # why the relay cannot work, in words
claude_seen = []  # messages Claude Code sessions sent each other with its own tool
claude_reader = claude_messages.Reader(HOME_DIR, relay.EXPIRE_S)


def read_claude():
    """Read Claude Code's own messages again. Returns whether the list changed."""
    try:
        found = claude_reader.scan()
    except OSError:
        return False
    with lock:
        if found == claude_seen:
            return False
        claude_seen[:] = found
    return True


def look():
    """Read which agents there are, and remember it."""
    topology = call("tmux.topology")
    terminals = call("terminal.list").get("terminals") or []
    pids = {p["id"]: p.get("pid") for p in topology.get("panes") or []}
    found = relay.agents(topology, terminals)
    for a in found:
        if not a["folder"]:
            a["folder"] = folder_of_process(pids.get(a["pane"]))
    with lock:
        known["agents"] = found
        known["terminals"] = {t["pane"]: t for t in terminals}
        known["at"] = time.time()
    return found


def screen(pane):
    return [l.rstrip() for l in call("terminal.read", {"pane": pane}).get("lines") or []]


def ready(msg):
    """(ready, why not) for message msg's agent, from its screen now."""
    pane = msg["to"]["pane"]
    with lock:
        t = known["terminals"].get(pane)
        agent = next((a for a in known["agents"] if a["pane"] == pane), None)
    if not t or not agent:
        return False, "gone"
    lines = screen(pane) if agent["agent"] in ("claude", "codex") else []
    return relay.readiness(agent["agent"], lines, t.get("title") or "", t.get("quiet_ms"))


def type_in(msg):
    """Lease the pane, look once more, paste the message, press Enter.
    Returns (delivered, why not)."""
    pane = msg["to"]["pane"]
    lease = call("leases.acquire", {"pane": pane, "ttl_ms": 15000})
    try:
        ok, why = ready(msg)  # what you typed before the lease is on screen now
        if not ok:
            return False, why
        data = base64.b64encode(relay.message_text(msg).encode()).decode()
        call("terminal.input", {"pane": pane, "lease": lease["id"],
                                "event": {"paste": {"data": data, "more": False, "id": int(time.time() * 1000)}}})
        time.sleep(PASTE_SETTLE_S)
        call("terminal.input", {"pane": pane, "lease": lease["id"],
                                "event": {"key": {"key": "Enter", "mods": 0, "held": False}}})
        return True, ""
    finally:
        try:
            call("leases.release", {"id": lease["id"]})
        except (Refused, RuntimeError):
            pass


def deliver():
    """Try each message that is due. Returns whether anything changed."""
    now = time.time()
    with lock:
        due = relay.due(queue, now, last_typed)
    changed = False
    for m in due:
        with lock:
            alive = any(a["pane"] == m["to"]["pane"] for a in known["agents"])
        if not alive:
            with lock:
                m["status"], m["why"] = relay.FAILED, "the agent in %%%d is gone" % m["to"]["pane"]
            changed = True
            continue
        try:
            ok, why = ready(m)
            if ok:
                ok, why = type_in(m)
        except Refused as e:
            ok, why = False, "Dreamer refused: %s" % e
        except RuntimeError as e:
            ok, why = False, str(e)
        with lock:
            if ok:
                m["status"], m["why"], m["delivered"] = relay.DELIVERED, "", time.time()
                last_typed[m["to"]["pane"]] = time.time()
                changed = True
            elif m["why"] != "waiting: " + why:
                m["why"] = "waiting: " + why
                changed = True
    return changed


def keep():
    if not LIVE[0]:
        return
    with lock:
        queue[:] = relay.trim(queue)
        snapshot = list(queue)
    relay.save(QUEUE, snapshot)


def follower():
    read_at = 0.0
    while True:
        try:
            look()
            changed = deliver()
            problem[0] = None
        except (Refused, RuntimeError) as e:
            changed, problem[0] = True, "Cannot read Dreamer: %s" % e
        if time.time() - read_at >= CLAUDE_EVERY_S:
            read_at = time.time()
            if read_claude():
                publish()
        if changed:
            keep()
            publish()
        time.sleep(POLL_S)


# ---- The view: dream app view <instance> ------------------------------------------------

shown = [None]


MARKS = {relay.PENDING: "…", relay.DELIVERED: "✓", relay.FAILED: "✗", relay.EXPIRED: "✗"}


def describe(m):
    """One row, narrow enough for a side panel: ✓ 23:00 grunt → slAIser"""
    s = m.get("sender") or {}
    frm = s.get("window") or ("%%%d" % s["pane"] if s.get("pane") is not None else "shell")
    to = m["to"].get("window") or "%%%d" % m["to"]["pane"]
    when = time.strftime("%H:%M", time.localtime(m["delivered"] or m["created"]))
    return "%s %s %s → %s" % (MARKS.get(m["status"], "?"), when, frm, to)


CLAUDE_MARKS = {"read": "✓", "sent": "…"}


def window_of(folder, windows):
    """The window of the agent working in folder, else the folder; a socket
    address (a session Claude Code named no other way) as "a session"."""
    if folder.startswith("uds:"):
        return "a session"
    return windows.get(folder) or folder or "?"


def describe_claude(m, windows):
    """One row for a message Claude Code sent with its own tool: ✓ 00:44 nephronomics → deyta-term ·cc"""
    when = time.strftime("%H:%M", time.localtime(m["at"]))
    return "%s %s %s → %s ·cc" % (CLAUDE_MARKS.get(m["status"], "?"), when,
                                  window_of(m["from"], windows), window_of(m["to"], windows))


def tree():
    with lock:
        windows = {}
        for a in known["agents"]:
            if a.get("folder") and a.get("window"):
                windows.setdefault(a["folder"], a["window"])
        rows = [(m["created"], "m" + m["id"], describe(m)) for m in queue]
        rows += [(m["at"], "c%d-%s" % (m["at"], m["from"]), describe_claude(m, windows))
                 for m in claude_seen]
        waiting = [m for m in queue if m["status"] == relay.PENDING]
    head = problem[0] or ("Relay · %d waiting" % len(waiting) if waiting else "Relay · nothing waiting")
    children = [{"key": "head", "type": "text", "text": head}]
    if waiting:
        m = min(waiting, key=lambda m: m["created"])
        children.append({"key": "why", "type": "text",
                         "text": "%s: %s" % (m["to"].get("window") or "?", m["why"] or "waiting")})
    rows = [{"key": k, "type": "item", "cells": [text]}
            for _, k, text in sorted(rows, key=lambda r: r[0], reverse=True)[:50]]
    if rows:
        children.append({"key": "messages", "type": "list", "title": "Messages", "children": rows})
    else:
        children.append({"key": "none", "type": "text",
                         "text": "No messages yet. Agents send with: relay send WINDOW \"…\""})
    return {"title": "Agent Relay", "status": "",
            "root": {"key": "main", "type": "column", "children": children}}


def publish(whole=False):
    new = tree()
    with out_lock:
        old, shown[0] = shown[0], new
    if whole or old is None:
        send({"type": "view", "tree": new})
    elif old["root"] != new["root"]:
        send({"type": "patch", "ops": [{"op": "root", "node": new["root"]}]})


# ---- The loopback endpoint bin/relay talks to ------------------------------------------

def token():
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    try:
        with open(TOKEN) as f:
            t = f.read().strip()
        if t:
            return t
    except OSError:
        pass
    t = secrets.token_hex(16)
    fd = os.open(TOKEN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(t)
    return t


SECRET = None


class Endpoint(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # stdout is the protocol; stay quiet

    def reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Asked for by this address (no DNS rebinding), not by a web page
        (no Origin), with the token only the user can read."""
        if self.headers.get("Host") != "127.0.0.1:%d" % PORT or self.headers.get("Origin"):
            return False
        given = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(given, SECRET)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"app": APP_ID})
        if not self.allowed():
            return self.reply(403, {"error": "not allowed"})
        if self.path == "/agents":
            return self.reply(200, {"agents": look()})
        if self.path == "/messages":
            with lock:
                return self.reply(200, {"messages": list(queue), "claude": list(claude_seen)})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.allowed():
            return self.reply(403, {"error": "not allowed"})
        if self.path != "/send":
            return self.reply(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 256 * 1024)) or b"{}")
            text, target, frm = body["text"], str(body["to"]), body.get("from")
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "send {\"to\": TARGET, \"text\": MESSAGE, \"from\": PANE}"})
        if not isinstance(text, str) or not text.strip():
            return self.reply(400, {"error": "the message is empty"})
        try:
            found = look()
            to = relay.resolve(target, found)
        except relay.Ambiguous as e:
            return self.reply(409, {"error": str(e), "matches": e.matches})
        except LookupError as e:
            return self.reply(404, {"error": str(e), "agents": known["agents"]})
        except (Refused, RuntimeError) as e:
            return self.reply(503, {"error": "Cannot read Dreamer: %s" % e})
        sender = next((dict(a) for a in found if a["pane"] == frm), None) if isinstance(frm, int) else None
        if sender is None and isinstance(frm, int):
            sender = {"pane": frm}
        if sender and sender.get("pane") == to["pane"]:
            return self.reply(400, {"error": "that is your own pane"})
        msg = relay.new_message(text, dict(to), sender)
        with lock:
            queue.append(msg)
        keep()
        publish()
        self.reply(200, {"message": msg})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve():
    while True:
        try:
            srv = Server(("127.0.0.1", PORT), Endpoint)
        except OSError:
            problem[0] = "Port %d is taken: is another relay running? (dream app ps)" % PORT
            publish()
            time.sleep(5)
            continue
        srv.serve_forever()


# ---- Main -----------------------------------------------------------------------------

def main():
    global SECRET
    hello = json.loads(sys.stdin.readline() or "{}")
    if hello.get("type") != "hello":
        sys.exit("expected hello first")
    send({"type": "hello", "protocol": 1, "name": "agent-relay"})
    if LIVE[0]:
        SECRET = token()
        queue[:] = relay.load(QUEUE)
    publish(whole=True)
    if LIVE[0]:
        threading.Thread(target=serve, daemon=True).start()
        threading.Thread(target=follower, daemon=True).start()
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        t = m.get("type")
        if t == "result":
            w = calls.get(m.get("id"))
            if w:
                w[1] = m
                w[0].set()
        elif t == "resync":
            publish(whole=True)


if __name__ == "__main__":
    main()
