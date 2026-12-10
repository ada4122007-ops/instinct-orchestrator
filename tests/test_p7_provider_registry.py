"""P7: the provider registry - order, allowed_tasks, boundaries, exclusion. Offline.

No provider is contacted: every entry's `make` returns a mock, and the chain built from
the registry is exercised end to end through FallbackChain.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from orchestrator.modelclient import FallbackChain, MockModelClient, ModelAPIError  # noqa: E402
from orchestrator.providers import ProviderEntry, ProviderError, ProviderRegistry  # noqa: E402

OK = '{"answer": "ok"}'


def mock(text=OK, *script):
    return MockModelClient(*([text] + list(script)))


def entry(provider, models=("m1",), text=OK, **kw):
    kw.setdefault("base_url", "https://%s.example.test/v1" % provider)
    kw.setdefault("key_env", "%s_API_KEY" % provider.upper())
    return ProviderEntry(provider, models=list(models), make=lambda m, t=text: mock(t), **kw)


class TestEntries(unittest.TestCase):
    def test_an_entry_needs_a_provider_models_and_a_factory(self):
        with self.assertRaises(ProviderError):
            ProviderEntry("", models=["m"], make=lambda m: None)
        with self.assertRaises(ProviderError):
            ProviderEntry("p", models=[], make=lambda m: None)
        with self.assertRaises(ProviderError):
            ProviderEntry("p", models=["m"], make=None)

    def test_the_boundary_is_the_connection_not_the_model_list(self):
        a = entry("p", models=["m1", "m2"])
        b = entry("p", models=["m3"])
        self.assertEqual(a.boundary, b.boundary)

    def test_no_key_is_ever_held_by_an_entry(self):
        e = entry("p", key_env="MY_KEY")
        self.assertEqual(e.key_env, "MY_KEY")
        self.assertFalse(any("sk-" in str(v) for v in vars(e).values()))


class TestOrder(unittest.TestCase):
    def test_fallback_order_decides_not_the_configuration_order(self):
        reg = ProviderRegistry([entry("a"), entry("b")], fallback_order=["b", "a"])
        self.assertEqual([e.provider for e in reg.eligible("t")[0]], ["b", "a"])

    def test_an_enabled_provider_outside_the_order_is_never_used(self):
        reg = ProviderRegistry([entry("a"), entry("b")], fallback_order=["a"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.provider for e in chosen], ["a"])
        self.assertIn(("b", "not in fallback_order"), left_out)

    def test_a_disabled_provider_is_skipped_with_its_reason(self):
        reg = ProviderRegistry([entry("a", enabled=False), entry("b")], fallback_order=["a", "b"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.provider for e in chosen], ["b"])
        self.assertIn(("a", "disabled in the configuration"), left_out)


class TestAllowedTasks(unittest.TestCase):
    def test_only_the_intersection_routes(self):
        consumer = ProviderRegistry([entry("a", allowed_tasks=["digest"]),
                                     entry("b", allowed_tasks=["review"])],
                                    fallback_order=["a", "b"],
                                    consumer_tasks=["digest", "review"])
        self.assertEqual([e.provider for e in consumer.eligible("digest")[0]], ["a"])
        self.assertEqual([e.provider for e in consumer.eligible("review")[0]], ["b"])

    def test_a_task_the_consumer_may_not_request_is_refused_outright(self):
        reg = ProviderRegistry([entry("a")], fallback_order=["a"], consumer_tasks=["digest"])
        with self.assertRaises(ProviderError):
            reg.eligible("deploy")
        with self.assertRaises(ProviderError):
            reg.chain_entries("deploy")

    def test_a_provider_with_no_list_accepts_what_the_consumer_may_ask(self):
        reg = ProviderRegistry([entry("a")], fallback_order=["a"], consumer_tasks=["digest"])
        self.assertEqual(len(reg.eligible("digest")[0]), 1)

    def test_nothing_eligible_is_an_error_that_names_each_reason(self):
        reg = ProviderRegistry([entry("a", allowed_tasks=["other"])], fallback_order=["a"])
        with self.assertRaises(ProviderError) as cm:
            reg.chain_entries("digest")
        self.assertIn("allowed_tasks", str(cm.exception))


class TestExclusion(unittest.TestCase):
    def test_an_auth_failure_excludes_the_provider_and_keeps_the_reason(self):
        reg = ProviderRegistry([entry("a"), entry("b")], fallback_order=["a", "b"])
        reg.exclude("a", "auth rejected (HTTP 401)")
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.provider for e in chosen], ["b"])
        self.assertIn(("a", "excluded: auth rejected (HTTP 401)"), left_out)
        self.assertTrue(reg.is_excluded("a"))

    def test_exclusion_does_not_touch_the_configuration(self):
        a = entry("a")
        reg = ProviderRegistry([a], fallback_order=["a"])
        reg.exclude("a", "401")
        self.assertTrue(a.enabled)          # the entry itself is unchanged
        reg.reinstate("a")
        self.assertFalse(reg.is_excluded("a"))

    def test_a_chain_built_from_the_registry_runs_and_falls_back(self):
        good = entry("b")
        reg = ProviderRegistry([entry("a"), good], fallback_order=["a", "b"])
        chain = FallbackChain(reg.chain_entries("t"))
        self.assertEqual(chain.generate("p", timeout=5), OK)
        self.assertEqual(chain.last_call()["provider"], "a")

    def test_walking_happens_when_the_first_entry_fails(self):
        class Boom(MockModelClient):
            def generate(self, prompt, *, timeout=None):
                raise ModelAPIError("provider a is down", kind="retryable")

        bad = ProviderEntry("a", models=["m1"], make=lambda m: Boom(),
                            base_url="https://a.example.test/v1", key_env="A_API_KEY")
        reg = ProviderRegistry([bad, entry("b")], fallback_order=["a", "b"])
        chain = FallbackChain(reg.chain_entries("t"))
        self.assertEqual(chain.generate("p", timeout=5), OK)
        self.assertEqual(chain.last_call()["provider"], "b")

    def test_an_excluded_provider_is_not_in_the_chain_at_all(self):
        reg = ProviderRegistry([entry("a"), entry("b")], fallback_order=["a", "b"])
        reg.exclude("a", "401")
        chain = FallbackChain(reg.chain_entries("t"))
        self.assertEqual([e["provider"] for e in chain.entries], ["b"])


class TestBoundaries(unittest.TestCase):
    def test_two_entries_for_one_boundary_are_one_provider(self):
        a1 = entry("a", models=["m1"])
        a2 = ProviderEntry("a", models=["m2"], make=lambda m: mock(),
                           base_url=a1.base_url, key_env=a1.key_env)
        reg = ProviderRegistry([a1, a2], fallback_order=["a"])
        chosen, _ = reg.eligible("t")
        self.assertEqual(len(chosen), 1)                 # one boundary
        self.assertEqual(len(reg.chain_entries("t")), 1)  # one model, from the first entry

    def test_a_second_key_or_url_is_a_second_boundary(self):
        a1 = entry("a", models=["m1"])
        a2 = ProviderEntry("a", models=["m2"], make=lambda m: mock(),
                           base_url="https://other.example.test/v1", key_env="A_API_KEY")
        reg = ProviderRegistry([a1, a2], fallback_order=["a", "a"])
        self.assertEqual(len(reg.boundaries()), 2)

    def test_every_model_of_an_eligible_entry_is_in_the_chain_in_order(self):
        reg = ProviderRegistry([entry("a", models=["m1", "m2"]), entry("b")],
                               fallback_order=["a", "b"])
        self.assertEqual([(e["provider"], e["model"]) for e in reg.chain_entries("t")],
                         [("a", "m1"), ("a", "m2"), ("b", "m1")])


if __name__ == "__main__":
    unittest.main()
