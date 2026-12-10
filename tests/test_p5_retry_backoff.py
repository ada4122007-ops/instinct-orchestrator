"""P5: Retry-After, backoff, and the global retry caps in the model chain. Offline."""
import datetime
import email.utils
import io
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from orchestrator.modelclient import (DEFAULT_MAX_ATTEMPTS, FallbackChain, GeminiModelClient,  # noqa: E402
                                      MalformedModelOutput, ModelAPIError, ModelAuthError,
                                      OpenAICompatClient, RetryPolicy, parse_retry_after,
                                      retry_after_from, retry_policy_from)
from orchestrator.service import build_client, load_config  # noqa: E402
from tests.test_stage9 import (ENV_BASE, KEY, OK, Resp, chat, client, entry,  # noqa: E402
                               http_error)


def http_error_with(code, headers, body='{"error": {"message": "boom"}}'):
    return urllib.error.HTTPError("http://x", code, "m", dict(headers), io.BytesIO(body.encode()))


class Clock:
    """A clock and a sleep that never sleeps, so timing tests are instant and exact."""

    def __init__(self, start=1000.0):
        self.t = float(start)
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += float(seconds)

    def policy(self, **kw):
        return RetryPolicy(sleep=self.sleep, clock=self.now, **kw)


def gem(script, **kw):
    """A real GeminiModelClient over a fake transport. script items: int code, HTTPError, dict."""
    calls = []

    def op(req, timeout=None):
        calls.append(timeout)
        item = script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, int):
            raise http_error(item)
        return Resp(item)
    op.calls = calls
    return GeminiModelClient(model="g1", api_key="gk", opener=op, **kw)


GEMINI_OK = {"candidates": [{"content": {"parts": [{"text": OK}]}}]}


class TestParseRetryAfter(unittest.TestCase):
    def test_seconds_and_zero(self):
        self.assertEqual(parse_retry_after("120"), 120.0)
        self.assertEqual(parse_retry_after(" 0 "), 0.0)
        self.assertEqual(parse_retry_after("2.5"), 2.5)

    def test_negative_and_useless_values_give_zero_or_none(self):
        self.assertEqual(parse_retry_after("-5"), 0.0)      # already elapsed
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after(""))
        self.assertIsNone(parse_retry_after("soon"))
        self.assertIsNone(parse_retry_after("nan"))
        self.assertIsNone(parse_retry_after("inf"))

    def test_http_date_forms(self):
        now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
        future = email.utils.format_datetime(now + datetime.timedelta(seconds=90))
        past = email.utils.format_datetime(now - datetime.timedelta(seconds=90))
        self.assertAlmostEqual(parse_retry_after(future, now=now), 90.0, places=0)
        self.assertEqual(parse_retry_after(past, now=now), 0.0)

    def test_reads_the_header_off_an_http_error(self):
        self.assertEqual(retry_after_from(http_error_with(429, {"Retry-After": "7"})), 7.0)
        self.assertIsNone(retry_after_from(http_error(429)))          # no header at all
        self.assertIsNone(retry_after_from(object()))                 # not an HTTP error


class TestAdaptersCarryTheWindow(unittest.TestCase):
    def test_gemini_429_and_503_expose_retry_after(self):
        for code in (429, 503):
            c = gem([http_error_with(code, {"Retry-After": "30"})])
            with self.assertRaises(ModelAPIError) as cm:
                c.generate("p")
            self.assertEqual(cm.exception.status, code)
            self.assertEqual(cm.exception.retry_after, 30.0)

    def test_gemini_error_without_header_has_no_window(self):
        c = gem([429])
        with self.assertRaises(ModelAPIError) as cm:
            c.generate("p")
        self.assertIsNone(cm.exception.retry_after)

    def test_openai_compatible_exposes_retry_after(self):
        op_calls = []

        def op(req, timeout=None):
            op_calls.append(req.full_url)
            raise http_error_with(429, {"Retry-After": "12"})
        c = OpenAICompatClient(base_url="https://api.example.test/openai/v1/", model="m1",
                               api_key=KEY, opener=op)
        with self.assertRaises(ModelAPIError) as cm:
            c.generate("p")
        self.assertEqual(cm.exception.retry_after, 12.0)

    def test_permanent_error_carries_no_window(self):
        c = gem([http_error_with(400, {"Retry-After": "5"})])
        with self.assertRaises(ModelAPIError) as cm:
            c.generate("p")
        self.assertEqual(cm.exception.kind, "permanent")


