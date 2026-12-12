"""Tool skills: the description of each outside tool, and how the leader uses it.

The owner asked for one file per tool - what it does, when the leader reaches for it,
what it needs from him, and whether it runs by API or in a browser - and for the
leader to choose by the task rather than by the order of a list. These tests hold the
data honest (every file complete, nothing claimed ready that is not) and hold the
wiring: the leader sees the index, and the agent that gets the task gets the skill.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import skills as skills_mod  # noqa: E402
from orchestrator.telegram import leader as leader_mod  # noqa: E402
from orchestrator.telegram import roster as roster_mod  # noqa: E402
from orchestrator.telegram.bridge import Bridge, State  # noqa: E402

SKILLS_DIR = os.path.join(tg_support.REPO, "agents", "skills")

# The twenty tools the owner sent, by the id each file must carry.
WANTED = [
    "recraft", "napkin", "flora", "wispr-flow", "granola", "tana", "hedra", "claude",
    "canva-ai", "gemini", "chatgpt", "genspark", "grok", "perplexity", "notebooklm",
    "gamma", "cursor", "elevenlabs", "n8n", "make",
    # added after the keys were tested: the voice path the room can actually run
    "groq-whisper", "groq-tts",
    # added 2026-12-11 after testing the free alternatives for real
    "edge-tts", "github-models", "mistral", "cerebras", "deepseek",
    "cloudflare-workers-ai", "cohere", "opencode",
]


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.skills = skills_mod.load(SKILLS_DIR)

    def test_every_tool_the_owner_sent_has_a_file(self):
        self.assertEqual(sorted(s.id for s in self.skills), sorted(WANTED))

    def test_each_file_answers_the_four_questions(self):
        for skill in self.skills:
            self.assertTrue(skill.what, skill.id)
            self.assertTrue(skill.use_when, skill.id)
            self.assertTrue(skill.needs_from_user, skill.id)
            self.assertIn(skill.execution, skills_mod.EXECUTIONS, skill.id)
            self.assertIn(skill.status, skills_mod.STATUSES, skill.id)

    def test_only_a_tool_with_a_key_in_this_repository_is_ready(self):
        ready = sorted(s.id for s in self.skills if s.status == "ready")
        # Gemini is the room's own model and Groq's Whisper is the one other key that
        # answers today. Nothing else has a working key, and no file may claim it does.
        self.assertEqual(ready, ["cloudflare-workers-ai", "edge-tts", "gemini", "groq-whisper", "opencode"])

    def test_a_tool_that_needs_a_key_says_so_and_names_it(self):
        for skill in self.skills:
            if skill.status == "needs_key":
                self.assertTrue(skill.api and skill.api != "none", skill.id)
                self.assertIn("needs_key", skill.body, skill.id)

    def test_a_browser_tool_does_not_claim_an_api_it_does_not_have(self):
        for skill in self.skills:
            if skill.execution == "browser":
                self.assertIn(skill.status, ("needs_connection", "owner_only"), skill.id)

    def test_the_index_is_one_line_per_tool(self):
        lines = self.skills.describe().splitlines()
        self.assertEqual(len(lines), len(self.skills))
        self.assertTrue(lines[0].startswith("- "))
        self.assertIn("Use when:", lines[0])

    def test_a_name_resolves_and_a_near_miss_does_not(self):
        self.assertEqual(self.skills.resolve("napkin"), "napkin")
        self.assertEqual(self.skills.resolve("Napkin AI"), "napkin")
        self.assertEqual(self.skills.resolve("@Gemini"), "gemini")
        self.assertIsNone(self.skills.resolve("napkin-ai-2"))
        self.assertIsNone(self.skills.resolve(""))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_a_missing_directory_is_empty_not_an_error(self):
        loaded = skills_mod.load(os.path.join(self.dir, "nope"))
        self.assertEqual(len(loaded), 0)
        self.assertEqual(loaded.describe(), "")

    def test_a_file_without_frontmatter_is_refused_by_name(self):
        self.write("xy.md", "just prose\n")
        with self.assertRaises(skills_mod.SkillError) as ctx:
            skills_mod.load(self.dir)
        self.assertIn("xy.md", str(ctx.exception))

    def test_an_unknown_execution_is_refused(self):
        path = self.write("xy.md", "---\nid: xy\nname: X\nwhat: w\nuse_when: u\n"
                                 "needs_from_user: n\nexecution: telepathy\nstatus: ready\n---\n")
        with self.assertRaises(skills_mod.SkillError) as ctx:
            skills_mod.load(self.dir)
        self.assertIn("telepathy", str(ctx.exception))
        self.assertIn(os.path.basename(path), str(ctx.exception))

    def test_an_unknown_status_is_refused(self):
        self.write("xy.md", "---\nid: xy\nname: X\nwhat: w\nuse_when: u\n"
                           "needs_from_user: n\nexecution: api\nstatus: maybe\n---\n")
        with self.assertRaises(skills_mod.SkillError):
            skills_mod.load(self.dir)

    def test_a_missing_field_is_named(self):
        self.write("xy.md", "---\nid: xy\nname: X\nwhat: w\nexecution: api\nstatus: ready\n---\n")
        with self.assertRaises(skills_mod.SkillError) as ctx:
            skills_mod.load(self.dir)
        self.assertIn("use_when", str(ctx.exception))

    def test_the_id_must_match_the_file_name(self):
        self.write("yy.md", "---\nid: xy\nname: X\nwhat: w\nuse_when: u\n"
                           "needs_from_user: n\nexecution: api\nstatus: ready\n---\n")
        with self.assertRaises(skills_mod.SkillError) as ctx:
            skills_mod.load(self.dir)
        self.assertIn("does not match", str(ctx.exception))


class LeaderPromptTests(unittest.TestCase):
    def setUp(self):
        self.skills = skills_mod.load(SKILLS_DIR)
        self.team = roster_mod.load(tg_support.TEAM)

    def test_the_leader_sees_the_tools_and_the_rule_to_choose_by_task(self):
        prompt = leader_mod.build_prompt("عايز إنفوجرافيك عن الهرمونات", self.team,
                                         "SOUL", "", self.skills)
        self.assertIn("TOOL SKILLS", prompt)
        self.assertIn("napkin", prompt)
        self.assertIn("elevenlabs", prompt)
        self.assertIn("Choose by the task, not by the order", prompt)
        self.assertIn("never\n claim the tool did something".replace("\n ", " "), prompt)

    def test_the_owner_message_survives_a_full_skills_index(self):
        message = "م" * 40000
        prompt = leader_mod.build_prompt(message, self.team, "SOUL" * 500, "",
                                         self.skills)
        self.assertLessEqual(len(prompt), leader_mod.LEADER_MAX_CHARS)
        self.assertIn("TOOL SKILLS", prompt)
        self.assertIn("OWNER'S MESSAGE", prompt)
        self.assertIn("م", prompt.split("OWNER'S MESSAGE", 1)[1])

    def test_no_skills_means_no_section(self):
        prompt = leader_mod.build_prompt("سؤال", self.team, "SOUL", "")
        self.assertNotIn("TOOL SKILLS", prompt)

    def test_a_dispatch_can_name_a_tool(self):
        raw = '{"action": "dispatch", "agent": "gemini", "prompt": "اعمل الفيديو",' \
              ' "skill": "elevenlabs"}'
        decision = leader_mod.parse_decision(raw, self.team, "gemini", self.skills)
        self.assertEqual(decision.skill, "elevenlabs")

    def test_an_unknown_tool_is_dropped_not_invented(self):
        raw = '{"action": "dispatch", "agent": "gemini", "prompt": "x", "skill": "midjourney"}'
        decision = leader_mod.parse_decision(raw, self.team, "gemini", self.skills)
        self.assertIsNone(decision.skill)
        self.assertEqual(decision.agent, "gemini")

    def test_a_staged_effect_keeps_the_tool(self):
        raw = '{"action": "propose_effect", "kind": "publish", "target": "file",' \
              ' "prompt": "x", "agent": "gemini", "reply": "ok", "skill": "gamma"}'
        decision = leader_mod.parse_decision(raw, self.team, "gemini", self.skills)
        self.assertEqual(decision.skill, "gamma")


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.skills = skills_mod.load(SKILLS_DIR)
        self.team = roster_mod.load(tg_support.TEAM)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, decision):
        import json
        api = tg_support.FakeTelegram()
        queue = tg_support.FakeQueue()
        clock = tg_support.Clock()

        def generate(prompt):
            self.last_prompt = prompt
            return json.dumps(decision)

        leader = leader_mod.Leader(self.team, generate=generate, default_agent="gemini",
                                   skills=self.skills)
        bridge = Bridge(api, queue, self.team, leader, State(os.path.join(self.dir, "s.json")),
                        allowed_chats=[-1005706228906], allowed_users=[555],
                        bot_username=api.username, bot_id=api.bot_id, poll_timeout=1,
                        max_pending=5, task_timeout=600, stall_notice=60, send_interval=0.0,
                        base_dir=self.dir, clock=clock, sleeper=clock.sleep,
                        addressed_only=False, skills=self.skills)
        return bridge

    def make_answering(self, decision):
        """A bridge that took one message, for the tests that look at the leader's own
        prompt rather than at what it dispatched."""
        bridge = self.make(decision)
        bridge.api.push("اعمل لي فيديو بصوت")
        bridge.poll_once()
        return bridge

    def test_the_agent_gets_the_tools_rules_with_the_task(self):
        # The prompt an agent receives, composed the same way dispatch composes it.
        # The leader no longer dispatches on its own (the owner's rule, 2026-12-12),
        # so the composition is checked here rather than through a leader decision.
        bridge = self.make({"action": "reply", "reply": "تمام"})
        prompt = bridge._compose(self.team.get("gemini"), "اكتب نص الفيديو",
                                 skill="elevenlabs")
        self.assertIn("ElevenLabs", prompt)
        self.assertIn("How it runs: api (needs_key)", prompt)
        self.assertIn("Needs from the owner", prompt)
        self.assertIn("TASK\nاكتب نص الفيديو", prompt)

    def test_the_leader_prompt_carried_the_index(self):
        self.make_answering({"action": "dispatch", "agent": "gemini", "prompt": "x",
                             "skill": "gamma"})
        self.assertIn("TOOL SKILLS", self.last_prompt)
        self.assertIn("gamma", self.last_prompt)

    def test_no_tool_named_means_no_tool_section(self):
        bridge = self.make({"action": "reply", "reply": "تمام"})
        prompt = bridge._compose(self.team.get("gemini"), "لخص المحاضرة")
        self.assertNotIn("TOOL\n", prompt)
        self.assertIn("TASK\nلخص المحاضرة", prompt)


class ConfigTests(unittest.TestCase):
    def test_the_config_accepts_a_skills_directory_and_keeps_it(self):
        import json
        from orchestrator.telegram import config as config_mod

        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "telegram.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"allowed_chats": [-100], "allowed_users": [1],
                           "roster": tg_support.TEAM, "base_dir": d,
                           "skills_dir": "tools/skills"}, f)
            cfg = config_mod.load(path)
            self.assertEqual(os.path.basename(cfg["skills_dir"]), "skills")
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
