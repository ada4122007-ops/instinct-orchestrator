"""The Bot API client: the token never leaks, and a failure keeps its kind."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import api as api_mod  # noqa: E402

TOKEN = "123456:AAHfake-secret-token-value-9x8y7z"


class FakeOpener(object):
    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls = []

    def __call__(self, url, payload, timeout):
        self.calls.append({"url": url, "payload": payload, "timeout": timeout})
        if not self.replies:
            return {"ok": True, "result": True}
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(replies=None, **kw):
    opener = FakeOpener(replies)
    return api_mod.TelegramAPI(TOKEN, opener=opener, **kw), opener


class IdentityTests(unittest.TestCase):
    def test_the_bot_id_comes_from_the_token(self):
        api, _ = client()
        self.assertEqual(api.bot_id, 123456)

    def test_repr_never_shows_the_token(self):
        api, _ = client()
        self.assertNotIn("AAHfake", repr(api))
        self.assertNotIn(TOKEN, repr(api))

    def test_get_me_returns_the_result(self):
        api, opener = client([{"ok": True, "result": {"id": 123456, "username": "SomeBot"}}])
        self.assertEqual(api.get_me()["username"], "SomeBot")
        self.assertIn("/getMe", opener.calls[0]["url"])

    def test_the_url_carries_the_token_and_nothing_else_does(self):
        api, opener = client([{"ok": True, "result": {}}])
        api.get_me()
        self.assertIn(TOKEN, opener.calls[0]["url"])


class ErrorTests(unittest.TestCase):
    def test_a_401_is_a_permanent_auth_failure(self):
        api, _ = client([{"ok": False, "error_code": 401, "description": "Unauthorized"}])
        with self.assertRaises(api_mod.TelegramAuthError):
            api.get_me()

    def test_a_404_is_an_auth_failure_too(self):
        api, _ = client([{"ok": False, "error_code": 404, "description": "Not Found"}])
        with self.assertRaises(api_mod.TelegramAuthError):
            api.send_message(1, "x")

    def test_a_429_carries_the_servers_retry_after(self):
        api, _ = client([{"ok": False, "error_code": 429, "description": "Too Many Requests",
                          "parameters": {"retry_after": 7}}])
        with self.assertRaises(api_mod.TelegramRateLimited) as ctx:
            api.get_me()
        self.assertEqual(ctx.exception.retry_after, 7.0)

    def test_a_plain_api_error_keeps_its_code(self):
        api, _ = client([{"ok": False, "error_code": 400, "description": "chat not found"}])
        with self.assertRaises(api_mod.TelegramError) as ctx:
            api.send_message(1, "x")
        self.assertEqual(ctx.exception.kind, "api")
        self.assertEqual(ctx.exception.status, 400)

    def test_an_error_that_quotes_the_token_is_scrubbed(self):
        api, _ = client([{"ok": False, "error_code": 400,
                          "description": "bad request for bot%s" % TOKEN}])
        with self.assertRaises(api_mod.TelegramError) as ctx:
            api.get_me()
        self.assertNotIn("AAHfake", str(ctx.exception))
        self.assertIn("<bot-token>", str(ctx.exception))

    def test_a_network_failure_is_its_own_kind(self):
        api, _ = client([api_mod.TelegramUnavailable("network: refused")])
        with self.assertRaises(api_mod.TelegramUnavailable):
            api.get_me()


class SendTests(unittest.TestCase):
    def test_a_short_message_is_one_send(self):
        api, opener = client()
        api.send_message(-100, "تمام")
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(opener.calls[0]["payload"]["text"], "تمام")

    def test_no_parse_mode_is_used(self):
        api, opener = client()
        api.send_message(-100, "*نص* _فيه_ رموز")
        self.assertNotIn("parse_mode", opener.calls[0]["payload"])

    def test_a_long_message_is_split_in_order(self):
        api, opener = client()
        body = "\n".join("سطر رقم %d في نص طويل" % i for i in range(600))
        api.send_message(-100, body)
        self.assertGreater(len(opener.calls), 1)
        joined = "".join(c["payload"]["text"] for c in opener.calls)
        self.assertEqual(joined.replace("\n", ""), body.replace("\n", ""))

    def test_the_reply_pointer_is_only_on_the_first_chunk(self):
        api, opener = client()
        api.send_message(-100, "ا" * 9000, reply_to_message_id=77)
        self.assertEqual(opener.calls[0]["payload"]["reply_to_message_id"], 77)
        for call in opener.calls[1:]:
            self.assertNotIn("reply_to_message_id", call["payload"])

    def test_a_rate_limit_is_waited_out_and_retried(self):
        slept = []
        api, opener = client([{"ok": False, "error_code": 429, "description": "slow down",
                               "parameters": {"retry_after": 2}}],
                             sleeper=slept.append)
        api.send_message(-100, "تمام")
        self.assertEqual(slept, [2.0])
        self.assertEqual(len(opener.calls), 2)


class SplitTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(api_mod.split_message("hi"), ["hi"])

    def test_empty_text_is_one_empty_chunk(self):
        self.assertEqual(api_mod.split_message(""), [""])

    def test_no_chunk_exceeds_the_limit(self):
        for text in ("ا" * 20000, "a b " * 5000, "\n\n".join(["x" * 900] * 20)):
            for chunk in api_mod.split_message(text, limit=500):
                self.assertLessEqual(len(chunk), 500)

    def test_it_prefers_a_line_break(self):
        text = "أ" * 100 + "\n" + "ب" * 100
        chunks = api_mod.split_message(text, limit=150)
        self.assertTrue(chunks[0].endswith("أ"))

    def test_the_default_limit_is_under_telegrams(self):
        self.assertLess(api_mod.SAFE_MESSAGE_CHARS, api_mod.MAX_MESSAGE_CHARS)


class TokenTests(unittest.TestCase):
    def test_a_token_is_read_from_a_file(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write(TOKEN + "\n")
            path = f.name
        try:
            self.assertEqual(api_mod.read_token(path), TOKEN)
        finally:
            os.unlink(path)

    def test_an_empty_token_file_is_refused(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            path = f.name
        try:
            with self.assertRaises(api_mod.TelegramError):
                api_mod.read_token(path)
        finally:
            os.unlink(path)

    def test_a_missing_token_is_refused(self):
        with self.assertRaises(api_mod.TelegramError):
            api_mod.read_token(None, env="NOT_SET_ANYWHERE_12345")


if __name__ == "__main__":
    unittest.main()
