"""The leader's decision: three actions, checked before any of them can cause work."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import leader as leader_mod  # noqa: E402
from orchestrator.telegram.roster import load as load_roster  # noqa: E402


class ParseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roster = load_roster(tg_support.TEAM)

    def parse(self, raw, default="gemini"):
        return leader_mod.parse_decision(raw, self.roster, default)

    def test_a_reply(self):
        d = self.parse(json.dumps({"action": "reply", "reply": "تمام"}))
        self.assertEqual((d.action, d.reply), ("reply", "تمام"))

    def test_a_dispatch(self):
        d = self.parse(json.dumps({"action": "dispatch", "agent": "gemini",
                                   "prompt": "لخص المحاضرة"}))
        self.assertEqual((d.action, d.agent, d.prompt), ("dispatch", "gemini", "لخص المحاضرة"))

    def test_a_fenced_json_reply_is_accepted(self):
        raw = '```json\n{"action": "dispatch", "agent": "perplexity", "prompt": "دوّر"}\n```'
        self.assertEqual(self.parse(raw).agent, "perplexity")

    def test_prose_is_not_a_decision(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse("هبعت المهمة لـ Gemini")

    def test_an_unknown_action_is_refused(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse(json.dumps({"action": "execute", "prompt": "x"}))

    def test_an_empty_reply_is_refused(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse(json.dumps({"action": "reply", "reply": "  "}))

    def test_an_invented_agent_becomes_the_default_not_a_new_teammate(self):
        d = self.parse(json.dumps({"action": "dispatch", "agent": "claude",
                                   "prompt": "x"}))
        self.assertEqual(d.agent, "gemini")

    def test_the_leader_cannot_dispatch_to_itself(self):
        d = self.parse(json.dumps({"action": "dispatch", "agent": "leader", "prompt": "x"}))
        self.assertEqual(d.agent, "gemini")

    def test_an_agent_without_a_worker_is_refused(self):
        # Every listed agent has a worker now, so this uses a roster with one that does
        # not: the rule still holds, and it is the rule that matters.
        import tempfile
        doc = json.load(open(tg_support.TEAM))
        doc["agents"].append({"handle": "ghost", "name": "Ghost", "requires": ["ghost"],
                              "enabled": True, "served": False})
        d = tempfile.mkdtemp()
        path = os.path.join(d, "team.json")
        json.dump(doc, open(path, "w"))
        roster = load_roster(path)
        with self.assertRaises(leader_mod.LeaderError):
            leader_mod.parse_decision(
                json.dumps({"action": "dispatch", "agent": "ghost", "prompt": "x"}),
                roster, "gemini")

    def test_a_dispatch_without_a_prompt_is_refused(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse(json.dumps({"action": "dispatch", "agent": "gemini"}))

    def test_an_effect_is_staged_with_kind_and_target(self):
        d = self.parse(json.dumps({"action": "propose_effect", "kind": "email",
                                   "target": "moaz@example.com", "prompt": "ابعت الملخص",
                                   "agent": "gemini"}))
        self.assertEqual(d.action, "propose_effect")
        self.assertEqual(d.effect, {"kind": "email", "target": "moaz@example.com"})

    def test_an_unknown_effect_kind_is_refused(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse(json.dumps({"action": "propose_effect", "kind": "transfer",
                                   "target": "x", "prompt": "x"}))

    def test_an_effect_without_a_target_is_refused(self):
        with self.assertRaises(leader_mod.LeaderError):
            self.parse(json.dumps({"action": "propose_effect", "kind": "payment",
                                   "prompt": "x"}))


class LeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roster = load_roster(tg_support.TEAM)

    def leader(self, generate=None, default="gemini"):
        return leader_mod.Leader(self.roster, generate=generate, default_agent=default)

    def test_without_a_model_it_dispatches_and_says_why(self):
        d = self.leader().decide("لخص المحاضرة")
        self.assertEqual((d.action, d.agent, d.prompt), ("dispatch", "gemini", "لخص المحاضرة"))
        self.assertIn("no leader model", d.note)

    def test_with_a_model_it_uses_the_decision(self):
        calls = []

        def generate(prompt):
            calls.append(prompt)
            return json.dumps({"action": "dispatch", "agent": "perplexity", "prompt": "دوّر"})

        d = self.leader(generate).decide("دوّر على حكم")
        self.assertEqual((d.agent, d.prompt), ("perplexity", "دوّر"))
        self.assertFalse(d.note)
        self.assertIn("دوّر على حكم", calls[0])

    def test_the_prompt_carries_the_soul_and_the_team(self):
        calls = []

        def generate(prompt):
            calls.append(prompt)
            return json.dumps({"action": "reply", "reply": "تمام"})

        self.leader(generate).decide("إيه أخبارك")
        prompt = calls[0]
        self.assertIn("leader", prompt.lower())
        self.assertIn("@gemini", prompt)
        # every listed agent is in the prompt, served or not
        for handle in ("@gemini", "@chatgpt", "@perplexity", "@manus", "@opencode"):
            self.assertIn(handle, prompt)

    def test_a_model_that_raises_falls_back_and_reports_it(self):
        def generate(prompt):
            raise RuntimeError("quota")

        d = self.leader(generate).decide("لخص")
        self.assertEqual(d.action, "dispatch")
        self.assertIn("failed", d.note)

    def test_a_model_that_rambles_falls_back_and_reports_it(self):
        d = self.leader(lambda p: "هعملك اللي طلبته").decide("لخص")
        self.assertEqual(d.action, "dispatch")
        self.assertIn("JSON", d.note)

    def test_a_reply_decision_causes_no_task(self):
        d = self.leader(lambda p: json.dumps({"action": "reply", "reply": "الفريق ٤"})).decide("كام واحد")
        self.assertEqual(d.action, "reply")

    def test_with_no_usable_agent_it_says_so_instead_of_queueing(self):
        from orchestrator.telegram.roster import Agent, Roster
        lonely = Roster([Agent("leader", "القائد", is_leader=True),
                         Agent("gemini", "G", enabled=False)], leader_handle="leader")
        leader = leader_mod.Leader(lonely, generate=None)
        d = leader.decide("لخص")
        self.assertEqual(d.action, "reply")
        self.assertIn("وكيل", d.reply)

    def test_empty_text_is_answered_not_dispatched(self):
        self.assertEqual(self.leader().decide("   ").action, "reply")


if __name__ == "__main__":
    unittest.main()
