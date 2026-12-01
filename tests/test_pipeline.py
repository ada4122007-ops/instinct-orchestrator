"""Pipeline tests. Offline, mock client only."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from orchestrator.pipeline import Pipeline  # noqa: E402
from orchestrator.modelclient import MockModelClient, ModelAPIError, ModelAuthError  # noqa: E402
from orchestrator import github_runner as gr  # noqa: E402
from tests.test_github_runner import FakeAPI, env, good  # noqa: E402


def plan(*tasks):
    return json.dumps({"answer": {"steps": [{"id": "s%d" % (i + 1), "task": t} for i, t in enumerate(tasks)]}})


def w(text):
    return json.dumps({"answer": text})


def accept():
    return json.dumps({"answer": {"verdict": "accept", "reasons": []}})


def reject(*reasons):
    return json.dumps({"answer": {"verdict": "reject", "reasons": list(reasons)}})


def P(client, **kw):
    kw.setdefault("retry_base", 0.01)
    return Pipeline(client, **kw)


class TestPipeline(unittest.TestCase):
    def test_happy_path(self):
        c = MockModelClient(plan("a", "b"), w("one"), w("final"), accept())
        r = P(c).run("do it")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["answer"], "final")
        self.assertEqual(r["model_calls"], 4)
        self.assertEqual([s["status"] for s in r["steps"]], ["completed", "completed"])
        self.assertTrue(all(s["verification"]["passed"] for s in r["steps"]))
        # step 2 saw step 1's result; roles are named in prompts
        self.assertIn("one", c.calls[2]["prompt"])
        self.assertIn("ROLE: planner", c.calls[0]["prompt"])
        self.assertIn("ROLE: reviewer", c.calls[3]["prompt"])

    def test_planner_invalid_json(self):
        c = MockModelClient("not json", "still not json")
        r = P(c, max_attempts=2).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failed_stage"], "planner")
        self.assertIn(r["failure_kind"], ("malformed_output", "verification_failed", "retryable"))
        self.assertEqual(r["steps"], [])
        self.assertEqual(r["model_calls"], 2)

    def test_planner_bad_plan_shape(self):
        for bad in (json.dumps({"answer": {"steps": []}}),
                    json.dumps({"answer": {"steps": [{"id": "s1"}]}}),
                    json.dumps({"answer": "just text"})):
            r = P(MockModelClient(bad, bad), max_attempts=2).run("x")
            self.assertEqual(r["status"], "failed", bad)
            self.assertEqual(r["failed_stage"], "planner")
            self.assertFalse(r["planner"]["verification"]["passed"])

    def test_step_fails_permanent(self):
        c = MockModelClient(plan("a", "b"), ModelAuthError("bad key"))
        r = P(c).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failed_stage"], "step:s1")
        self.assertEqual(r["failure_kind"], "permanent")
        self.assertEqual(len(r["steps"]), 1)
        self.assertEqual(r["steps"][0]["status"], "failed")
        self.assertEqual(r["model_calls"], 2)  # no reviewer, no step 2

    def test_step_fails_verification_then_pipeline_fails(self):
        bad = json.dumps({"answer": "  "})
        c = MockModelClient(plan("a"), bad, bad)
        r = P(c, max_attempts=2).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failed_stage"], "step:s1")
        self.assertFalse(r["steps"][0]["verification"]["passed"])

    def test_step_retried_after_transient_error(self):
        c = MockModelClient(plan("a"), ModelAPIError("503", retryable=True) if False else ModelAPIError("503"),
                            w("ok"), accept())
        r = P(c, max_attempts=2).run("x")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["steps"][0]["attempts"], 2)
        self.assertEqual(r["model_calls"], 4)

    def test_reviewer_rejects_once_then_accepts(self):
        c = MockModelClient(plan("a", "b"), w("one"), w("draft"), reject("too short"),
                            w("better"), accept())
        r = P(c).run("x")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["answer"], "better")
        self.assertEqual([v["verdict"] for v in r["reviews"]], ["reject", "accept"])
        self.assertEqual(r["model_calls"], 6)
        self.assertIn("too short", c.calls[4]["prompt"])      # retry saw the reasons
        self.assertEqual(len(r["steps"]), 3)
        self.assertIn("retry after review", r["steps"][2]["id"])

    def test_reviewer_rejects_twice(self):
        c = MockModelClient(plan("a"), w("draft"), reject("wrong"), w("again"), reject("still wrong"))
        r = P(c).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failure_kind"], "review_rejected")
        self.assertIsNone(r["answer"])
        self.assertEqual(r["model_calls"], 5)
        self.assertEqual(len(r["reviews"]), 2)
        self.assertIn("still wrong", r["error"])

    def test_reviewer_malformed_fails(self):
        bad = json.dumps({"answer": {"verdict": "maybe"}})
        r = P(MockModelClient(plan("a"), w("d"), bad, bad), max_attempts=2).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failed_stage"], "reviewer")

    def test_reject_without_reason_is_invalid(self):
        bad = json.dumps({"answer": {"verdict": "reject", "reasons": []}})
        r = P(MockModelClient(plan("a"), w("d"), bad, bad), max_attempts=2).run("x")
        self.assertEqual(r["failed_stage"], "reviewer")

    def test_step_cap_enforced(self):
        c = MockModelClient(plan("1", "2", "3", "4"), plan("1", "2", "3", "4"))
        r = P(c, max_steps=3, max_attempts=2).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failed_stage"], "planner")
        self.assertIn("limit is 3", json.dumps(r["planner"]["verification"]))
        self.assertEqual(r["steps"], [])
        self.assertIn("at most 3 steps", c.calls[0]["prompt"])

    def test_step_cap_validated(self):
        with self.assertRaises(ValueError):
            Pipeline(good(), max_steps=0)
        with self.assertRaises(ValueError):
            Pipeline(good(), max_steps=99)

    def test_call_cap_enforced(self):
        c = MockModelClient(plan("a", "b"), w("one"), w("two"), accept())
        r = P(c, max_calls=2).run("x")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["failure_kind"], "limit_exceeded")
        self.assertIn("model_calls", r["error"])
        self.assertEqual(r["model_calls"], 2)
        self.assertEqual(len(c.calls), 2)

    def test_time_cap_enforced(self):
        def slow(prompt):
            time.sleep(0.4)
            if "ROLE: planner" in prompt:
                return plan("a", "b", "c")
            return accept() if "ROLE: reviewer" in prompt else w("x")
        c = MockModelClient(default=slow)
        t0 = time.monotonic()
        r = P(c, max_seconds=0.5).run("x")
        self.assertEqual(r["status"], "failed", r)
        self.assertEqual(r["failure_kind"], "limit_exceeded")
        self.assertIn("time", r["error"])
        self.assertLess(time.monotonic() - t0, 5)
        self.assertLessEqual(r["model_calls"], 3)

    def test_empty_request(self):
        r = P(good()).run("   ")
        self.assertEqual(r["failure_kind"], "invalid_input")
        self.assertEqual(r["model_calls"], 0)


class TestRunnerModes(unittest.TestCase):
    def go(self, api, client, **kw):
        lines = []
        rc = gr.run(env(**kw), api=api, client=client, out=lines.append)
        self.log = "\n".join(lines)
        return rc

    def test_single_call_path_unchanged(self):
        api = FakeAPI()
        api.add(1, labels=("task",))
        c = good("42")
        self.assertEqual(self.go(api, c), 0, self.log)
        self.assertEqual(len(c.calls), 1)
        body = api.comments_by[1][0]["body"]
        self.assertIn("**Answer** (verified)", body)
        self.assertNotIn("pipeline", body.lower())
        self.assertEqual(api.issues[1]["state"], "closed")

    def test_pipeline_label_runs_pipeline_and_comment_shows_steps(self):
        for label in ("pipeline", "deep"):
            api = FakeAPI()
            api.add(7, labels=(label,))
            c = MockModelClient(plan("a", "b"), w("one"), w("final"), accept())
            self.assertEqual(self.go(api, c), 0, self.log)
            body = api.comments_by[7][0]["body"]
            self.assertIn("status=completed", body)
            self.assertIn("Mode: pipeline", body)
            self.assertIn("planner: completed", body)
            self.assertIn("step 1 `s1`", body)
            self.assertIn("step 2 `s2`", body)
            self.assertIn("verifier `role:worker` passed", body)
            self.assertIn("review 1: **accept**", body)
            self.assertIn("model calls 4", body)
            self.assertIn("final", body)
            self.assertEqual(api.issues[7]["state"], "closed")

    def test_mixed_issues_each_get_their_mode(self):
        api = FakeAPI()
        api.add(1, labels=("task",))
        api.add(2, labels=("pipeline",))
        c = MockModelClient(
            default=lambda p: (plan("only") if "ROLE: planner" in p else
                               accept() if "ROLE: reviewer" in p else w("ans")))
        self.assertEqual(self.go(api, c), 0, self.log)
        self.assertNotIn("Mode: pipeline", api.comments_by[1][0]["body"])
        self.assertIn("Mode: pipeline", api.comments_by[2][0]["body"])
        self.assertTrue(all(i["state"] == "closed" for i in api.issues.values()))

    def test_both_labels_prefers_pipeline_and_is_listed_once(self):
        api = FakeAPI()
        api.add(3, labels=("task", "deep"))
        c = MockModelClient(plan("a"), w("x"), accept())
        self.assertEqual(self.go(api, c), 0, self.log)
        self.assertEqual(len(api.comments_by[3]), 1)
        self.assertIn("Mode: pipeline", api.comments_by[3][0]["body"])

    def test_pipeline_failure_comment_shows_kind_and_steps_and_stays_open(self):
        api = FakeAPI()
        api.add(4, labels=("pipeline",))
        c = MockModelClient(plan("a", "b"), w("one"), ModelAuthError("nope"))
        self.assertEqual(self.go(api, c), 0, self.log)
        body = api.comments_by[4][0]["body"]
        self.assertIn("status=failed", body)
        self.assertIn("failure_kind: `permanent`", body)
        self.assertIn("failed at: `step:s2`", body)
        self.assertIn("step 1 `s1`", body)
        self.assertIn("verifier `role:worker` passed", body)
        self.assertEqual(api.issues[4]["state"], "open")

    def test_pipeline_rejected_twice_comment(self):
        api = FakeAPI()
        api.add(5, labels=("pipeline",))
        c = MockModelClient(plan("a"), w("d"), reject("bad"), w("e"), reject("worse"))
        self.assertEqual(self.go(api, c), 0, self.log)
        body = api.comments_by[5][0]["body"]
        self.assertIn("review_rejected", body)
        self.assertIn("review 2: **reject**", body)
        self.assertEqual(api.issues[5]["state"], "open")

    def test_pipeline_mentions_neutralized(self):
        api = FakeAPI()
        api.add(6, labels=("pipeline",))
        c = MockModelClient(plan("ping @someone"), w("hi @team"), accept())
        self.go(api, c)
        body = api.comments_by[6][0]["body"]
        self.assertNotIn("@team", body)
        self.assertNotIn("@someone", body)

    def test_already_answered_pipeline_issue_not_rerun(self):
        api = FakeAPI()
        api.add(8, labels=("pipeline",), comments=(gr.marker(8, "completed"),))
        c = MockModelClient()
        self.assertEqual(self.go(api, c), 0, self.log)
        self.assertEqual(c.calls, [])
        self.assertEqual(api.issues[8]["state"], "closed")

    def test_untrusted_author_pipeline_issue_skipped(self):
        api = FakeAPI()
        api.add(9, labels=("pipeline",), assoc="NONE")
        c = MockModelClient()
        self.go(api, c)
        self.assertEqual(c.calls, [])
        self.assertEqual(api.comments_by[9], [])


if __name__ == "__main__":
    unittest.main()