class TestChainHonoursRetryAfter(unittest.TestCase):
    def test_rate_limit_with_a_window_is_retried_on_the_same_entry(self):
        clk = Clock()
        g = gem([http_error_with(429, {"Retry-After": "2"}), GEMINI_OK])
        o, op = client([chat(OK)])
        ch = FallbackChain([entry("gemini", "g1", g), entry("groq", "m1", o)],
                           policy=clk.policy(max_attempts=3))
        self.assertEqual(ch.generate("p", timeout=60), OK)
        self.assertEqual(clk.slept, [2.0])
        self.assertEqual(len(g._opener.calls), 2)          # same entry, asked twice
        self.assertEqual(op.calls, [])                     # never reached the second provider
        info = ch.last_call()
        self.assertEqual((info["provider"], info["model"]), ("gemini", "g1"))
        self.assertEqual(info["attempts"], 2)
        self.assertEqual(ch.policy.waits[0]["seconds"], 2.0)

    def test_a_window_past_the_deadline_falls_back_instead_of_waiting(self):
        clk = Clock()
        g = gem([http_error_with(429, {"Retry-After": "30"})])
        o, op = client([chat(OK)])
        ch = FallbackChain([entry("gemini", "g1", g), entry("groq", "m1", o)],
                           policy=clk.policy(max_attempts=3))
        self.assertEqual(ch.generate("p", timeout=5), OK)
        self.assertEqual(clk.slept, [])                    # no wait was taken
        self.assertEqual(ch.last_call()["provider"], "groq")
        self.assertEqual(ch.last_call()["skipped"][0]["kind"], "quota")

    def test_an_absurd_window_is_clamped_to_the_ceiling(self):
        clk = Clock()
        g = gem([http_error_with(429, {"Retry-After": "86400"}), GEMINI_OK])
        ch = FallbackChain([entry("gemini", "g1", g)],
                           policy=clk.policy(max_attempts=2, retry_after_max_s=10.0))
        self.assertEqual(ch.generate("p"), OK)
        self.assertEqual(clk.slept, [10.0])

    def test_a_429_without_a_window_cools_the_provider_down(self):
        clk = Clock()
        g1 = gem([429])
        g2 = gem([GEMINI_OK])
        o, op = client([chat(OK), chat(OK)])
        ch = FallbackChain([entry("gemini", "g1", g1), entry("gemini", "g2", g2),
                            entry("groq", "m1", o)], policy=clk.policy(max_attempts=4))
        self.assertEqual(ch.generate("p"), OK)
        self.assertEqual(clk.slept, [])                    # no retry, no wait
        self.assertEqual(len(g1._opener.calls), 1)
        self.assertEqual(g2._opener.calls, [])             # the provider is out for this call
        self.assertEqual(ch.last_call()["skipped"][-1]["kind"], "quota_cooldown")
        # and it stays out of the next call too, until the cooldown expires
        self.assertEqual(ch.generate("p"), OK)
        self.assertEqual(g2._opener.calls, [])
        self.assertEqual(len(op.calls), 2)


class TestBackoff(unittest.TestCase):
    def test_overload_is_retried_with_the_computed_backoff(self):
        clk = Clock()
        g = gem([503, 503])
        o, op = client([chat(OK)])
        ch = FallbackChain([entry("gemini", "g1", g), entry("groq", "m1", o)],
                           policy=clk.policy(max_attempts=4, retries_per_entry=1, base_s=0.5))
        self.assertEqual(ch.generate("p", timeout=60), OK)
        self.assertEqual(clk.slept, [0.5])
        self.assertEqual(ch.last_call()["skipped"][0]["retries"], 1)
        self.assertEqual(ch.last_call()["skipped"][0]["waited_s"], 0.5)

    def test_backoff_doubles_and_is_capped(self):
        clk = Clock()
        g = gem([503, 503, 503, 503])
        ch = FallbackChain([entry("gemini", "g1", g)],
                           policy=clk.policy(max_attempts=4, retries_per_entry=3,
                                             base_s=1.0, max_s=3.0))
        with self.assertRaises(ModelAPIError):
            ch.generate("p", timeout=60)
        self.assertEqual(clk.slept, [1.0, 2.0, 3.0])       # capped at max_s

    def test_malformed_reply_is_retried_once(self):
        clk = Clock()
        g = gem([{"candidates": []}, GEMINI_OK])
        ch = FallbackChain([entry("gemini", "g1", g)], policy=clk.policy(max_attempts=3))
        self.assertEqual(ch.generate("p", timeout=60), OK)
        self.assertEqual(clk.slept, [0.5])

    def test_auth_error_is_never_retried(self):
        clk = Clock()
        g = gem([401])
        ch = FallbackChain([entry("gemini", "g1", g)], policy=clk.policy(max_attempts=4))
        with self.assertRaises(ModelAuthError):
            ch.generate("p", timeout=60)
        self.assertEqual(clk.slept, [])
        self.assertEqual(len(g._opener.calls), 1)


