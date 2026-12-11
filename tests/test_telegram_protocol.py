"""The routing contract: which message is work, for whom, and which is not."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import protocol  # noqa: E402
from orchestrator.telegram.roster import load as load_roster  # noqa: E402

def _incoming(text, chat_type="supergroup", reply_to_bot=False, from_bot=False):
    return protocol.Incoming(update_id=1, chat_id=-100 if chat_type != "private" else 6614222533,
                             chat_type=chat_type, message_id=1, user_id=6614222533,
                             username="abdallah", text=text, from_bot=from_bot,
                             reply_to_bot=reply_to_bot)


BOT = "InstinctagentBot"
CHAT = -1005706228906


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roster = load_roster(tg_support.TEAM)

    def update(self, text, **kw):
        kw.setdefault("chat_id", CHAT)
        kw.setdefault("user_id", 555)
        return {"update_id": 1, "message": {
            "message_id": 10, "date": 1765000000, "text": text,
            "chat": {"id": kw["chat_id"], "type": kw.get("chat_type", "supergroup")},
            "from": {"id": kw["user_id"], "username": "abdallah",
                     "is_bot": kw.get("from_bot", False)},
            "reply_to_message": kw.get("reply_to"),
        }}

    def route(self, text, **kw):
        addressed = kw.pop("addressed_only", True)
        inc = protocol.extract(self.update(text, **kw), bot_username=BOT, bot_id=424242)
        return protocol.route(inc, self.roster, BOT, addressed_only=addressed)


class ExtractTests(Base):
    def test_a_message_without_text_is_not_work(self):
        inc = protocol.extract({"update_id": 1, "message": {
            "message_id": 1, "chat": {"id": CHAT}, "from": {"id": 555}}},
            bot_username=BOT)
        self.assertEqual(inc.text, "")

    def test_a_caption_counts_as_text(self):
        inc = protocol.extract({"update_id": 1, "message": {
            "message_id": 1, "chat": {"id": CHAT}, "from": {"id": 555},
            "caption": "لخص الملف ده"}}, bot_username=BOT)
        self.assertEqual(inc.text, "لخص الملف ده")

    def test_an_edited_message_is_ignored(self):
        self.assertIsNone(protocol.extract(
            {"update_id": 2, "edited_message": {"text": "x", "chat": {"id": CHAT}}},
            bot_username=BOT))

    def test_a_reply_to_the_bot_is_recognised_by_id_and_by_username(self):
        by_id = protocol.extract({"update_id": 1, "message": {
            "message_id": 2, "chat": {"id": CHAT}, "from": {"id": 555}, "text": "كمّل",
            "reply_to_message": {"message_id": 1, "from": {"id": 424242}}}},
            bot_username=BOT, bot_id=424242)
        self.assertTrue(by_id.reply_to_bot)
        by_name = protocol.extract({"update_id": 1, "message": {
            "message_id": 2, "chat": {"id": CHAT}, "from": {"id": 555}, "text": "كمّل",
            "reply_to_message": {"message_id": 1, "from": {"username": BOT}}}},
            bot_username=BOT, bot_id=424242)
        self.assertTrue(by_name.reply_to_bot)

    def test_a_reply_to_someone_else_is_not_addressing_the_bot(self):
        inc = protocol.extract({"update_id": 1, "message": {
            "message_id": 2, "chat": {"id": CHAT}, "from": {"id": 555}, "text": "كمّل",
            "reply_to_message": {"message_id": 1, "from": {"id": 999}}}},
            bot_username=BOT, bot_id=424242)
        self.assertFalse(inc.reply_to_bot)


class GuardTests(Base):
    def test_a_bot_is_never_obeyed(self):
        r = self.route("@gemini اعمل حاجة", from_bot=True)
        self.assertEqual(r.kind, protocol.KIND_IGNORE)
        self.assertIn("bot", r.reason)

    def test_an_empty_message_is_ignored(self):
        self.assertEqual(self.route("   ").kind, protocol.KIND_IGNORE)

    def test_a_command_for_another_bot_is_not_ours(self):
        self.assertEqual(self.route("/status@SomeOtherBot").kind, protocol.KIND_IGNORE)

    def test_an_unknown_mention_does_not_become_work(self):
        self.assertEqual(self.route("@nobody اعمل حاجة").kind, protocol.KIND_IGNORE)

    def test_an_email_address_is_not_a_mention(self):
        r = self.route("@InstinctagentBot ابعت لـ someone@gmail.com", addressed_only=True)
        self.assertEqual(r.kind, protocol.KIND_LEADER)
        self.assertIn("someone@gmail.com", r.text)

    def test_a_long_message_is_cut_not_dropped(self):
        r = self.route("@" + BOT + " " + "ا" * (protocol.MAX_TEXT_CHARS + 500))
        self.assertEqual(r.kind, protocol.KIND_LEADER)
        self.assertLessEqual(len(r.text), protocol.MAX_TEXT_CHARS)


class CommandTests(Base):
    def test_help_and_start_both_mean_help(self):
        for text in ("/help", "/start", "/help@" + BOT):
            self.assertEqual(self.route(text).command, "help")

    def test_team_is_an_alias_for_agents(self):
        self.assertEqual(self.route("/team").command, "agents")

    def test_whoami_is_id(self):
        self.assertEqual(self.route("/whoami").command, "id")

    def test_status_is_status(self):
        r = self.route("/status@" + BOT)
        self.assertEqual(r.kind, protocol.KIND_COMMAND)
        self.assertEqual(r.command, "status")

    def test_task_without_text_is_its_own_command(self):
        self.assertEqual(self.route("/task").command, "task_no_text")
        self.assertEqual(self.route("/task @gemini").command, "task_no_text")

    def test_task_with_a_mention_dispatches_to_that_agent(self):
        r = self.route("/task @gemini لخص المحاضرة")
        self.assertEqual(r.kind, protocol.KIND_AGENT)
        self.assertEqual(r.agents, ["gemini"])
        self.assertEqual(r.text, "لخص المحاضرة")

    def test_task_without_a_mention_goes_to_the_leader(self):
        r = self.route("/task لخص المحاضرة")
        self.assertEqual(r.kind, protocol.KIND_LEADER)
        self.assertEqual(r.text, "لخص المحاضرة")


class MentionTests(Base):
    def test_one_mention_names_the_agent_and_leaves_the_text(self):
        r = self.route("@gemini لخص المحاضرة")
        self.assertEqual((r.kind, r.agents, r.text), (protocol.KIND_AGENT, ["gemini"],
                                                      "لخص المحاضرة"))

    def test_a_mention_is_case_insensitive(self):
        self.assertEqual(self.route("@GEMINI لخص").agents, ["gemini"])

    def test_two_mentions_are_two_tasks(self):
        r = self.route("@gemini لخص @perplexity دوّر على المصدر")
        self.assertEqual(r.kind, protocol.KIND_FANOUT)
        self.assertEqual(sorted(r.agents), ["gemini", "perplexity"])
        self.assertNotIn("@", r.text)

    def test_the_same_agent_twice_is_one_task(self):
        r = self.route("@gemini اشرح @gemini بالتفصيل")
        self.assertEqual(r.agents, ["gemini"])

    def test_mentioning_the_bot_alone_goes_to_the_leader(self):
        r = self.route("@" + BOT + " إيه أخبار الطابور؟")
        self.assertEqual(r.kind, protocol.KIND_LEADER)
        self.assertNotIn("@", r.text)

    def test_mentioning_the_bot_and_an_agent_still_names_the_agent(self):
        r = self.route("@" + BOT + " @" + "gemini" + " اشرح")
        self.assertEqual(r.kind, protocol.KIND_AGENT)
        self.assertEqual(r.agents, ["gemini"])


class LeaderTests(Base):
    def test_an_unaddressed_message_in_a_group_is_not_work(self):
        r = self.route("المحاضرة الجديدة صعبة")
        self.assertEqual(r.kind, protocol.KIND_IGNORE)

    def test_a_reply_to_the_bot_is_addressed(self):
        r = self.route("كمّل", reply_to={"message_id": 9, "from": {"id": 424242}})
        self.assertEqual(r.kind, protocol.KIND_LEADER)

    def test_a_private_chat_needs_no_addressing(self):
        r = self.route("لخص المحاضرة", chat_type="private", addressed_only=False)
        self.assertEqual(r.kind, protocol.KIND_LEADER)

    def test_a_private_chat_needs_no_mention_even_with_addressing_on(self):
        # addressed_only is about the room: in a direct message the message is for the
        # bot by construction, and requiring an @mention there means no reply at all.
        r = self.route("لخص المحاضرة", chat_type="private", addressed_only=True)
        self.assertEqual(r.kind, protocol.KIND_LEADER)


class ConfirmTests(Base):
    def test_a_bare_yes_is_a_confirmation(self):
        for word in ("نعم", "تمام", "ايوه", "yes", "OK", "أكد"):
            self.assertEqual(self.route(word).kind, protocol.KIND_CONFIRM, word)

    def test_a_bare_no_is_a_refusal(self):
        for word in ("لا", "لأ", "الغاء", "no", "بلاش"):
            self.assertEqual(self.route(word).kind, protocol.KIND_DENY, word)

    def test_yes_inside_a_sentence_is_not_a_confirmation(self):
        r = self.route("@" + BOT + " نعم بس بعدين")
        self.assertEqual(r.kind, protocol.KIND_LEADER)

    def test_punctuation_does_not_hide_a_confirmation(self):
        self.assertEqual(self.route("نعم.").kind, protocol.KIND_CONFIRM)


class AliasTests(Base):
    def test_a_roster_alias_resolves(self):
        self.assertEqual(self.roster.resolve("جيميناي"), "gemini")
        self.assertEqual(self.roster.resolve("gpt"), "chatgpt")

    def test_a_name_resolves(self):
        self.assertEqual(self.roster.resolve("Gemini"), "gemini")

    def test_an_unknown_token_does_not_resolve(self):
        self.assertIsNone(self.roster.resolve("nobody"))


if __name__ == "__main__":
    unittest.main()

class PrivateChatTests(unittest.TestCase):
    """A direct message is already addressed to the bot; the room is the conversation."""

    def setUp(self):
        from orchestrator.telegram import roster as roster_mod
        import os
        self.roster = roster_mod.load(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                   "..", "agents", "team.json"))

    def test_a_direct_message_reaches_the_leader_without_a_mention(self):
        r = protocol.route(_incoming("ايه اخبار الطابور؟", chat_type="private"),
                           self.roster, BOT, addressed_only=True)
        self.assertEqual(r.kind, protocol.KIND_LEADER)
        self.assertEqual(r.text, "ايه اخبار الطابور؟")

    def test_the_same_message_in_the_group_still_needs_to_be_addressed(self):
        r = protocol.route(_incoming("ايه اخبار الطابور؟"), self.roster, BOT,
                           addressed_only=True)
        self.assertEqual(r.kind, protocol.KIND_IGNORE)

    def test_a_direct_message_with_an_agent_mention_still_goes_to_that_agent(self):
        r = protocol.route(_incoming("@gemini لخص المحاضرة", chat_type="private"),
                           self.roster, BOT, addressed_only=True)
        self.assertEqual(r.kind, protocol.KIND_AGENT)
        self.assertEqual(r.agents, ["gemini"])
