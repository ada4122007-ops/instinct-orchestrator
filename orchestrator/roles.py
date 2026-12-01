"""Named roles for the multi-agent pipeline.

A role is three things: an instruction (how its prompt is built), an output
contract (what the model is told to return), and an independent verifier (a pure
function that checks the model's output without trusting it).

Every role speaks the existing worker contract, a JSON object {"answer": <value>},
so ModelWorker, the orchestrator and its verification engine are reused unchanged.
The role-specific shape lives inside "answer":

    planner   {"answer": {"steps": [{"id": "s1", "task": "..."}, ...]}}
    worker    {"answer": "<text for this one step>"}
    reviewer  {"answer": {"verdict": "accept" | "reject", "reasons": ["..."]}}

Verifiers are registered in the orchestrator's VerificationEngine under the names
"role:planner", "role:worker" and "role:reviewer" and receive the worker result as
untrusted input.
"""
import re

MAX_STEP_TASK_CHARS = 2000
MAX_STEP_OUTPUT_CHARS = 20000
HARD_MAX_STEPS = 8
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _answer(ctx):
    r = ctx.result
    if not isinstance(r, dict) or "answer" not in r:
        return None, ["result has no 'answer'"]
    return r["answer"], []


def verify_planner(ctx):
    ans, errs = _answer(ctx)
    if errs:
        return False, errs
    max_steps = min(int((ctx.payload or {}).get("max_steps") or HARD_MAX_STEPS), HARD_MAX_STEPS)
    if not isinstance(ans, dict) or not isinstance(ans.get("steps"), list):
        return False, ["plan must be an object with a 'steps' list"]
    steps = ans["steps"]
    reasons = []
    if not steps:
        reasons.append("plan has no steps")
    if len(steps) > max_steps:
        reasons.append("plan has %d steps, the limit is %d" % (len(steps), max_steps))
    seen = set()
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            reasons.append("step %d is not an object" % (i + 1))
            continue
        sid, task = s.get("id"), s.get("task")
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            reasons.append("step %d has an invalid id" % (i + 1))
        elif sid in seen:
            reasons.append("duplicate step id %r" % sid)
        else:
            seen.add(sid)
        if not isinstance(task, str) or not task.strip():
            reasons.append("step %d has an empty task" % (i + 1))
        elif len(task) > MAX_STEP_TASK_CHARS:
            reasons.append("step %d task is longer than %d characters" % (i + 1, MAX_STEP_TASK_CHARS))
    return (not reasons), reasons or ["plan is well formed"]


def verify_worker(ctx):
    ans, errs = _answer(ctx)
    if errs:
        return False, errs
    if not isinstance(ans, str) or not ans.strip():
        return False, ["step answer must be a non-empty string"]
    if len(ans) > MAX_STEP_OUTPUT_CHARS:
        return False, ["step answer is longer than %d characters" % MAX_STEP_OUTPUT_CHARS]
    return True, ["step answer present"]


def verify_reviewer(ctx):
    ans, errs = _answer(ctx)
    if errs:
        return False, errs
    if not isinstance(ans, dict) or ans.get("verdict") not in ("accept", "reject"):
        return False, ["review needs a 'verdict' of accept or reject"]
    reasons = ans.get("reasons", [])
    if not isinstance(reasons, list) or not all(isinstance(r, str) for r in reasons):
        return False, ["'reasons' must be a list of strings"]
    if ans["verdict"] == "reject" and not [r for r in reasons if r.strip()]:
        return False, ["a rejection must give at least one reason"]
    return True, ["review is well formed"]


class Role:
    def __init__(self, name, instruction, contract, verify):
        self.name = name
        self.instruction = instruction
        self.contract = contract
        self.verify = verify
        self.verifier_name = "role:" + name

    def prompt(self, body):
        return "ROLE: %s\n%s\n\n%s\n\n%s" % (self.name, self.instruction, self.contract, body)


PLANNER = Role(
    "planner",
    "You are the planner. Break the request into a short ordered list of steps. Each step must be "
    "something one writer can do on its own. The LAST step must produce the final answer to the "
    "whole request, using the results of the earlier steps. Use as few steps as the request needs.",
    'Reply as a JSON object {"answer": {"steps": [{"id": "s1", "task": "..."}, ...]}} and nothing else.',
    verify_planner)

WORKER = Role(
    "worker",
    "You are the worker. Do ONLY the step you are given, using the earlier results as input. "
    "Do not repeat the other steps. Be concrete and complete.",
    'Reply as a JSON object {"answer": "<your result for this step as a string>"} and nothing else.',
    verify_worker)

REVIEWER = Role(
    "reviewer",
    "You are the reviewer. Check whether the FINAL ANSWER fully and correctly answers the ORIGINAL "
    "REQUEST. Reject it only for a real problem (wrong, incomplete, or off-topic) and say exactly what "
    "must change. Accept it otherwise.",
    'Reply as a JSON object {"answer": {"verdict": "accept" or "reject", "reasons": ["..."]}} and nothing else.',
    verify_reviewer)

ROLES = {r.name: r for r in (PLANNER, WORKER, REVIEWER)}


def register_all(engine):
    """Register every role verifier on a VerificationEngine."""
    for r in ROLES.values():
        engine.register_callable(r.verifier_name, r.verify)
