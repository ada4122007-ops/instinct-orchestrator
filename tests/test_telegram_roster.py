"""The roster is data, and bad data is refused rather than half-loaded."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import roster as roster_mod  # noqa: E402


class TeamFileTests(unittest.TestCase):
    def test_the_shipped_team_loads(self):
        team = roster_mod.load(tg_support.TEAM)
        self.assertEqual(team.leader_handle, "leader")
        self.assertEqual(team.leader.name, "القائد")
        self.assertIn("gemini", team.agents)
        self.assertIn("chatgpt", team.agents)

    def test_the_leader_is_not_dispatched_to(self):
        team = roster_mod.load(tg_support.TEAM)
        self.assertTrue(team.leader.is_leader)
        self.assertNotIn(team.leader.handle, [a.handle for a in team.enabled_agents()
                                              if not a.is_leader])

    def test_each_agent_carries_the_capability_its_work_needs(self):
        team = roster_mod.load(tg_support.TEAM)
        self.assertEqual(team.get("gemini").requires, ["llm"])
        self.assertEqual(team.get("chatgpt").requires, ["chatgpt"])

    def test_every_listed_agent_has_a_worker(self):
        # All five are served: gemini and perplexity by the model worker, chatgpt by
        # an open OpenAI model on Cloudflare, manus by the read-only web agent, and
        # opencode by the opencode CLI.
        team = roster_mod.load(tg_support.TEAM)
        for handle in ("gemini", "perplexity", "chatgpt", "manus", "opencode"):
            agent = team.get(handle)
            self.assertTrue(agent.enabled, handle)
            self.assertTrue(agent.served, handle)

    def test_the_soul_is_read_from_disk(self):
        team = roster_mod.load(tg_support.TEAM)
        soul = team.leader.soul_text(team.base_dir)
        self.assertIn("leader", soul.lower())
        self.assertIn("Egypt", soul)

    def test_a_missing_soul_is_empty_not_an_exception(self):
        team = roster_mod.load(tg_support.TEAM)
        agent = team.get("gemini")
        agent.soul = os.path.join(team.base_dir, "agents", "souls", "nope.md")
        self.assertEqual(agent.soul_text(team.base_dir), "")

    def test_describe_names_every_agent(self):
        team = roster_mod.load(tg_support.TEAM)
        text = team.describe()
        for handle in ("leader", "gemini", "chatgpt", "perplexity", "manus"):
            self.assertIn("@" + handle, text)

    def test_describe_flags_an_agent_nobody_serves(self):
        # The flag still exists for a roster that carries one: it names the missing
        # capability instead of presenting the agent as working.
        import json as _json
        import tempfile
        doc = _json.load(open(tg_support.TEAM))
        doc["agents"].append({"handle": "ghost", "name": "Ghost", "requires": ["ghost"],
                              "enabled": True, "served": False})
        d = tempfile.mkdtemp()
        path = os.path.join(d, "team.json")
        _json.dump(doc, open(path, "w"))
        text = roster_mod.load(path).describe()
        self.assertIn("مش متوصل", text)
        self.assertIn("مفيش worker للقدرة ghost", text)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, doc):
        path = os.path.join(self.dir, "team.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return path

    def doc(self, **over):
        base = {"leader": {"handle": "leader", "name": "القائد", "requires": ["llm"]},
                "agents": [{"handle": "gemini", "name": "Gemini", "requires": ["llm"]}]}
        base.update(over)
        return base

    def test_a_duplicate_handle_is_refused(self):
        path = self.write(self.doc(agents=[
            {"handle": "gemini", "name": "A", "requires": ["llm"]},
            {"handle": "gemini", "name": "B", "requires": ["llm"]}]))
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_an_alias_claimed_twice_is_refused(self):
        path = self.write(self.doc(agents=[
            {"handle": "gemini", "name": "A", "requires": ["llm"], "aliases": ["شات"]},
            {"handle": "chatgpt", "name": "B", "requires": ["llm"], "aliases": ["شات"]}]))
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_a_bad_handle_is_refused(self):
        path = self.write(self.doc(agents=[{"handle": "Gemini Bot!", "name": "G",
                                            "requires": ["llm"]}]))
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_a_missing_leader_is_refused(self):
        path = self.write({"agents": [{"handle": "gemini", "name": "G", "requires": ["llm"]}]})
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_a_leader_handle_that_is_not_in_the_roster_is_refused(self):
        agent = roster_mod.Agent("gemini", "G")
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.Roster([agent], leader_handle="nobody")

    def test_capabilities_must_be_a_list_not_a_string(self):
        path = self.write(self.doc(agents=[{"handle": "gemini", "name": "G",
                                            "requires": "llm"}]))
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_an_empty_capability_list_is_refused(self):
        path = self.write(self.doc(agents=[{"handle": "gemini", "name": "G",
                                            "requires": []}]))
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_a_roster_that_is_not_json_is_refused(self):
        path = os.path.join(self.dir, "team.json")
        with open(path, "w") as f:
            f.write("{not json")
        with self.assertRaises(roster_mod.RosterError):
            roster_mod.load(path)

    def test_a_relative_soul_resolves_against_the_roster_directory(self):
        os.makedirs(os.path.join(self.dir, "agents", "souls"))
        with open(os.path.join(self.dir, "agents", "souls", "leader.md"), "w") as f:
            f.write("I am the leader.")
        path = self.write(self.doc(leader={"handle": "leader", "name": "L",
                                           "requires": ["llm"], "soul": "agents/souls/leader.md"}))
        team = roster_mod.load(path)
        self.assertEqual(team.leader.soul_text(team.base_dir), "I am the leader.")


if __name__ == "__main__":
    unittest.main()
