"""python3 -m unittest discover tests"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent-relay"))
import claude_messages as cm  # noqa: E402

ASK = "Please open an issue for the missing slicer feature,\nthen tell me when it is merged."


def entry(kind, cwd, at, content=None, **more):
    e = {"type": kind, "cwd": cwd, "timestamp": at}
    if content is not None:
        e["message"] = {"role": "user" if kind == "user" else "assistant", "content": content}
    e.update(more)
    return json.dumps(e)


def send(cwd, at, to, text, result, n):
    return [entry("assistant", cwd, at, [{"type": "tool_use", "id": "t%d" % n, "name": "SendMessage",
                                          "input": {"to": to, "summary": "ask " + to, "message": text}}]),
            entry("user", cwd, at, [{"type": "tool_result", "tool_use_id": "t%d" % n,
                                     "content": [{"type": "text", "text": json.dumps({"message": result})}]}])]


def inbox(name, text):
    return '<cross-session-message from="uds:/tmp/cc-socks/1.sock" from-name="%s" from-mode="prompting">\n%s\n</cross-session-message>' % (name, text)


CROSS = "“ask” → Slicer (another Claude session on this machine; in that session's inbox, not yet read by its Claude)"
SUBAGENT = "Message queued for delivery to a0d1d424ffb90ee7f at its next tool round."


class Messages(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.now = time.time()
        self.iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(self.now - 60))

    def write(self, profile, project, lines, name="s.jsonl"):
        d = os.path.join(self.home, profile, "projects", project)
        os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
        with open(os.path.join(d, name), "a") as f:
            f.write("".join(l + "\n" for l in lines))
        return os.path.join(d, name)

    def test_a_message_seen_at_both_ends_is_shown_once_as_read(self):
        self.write(".claude-personal", "-stand", send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1))
        self.write(".claude", "-slicer", [entry("user", "/u/slAIser", self.iso,
                                                "Another Claude session sent a message:\n" + inbox("Stand", ASK) + "\nA reminder after.")])
        got = cm.Reader(self.home, 86400).scan(self.now)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["from"], got[0]["to"], got[0]["status"]), ("blackwing-stand", "slAIser", "read"))

    def test_a_message_that_arrived_while_the_session_worked_counts_as_read(self):
        self.write(".claude", "-stand", send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1))
        queued = {"type": "queued_command", "prompt": inbox("Stand", ASK)}
        self.write(".claude", "-slicer", [entry("attachment", "/u/slAIser", self.iso, attachment=queued),
                                         entry("attachment", "/u/slAIser", self.iso, attachment=queued)])
        got = cm.Reader(self.home, 86400).scan(self.now)
        self.assertEqual([(m["to"], m["status"]) for m in got], [("slAIser", "read")])

    def test_a_resumed_session_repeating_its_old_transcript_shows_each_message_once(self):
        lines = send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1)
        self.write(".claude", "-stand", lines, name="old.jsonl")
        self.write(".claude", "-stand", lines, name="resumed.jsonl")
        self.assertEqual(len(cm.Reader(self.home, 86400).scan(self.now)), 1)

    def test_one_not_received_yet_is_sent(self):
        self.write(".claude", "-stand", send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1))
        got = cm.Reader(self.home, 86400).scan(self.now)
        self.assertEqual([(m["to"], m["status"]) for m in got], [("Slicer", "sent")])

    def test_messages_to_and_from_its_own_subagents_are_left_out(self):
        self.write(".claude", "-stand", send("/u/blackwing-stand", self.iso, "a0d1d424ffb90ee7f", ASK, SUBAGENT, 1))
        self.write(".claude", "-stand", [entry("user", "/u/x", self.iso, "Another Claude session sent a message:\n" + inbox("x", "y"))],
                   name=os.path.join("s", "subagents", "agent-a.jsonl"))
        self.assertEqual(cm.Reader(self.home, 86400).scan(self.now), [])

    def test_a_summary_quoting_a_message_is_not_a_message(self):
        self.write(".claude", "-slicer", [entry("user", "/u/slAIser", self.iso,
                                                "Another Claude session sent a message:\n" + inbox("Stand", ASK),
                                                isCompactSummary=True)])
        self.assertEqual(cm.Reader(self.home, 86400).scan(self.now), [])

    def test_transcripts_are_read_as_they_grow_and_old_ones_are_skipped(self):
        r = cm.Reader(self.home, 86400)
        path = self.write(".claude", "-stand", send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1)[:1])
        self.assertEqual(r.scan(self.now), [])  # the call, its result not written yet
        self.write(".claude", "-stand", send("/u/blackwing-stand", self.iso, "Slicer", ASK, CROSS, 1)[1:])
        self.assertEqual(len(r.scan(self.now)), 1)
        os.utime(path, (self.now - 2 * 86400, self.now - 2 * 86400))
        self.assertEqual(r.scan(self.now), [])


if __name__ == "__main__":
    unittest.main()