class TestGlobalCaps(unittest.TestCase):
    def test_the_attempt_cap_counts_every_provider_in_the_chain(self):
        clk = Clock()
        clients = [gem([503, 503, 503, 503]) for _ in range(3)]
        ch = FallbackChain([entry("p%d" % i, "m", c) for i, c in enumerate(clients)],
                           policy=clk.policy(max_attempts=4, retries_per_entry=2, base_s=0.1))
        with self.assertRaises(ModelAPIError):
            ch.generate("p", timeout=600)
        total = sum(len(c._opener.calls) for c in clients)
        self.assertEqual(total, 4)                          # not 3 entries x 3 attempts
        self.assertLessEqual(len(clk.slept), 3)

    def test_the_time_cap_stops_a_chain_that_keeps_waiting(self):
        clk = Clock()
        clients = [gem([503, 503]) for _ in range(4)]
        ch = FallbackChain([entry("p%d" % i, "m", c) for i, c in enumerate(clients)],
                           policy=clk.policy(max_attempts=8, retries_per_entry=1,
                                             base_s=2.0, max_elapsed_s=3.0))
        with self.assertRaises(ModelAPIError):
            ch.generate("p", timeout=600)
        self.assertLessEqual(clk.t - 1000.0, 3.0)

    def test_a_bare_chain_keeps_the_old_no_retry_behaviour(self):
        g = gem([503])
        o, op = client([chat(OK)])
        ch = FallbackChain([entry("gemini", "g1", g), entry("groq", "m1", o)])
        self.assertEqual(ch.generate("p", timeout=60), OK)
        self.assertEqual(len(g._opener.calls), 1)
        self.assertEqual(ch.policy.waits, [])
        self.assertEqual(ch.last_call()["attempts"], 2)


class TestPolicyConfig(unittest.TestCase):
    def test_defaults(self):
        p = retry_policy_from({})
        self.assertEqual(p.max_attempts, DEFAULT_MAX_ATTEMPTS)
        self.assertEqual(p.retries_per_entry, 1)
        self.assertIsNone(p.max_elapsed_s)

    def test_environment_overrides(self):
        p = retry_policy_from({"MODEL_MAX_ATTEMPTS": "7", "MODEL_BACKOFF_BASE_S": "0.25",
                               "MODEL_MAX_ELAPSED_S": "45", "MODEL_RETRY_AFTER_MAX_S": "30"})
        self.assertEqual(p.max_attempts, 7)
        self.assertEqual(p.base_s, 0.25)
        self.assertEqual(p.max_elapsed_s, 45.0)
        self.assertEqual(p.retry_after_max_s, 30.0)

    def test_a_typo_falls_back_to_the_default_not_to_no_cap(self):
        p = retry_policy_from({"MODEL_MAX_ATTEMPTS": "lots", "MODEL_BACKOFF_BASE_S": ""})
        self.assertEqual(p.max_attempts, DEFAULT_MAX_ATTEMPTS)
        self.assertEqual(p.base_s, 0.5)
        self.assertEqual(retry_policy_from({"MODEL_MAX_ATTEMPTS": "0"}).max_attempts, 1)

    def test_build_client_gives_a_production_chain_the_real_policy(self):
        cfg = load_config({"base_dir": "/tmp/x-p5"})
        c = build_client(cfg, dict(ENV_BASE, GEMINI_MODELS="g1,g2"))
        self.assertIsInstance(c, FallbackChain)
        self.assertEqual(c.policy.max_attempts, DEFAULT_MAX_ATTEMPTS)
        self.assertEqual(c.policy.retries_per_entry, 1)
        tuned = build_client(cfg, dict(ENV_BASE, GEMINI_MODELS="g1,g2", MODEL_MAX_ATTEMPTS="6"))
        self.assertEqual(tuned.policy.max_attempts, 6)


if __name__ == "__main__":
    unittest.main()
