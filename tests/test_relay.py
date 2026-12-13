"""python3 -m unittest discover tests"""
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent-relay"))
import relay  # noqa: E402

RULE = "─" * 40
STATUS = "  ~/code/slAIser  ◆ Opus"


def claude(*bottom):
    return ["⏺ Done.", ""] + list(bottom)


IDLE_EMPTY = claude(RULE, "❯ ", RULE, STATUS)
IDLE_TYPED = claude(RULE, "❯ half a sentence you were writing", RULE, STATUS)
WORKING = claude("✻ Thinking… (3s · ↓ 1k tokens)", "", RULE, "❯ ", RULE,
                 "  ⏵⏵ auto mode on · esc to interrupt")
QUESTION = claude(RULE, " Which one?", "", "❯ 1. This", "  2. That", "",
                  "  ↑/↓ to navigate · enter to select · esc to cancel")

TOPOLOGY = {
    "sessions": [{"name": "Mac", "windows": [21, 23]}],
    "windows": [{"id": 21, "name": "blackwing stand"}, {"id": 23, "name": "slAIser"}],
}
TERMINALS = [
    {"pane": 47, "window": 21, "command": "2.1.346", "title": "✳ Stand", "cwd": "file://m/Users/u/code/blackwing-pencil-stand"},
    {"pane": 52, "window": 21, "command": "dreamer-termapp", "title": ""},
    {"pane": 53, "window": 23, "command": "2.1.346", "title": "✳ Slicer"},
    {"pane": 54, "window": 23, "command": "zsh", "title": ""},
]


class Agents(unittest.TestCase):
    def test_only_agents_are_listed(self):
        found = relay.agents(TOPOLOGY, TERMINALS, folders={53: "slAIser"})
        self.assertEqual([(a["pane"], a["window"], a["folder"]) for a in found],
                         [(47, "blackwing stand", "blackwing-pencil-stand"), (53, "slAIser", "slAIser")])

    def test_a_target_by_window_folder_or_pane(self):
        found = relay.agents(TOPOLOGY, TERMINALS, folders={53: "slAIser"})
        self.assertEqual(relay.resolve("slaiser", found)["pane"], 53)
        self.assertEqual(relay.resolve("blackwing-pencil-stand", found)["pane"], 47)
        self.assertEqual(relay.resolve("%47", found)["pane"], 47)
        self.assertEqual(relay.resolve("53", found)["pane"], 53)
        self.assertEqual(relay.resolve("blackwing", found)["pane"], 47, "part of a name")
        with self.assertRaises(LookupError):
            relay.resolve("orbz", found)
        with self.assertRaises(LookupError):
            relay.resolve("%54", found)

    def test_two_agents_in_one_window_need_a_pane(self):
        found = relay.agents(TOPOLOGY, TERMINALS + [
            {"pane": 60, "window": 23, "command": "codex", "title": ""}], folders={53: "slAIser"})
        with self.assertRaises(relay.Ambiguous) as e:
            relay.resolve("slAIser", found)
        self.assertIn("%60", str(e.exception))


class Readiness(unittest.TestCase):
    def test_claude_idle_at_an_empty_prompt(self):
        self.assertEqual(relay.readiness("claude", IDLE_EMPTY, "✳ Slicer", 0), (True, ""))

    def test_never_over_what_you_typed(self):
        self.assertEqual(relay.readiness("claude", IDLE_TYPED, "✳ Slicer", 99999),
                         (False, "something is typed at its prompt"))

    def test_not_while_working_or_asking(self):
        self.assertFalse(relay.readiness("claude", WORKING, "✳ Slicer", 0)[0])
        self.assertEqual(relay.readiness("claude", QUESTION, "✳ Slicer", 0)[1],
                         "it waits for an answer from you")
        self.assertFalse(relay.readiness("claude", IDLE_EMPTY, "◐ Slicer", 0)[0], "spinner title")

    def test_codex_prompt(self):
        idle = ["• Done.", "", "› ", "", "  ? for shortcuts"]
        self.assertEqual(relay.readiness("codex", idle, "", 0), (True, ""))
        typed = ["• Done.", "", "› fix the", "", "  ? for shortcuts"]
        self.assertFalse(relay.readiness("codex", typed, "", 0)[0])

    def test_other_agents_when_quiet(self):
        self.assertFalse(relay.readiness("pi", [], "", 2000)[0])
        self.assertTrue(relay.readiness("pi", [], "", relay.QUIET_MS)[0])


class Text(unittest.TestCase):
    def test_says_who_and_how_to_answer(self):
        m = relay.new_message("Add support for the K1C's arc moves.", {"pane": 53},
                              {"pane": 47, "agent": "claude", "window": "blackwing stand",
                               "folder": "blackwing-pencil-stand"})
        text = relay.message_text(m)
        self.assertTrue(text.startswith('Message from the claude agent in window "blackwing stand" (pane %47'))
        self.assertIn("Add support for the K1C's arc moves.", text)
        self.assertTrue(text.endswith('To answer, run: relay send %47 "<your answer>"'))

    def test_from_a_shell(self):
        text = relay.message_text(relay.new_message("hi", {"pane": 53}, None))
        self.assertTrue(text.startswith("Message sent with relay from a shell:"))
        self.assertNotIn("To answer", text)


class Queue(unittest.TestCase):
    def test_oldest_first_one_per_pane_after_a_pause(self):
        a = relay.new_message("one", {"pane": 53}, None, now=100)
        b = relay.new_message("two", {"pane": 53}, None, now=101)
        c = relay.new_message("three", {"pane": 47}, None, now=102)
        self.assertEqual(relay.due([b, c, a], 200, {}), [a, c])
        self.assertEqual(relay.due([a, b, c], 200, {53: 195}), [c], "typed into %53 5 s ago")

    def test_expires_after_a_day(self):
        a = relay.new_message("old", {"pane": 53}, None, now=0)
        self.assertEqual(relay.due([a], relay.EXPIRE_S + 1, {}), [])
        self.assertEqual(a["status"], relay.EXPIRED)

    def test_trim_keeps_pending(self):
        old = [dict(relay.new_message(str(i), {"pane": 1}, None, now=i), status=relay.DELIVERED) for i in range(10)]
        wait = relay.new_message("wait", {"pane": 1}, None, now=0)
        kept = relay.trim(old + [wait], keep=4)
        self.assertIn(wait, kept)
        self.assertEqual([m["text"] for m in kept if m is not wait], ["7", "8", "9"])

    def test_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "q.json")
            self.assertEqual(relay.load(p), [])
            q = [relay.new_message("x", {"pane": 1}, None)]
            relay.save(p, q)
            self.assertEqual(relay.load(p), q)


if __name__ == "__main__":
    unittest.main()
