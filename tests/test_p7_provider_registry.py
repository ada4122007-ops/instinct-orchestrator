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
    # Health is declared, never assumed: the helper vouches for the entry so the tests
    # about order and tasks are not also tests about health.
    kw.setdefault("health", "ok")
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


class TestDeclaredValuesAreValidated(unittest.TestCase):
    def test_health_must_be_a_known_state_or_none(self):
        with self.assertRaises(ProviderError):
            entry("p", health="fine")
        with self.assertRaises(ProviderError):
            entry("p", health=1)
        self.assertIsNone(entry("p", health=None).health)

    def test_allowed_tasks_must_be_a_collection_of_names(self):
        with self.assertRaises(ProviderError):
            entry("p", allowed_tasks="chat")          # not four one-letter tasks
        with self.assertRaises(ProviderError):
            entry("p", allowed_tasks=["chat", ""])
        with self.assertRaises(ProviderError):
            entry("p", allowed_tasks=[1])
        self.assertEqual(entry("p", allowed_tasks=["chat"]).allowed_tasks, frozenset({"chat"}))

    def test_the_factory_is_not_part_of_the_connection_identity(self):
        # Two entries on one boundary may build their clients differently; the first
        # entry's factory is the one used, which is the documented behaviour.
        a = entry("p", models=["m1"])
        b = ProviderEntry("p", models=["m1"], make=lambda m: mock("other"), health="ok",
                          base_url=a.base_url, key_env=a.key_env)
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        self.assertEqual(len(reg.boundaries()), 1)
        self.assertIs(reg.boundaries()[0], a)


class TestTheThreeCasesAreDistinct(unittest.TestCase):
    """More models, more credentials and more endpoints are three different things."""

    def test_one_connection_is_one_entry_and_its_models_live_inside_it(self):
        a = entry("p", models=["m1", "m2", "m3"], key_env="P_KEY")
        reg = ProviderRegistry([a], fallback_order=["p"])
        self.assertEqual(len(reg.boundaries()), 1)
        self.assertEqual([e["model"] for e in reg.chain_entries("t")], ["m1", "m2", "m3"])

    def test_the_same_connection_listed_twice_with_the_same_settings_collapses(self):
        a = entry("p", models=["m1"], key_env="P_KEY")
        b = entry("p", models=["m1"], key_env="P_KEY")
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        self.assertEqual(len(reg.boundaries()), 1)

    def test_two_entries_on_one_connection_that_disagree_are_refused(self):
        # Silently keeping the first would drop the second entry's models or task list.
        a = entry("p", models=["m1"], key_env="P_KEY")
        b = entry("p", models=["m2"], key_env="P_KEY")
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        with self.assertRaises(ProviderError) as ctx:
            reg.boundaries()
        self.assertIn("disagree", str(ctx.exception))
        self.assertIn("p", str(ctx.exception))

    def test_health_updates_one_connection_not_its_sibling(self):
        a = entry("p", key_env="P_KEY_1")
        b = entry("p", key_env="P_KEY_2")
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        reg.mark_health(a, "down")
        self.assertEqual(a.health, "down")
        self.assertEqual(b.health, "ok")
        chosen, _ = reg.eligible("t")
        self.assertEqual([e.key_env for e in chosen], ["P_KEY_2"])
        reg.mark_health("p", "ok")            # the explicit bulk form
        self.assertEqual((a.health, b.health), ("ok", "ok"))

    def test_a_second_credential_on_one_endpoint_is_a_second_boundary(self):
        # Deliberately not merged: a second key is a second connection, with its own
        # health and its own capacity, so one exhausted key cannot speak for the other.
        a = entry("p", key_env="P_KEY_1")
        b = entry("p", key_env="P_KEY_2")
        self.assertNotEqual(a.boundary, b.boundary)
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        self.assertEqual(len(reg.boundaries()), 2)
        # naming the provider once puts both of its connections in the chain
        self.assertEqual([e["provider"] for e in reg.chain_entries("t")], ["p", "p"])

    def test_one_rejected_key_does_not_exclude_the_providers_other_connection(self):
        a = entry("p", key_env="P_KEY_1")
        b = entry("p", key_env="P_KEY_2")
        reg = ProviderRegistry([a, b], fallback_order=["p"])
        reg.exclude(a, "401 on the first key")
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.key_env for e in chosen], ["P_KEY_2"])
        self.assertIn("401 on the first key", left_out[0][1])
        self.assertFalse(reg.is_excluded("p"))       # the provider is not dead, one key is
        reg.exclude("p", "operator took the provider out")
        self.assertEqual(reg.eligible("t")[0], [])
        self.assertTrue(reg.is_excluded("p"))

    def test_a_second_endpoint_for_one_provider_is_a_second_boundary(self):
        a = entry("p", base_url="https://eu.example.test/v1")
        b = entry("p", base_url="https://us.example.test/v1")
        self.assertNotEqual(a.boundary, b.boundary)

    def test_health_is_tracked_per_boundary_not_per_provider_name(self):
        a = entry("p", key_env="P_KEY_1", health="ok")
        b = entry("p", key_env="P_KEY_2", health="down")
        reg = ProviderRegistry([a, b], fallback_order=["p", "p"])
        self.assertEqual(len(reg.boundaries()), 2)
        self.assertEqual(a.health, "ok")
        self.assertEqual(b.health, "down")


class TestEmptyListIsNotEmpty(unittest.TestCase):
    def test_an_empty_allowed_tasks_allows_nothing(self):
        # ``None`` means "no provider-side restriction"; an empty list is a restriction to
        # nothing, and must never be read as permission for every task.
        reg = ProviderRegistry([entry("a", allowed_tasks=[])], fallback_order=["a"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual(chosen, [])
        self.assertIn("allowed_tasks does not include", left_out[0][1])


class TestHealthAndCapacity(unittest.TestCase):
    """An entry nobody vouched for is not available, and neither is a full one."""

    def test_unknown_health_is_not_treated_as_available(self):
        reg = ProviderRegistry([entry("a", health=None)], fallback_order=["a"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual(chosen, [])
        self.assertIn("health unknown", left_out[0][1])

    def test_a_down_or_degraded_provider_is_excluded(self):
        reg = ProviderRegistry([entry("a", health="down"), entry("b", health="degraded"),
                                entry("c", health="ok")], fallback_order=["a", "b", "c"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.provider for e in chosen], ["c"])
        self.assertIn(("a", "health is 'down'"), left_out)

    def test_a_full_provider_is_excluded_and_a_free_one_is_not(self):
        reg = ProviderRegistry([entry("a", capacity=2, inflight=2), entry("b", capacity=2, inflight=1)],
                               fallback_order=["a", "b"])
        chosen, left_out = reg.eligible("t")
        self.assertEqual([e.provider for e in chosen], ["b"])
        self.assertIn("at capacity (2/2 in flight)", left_out[0][1])

    def test_an_entry_with_no_declared_capacity_is_not_capped(self):
        reg = ProviderRegistry([entry("a")], fallback_order=["a"])
        self.assertEqual([e.provider for e in reg.eligible("t")[0]], ["a"])

    def test_health_and_inflight_can_be_updated_without_rebuilding_the_registry(self):
        a = entry("a", capacity=1, inflight=1)
        reg = ProviderRegistry([a], fallback_order=["a"])
        self.assertEqual(reg.eligible("t")[0], [])
        reg.mark_inflight("a", 0)
        self.assertEqual([e.provider for e in reg.eligible("t")[0]], ["a"])
        reg.mark_health("a", "down")
        self.assertEqual(reg.eligible("t")[0], [])
        reg.mark_health("a", "ok")
        self.assertEqual([e.provider for e in reg.eligible("t")[0]], ["a"])

    def test_nothing_available_names_health_as_the_reason(self):
        reg = ProviderRegistry([entry("a", health=None)], fallback_order=["a"])
        with self.assertRaises(ProviderError) as ctx:
            reg.chain_entries("t")
        self.assertIn("health unknown", str(ctx.exception))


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
        a2 = ProviderEntry("a", models=["m1"], make=lambda m: mock(), health="ok",
                           base_url=a1.base_url, key_env=a1.key_env)
        reg = ProviderRegistry([a1, a2], fallback_order=["a"])
        chosen, _ = reg.eligible("t")
        self.assertEqual(len(chosen), 1)                 # one boundary
        self.assertEqual(len(reg.chain_entries("t")), 1)  # one model, listed once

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
