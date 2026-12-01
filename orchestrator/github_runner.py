"""GitHub issues -> orchestrator -> verified comment. Standard library only.

    python -m orchestrator.github_runner

A GitHub issue with the task label is a task. One run:
  1. lists open issues with the label (oldest first),
  2. skips issues that already carry a result marker comment, are pull requests,
     or were opened by someone who is not allowed,
  3. takes at most MAX_ISSUES_PER_RUN of the rest and runs them through the real
     Service/Orchestrator path (workers, retries, verification),
  4. posts a comment per issue: the verified answer, or the honest failure with its
     failure_kind. The issue is closed ONLY when the result is verified.

Idempotency lives in the issue itself, not in local state (a CI runner starts empty):
every comment this tool posts begins with a hidden marker
    <!-- orchestrator-result:v1 issue=N status=completed|failed -->
Any issue that has a marker comment is never run again. A failed issue stays open
with its failure comment; delete that comment to make the next run retry it. If an
issue has a "completed" marker but is still open (the close call failed earlier),
the run only closes it.

Environment:
    GITHUB_TOKEN          required. Needs "issues: write" on the repo.
    GITHUB_REPOSITORY     required, "owner/name".
    GEMINI_API_KEY        required unless ALLOW_MOCK=1 (so a missing key fails loudly
                          instead of silently answering with the mock model).
    GEMINI_MODEL          optional model name.
    TASK_LABEL            label that marks a task issue (default "task").
    MAX_ISSUES_PER_RUN    cap on issues processed per run (default 5).
    ISSUE_TIMEOUT         seconds per model attempt (default 120).
    MAX_ATTEMPTS          attempts per issue (default 2).
    MAX_RUN_SECONDS       wall-clock limit for the whole run (default 600).
    ALLOWED_ISSUE_AUTHORS comma-separated logins allowed to create tasks. Default:
                          author_association OWNER, MEMBER or COLLABORATOR.
    GITHUB_API_URL        default https://api.github.com
    ALLOW_MOCK            "1" lets the run use the mock model (tests, dry runs).

Exit codes: 0 all fine, 1 at least one API or processing error, 2 bad configuration.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from .agent import RESULT_ACCEPTANCE  # noqa: F401  (documented result contract)
from .modelclient import DEFAULT_KEY_ENV
from .service import Service, build_client, load_config, ConfigError
from .submit import submit as submit_task

MARKER_RE = re.compile(r"<!--\s*orchestrator-result:v1\s+issue=(\d+)\s+status=(completed|failed)\s*-->")
TRUSTED_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
MAX_COMMENT_CHARS = 60000
MAX_BODY_CHARS = 20000
PROMPT_WRAPPER = ('Answer the task below. Reply as a JSON object {"answer": "<your answer as a '
                  'string>"} and nothing else.\n\nTask title: %s\n\nTask details:\n%s')


class RunnerConfigError(ValueError):
    pass


class GitHubError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class GitHubAPI:
    """Minimal GitHub REST client. `opener(request, timeout=...)` is injectable."""

    def __init__(self, token, repo, base_url="https://api.github.com", opener=None, timeout=30):
        self.token = token
        self.repo = repo
        self.base = base_url.rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self.timeout = timeout

    def request(self, method, path, body=None, params=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "orchestrator-github-runner",
            "Content-Type": "application/json"})
        try:
            resp = self._opener(req, timeout=self.timeout)
            raw = resp.read()
            close = getattr(resp, "close", None)
            if callable(close):
                close()
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            raise GitHubError("GitHub API %s %s failed: HTTP %s %s" % (method, path, e.code, detail),
                              status=e.code)
        except (urllib.error.URLError, OSError) as e:
            raise GitHubError("GitHub API %s %s unreachable: %r" % (method, path, e))
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except ValueError as e:
            raise GitHubError("GitHub API %s %s returned invalid JSON: %s" % (method, path, e))

    def pages(self, path, params=None, max_pages=10):
        out = []
        for page in range(1, max_pages + 1):
            p = dict(params or {}, per_page=100, page=page)
            chunk = self.request("GET", path, params=p)
            if not isinstance(chunk, list):
                raise GitHubError("GitHub API GET %s returned %s, expected a list"
                                  % (path, type(chunk).__name__))
            out.extend(chunk)
            if len(chunk) < 100:
                break
        return out

    # convenience wrappers
    def open_task_issues(self, label):
        return self.pages("/repos/%s/issues" % self.repo,
                          {"state": "open", "labels": label, "sort": "created", "direction": "asc"},
                          max_pages=1)

    def comments(self, number):
        return self.pages("/repos/%s/issues/%d/comments" % (self.repo, number))

    def post_comment(self, number, body):
        return self.request("POST", "/repos/%s/issues/%d/comments" % (self.repo, number), {"body": body})

    def close_issue(self, number):
        return self.request("PATCH", "/repos/%s/issues/%d" % (self.repo, number),
                            {"state": "closed", "state_reason": "completed"})


def _int_env(env, name, default, lo=1, hi=100000):
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        v = int(str(raw).strip())
    except ValueError:
        raise RunnerConfigError("%s must be an integer, got %r" % (name, raw))
    if not lo <= v <= hi:
        raise RunnerConfigError("%s must be between %d and %d" % (name, lo, hi))
    return v


def settings(env):
    token = (env.get("GITHUB_TOKEN") or "").strip()
    if not token:
        raise RunnerConfigError("GITHUB_TOKEN is not set. In Actions pass "
                                "secrets.GITHUB_TOKEN with 'issues: write' permission.")
    repo = (env.get("GITHUB_REPOSITORY") or "").strip()
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        raise RunnerConfigError("GITHUB_REPOSITORY must look like owner/name, got %r" % repo)
    allow_mock = env.get("ALLOW_MOCK") == "1"
    if not allow_mock and not (env.get(DEFAULT_KEY_ENV) or "").strip():
        raise RunnerConfigError("%s is not set. Refusing to run: without it the system would "
                                "answer with the mock model. Add it as a repository secret."
                                % DEFAULT_KEY_ENV)
    authors = [a.strip().lower() for a in (env.get("ALLOWED_ISSUE_AUTHORS") or "").split(",") if a.strip()]
    return {
        "token": token, "repo": repo, "allow_mock": allow_mock,
        "label": (env.get("TASK_LABEL") or "task").strip(),
        "max_issues": _int_env(env, "MAX_ISSUES_PER_RUN", 5, 1, 50),
        "issue_timeout": _int_env(env, "ISSUE_TIMEOUT", 120, 1, 3600),
        "max_attempts": _int_env(env, "MAX_ATTEMPTS", 2, 1, 10),
        "max_run_seconds": _int_env(env, "MAX_RUN_SECONDS", 600, 10, 20000),
        "authors": authors,
        "api_url": (env.get("GITHUB_API_URL") or "https://api.github.com").strip(),
    }


def neutralize(text):
    """Stop model/issue text from pinging people or teams."""
    return str(text).replace("@", "@\u200b")


def marker(number, status):
    return "<!-- orchestrator-result:v1 issue=%d status=%s -->" % (number, status)


def find_marker(comments, number):
    """Return 'completed', 'failed' or None. A completed marker wins."""
    found = None
    for c in comments:
        for m in MARKER_RE.finditer((c or {}).get("body") or ""):
            if int(m.group(1)) == number:
                if m.group(2) == "completed":
                    return "completed"
                found = "failed"
    return found


def author_allowed(issue, cfg):
    login = ((issue.get("user") or {}).get("login") or "").lower()
    if cfg["authors"]:
        return login in cfg["authors"]
    return issue.get("author_association") in TRUSTED_ASSOCIATIONS


def build_prompt(issue):
    title = (issue.get("title") or "").strip()
    body = (issue.get("body") or "").strip() or "(no details)"
    return PROMPT_WRAPPER % (title, body)


def _answer_text(answer):
    if isinstance(answer, str):
        return answer
    return "```json\n%s\n```" % json.dumps(answer, indent=2, sort_keys=True)


def completed_comment(number, result, model_name):
    out = result.get("output") or {}
    ver = result.get("verification") or {}
    answer = neutralize(_answer_text(out.get("answer")))
    if len(answer) > MAX_COMMENT_CHARS:
        answer = answer[:MAX_COMMENT_CHARS] + "\n\n[truncated]"
    return "\n".join([
        marker(number, "completed"),
        "**Answer** (verified)", "", answer, "", "---",
        "model `%s` · verifier `%s` passed · attempts %s · task `issue-%d`"
        % (model_name, ver.get("verifier"), result.get("attempts"), number)])


def failed_comment(number, result):
    err = neutralize(result.get("error") or "no error detail")[:2000]
    return "\n".join([
        marker(number, "failed"),
        "**Could not produce a verified answer.**", "",
        "- failure_kind: `%s`" % result.get("failure_kind"),
        "- attempts: %s" % result.get("attempts"),
        "- error: %s" % err, "",
        "This issue stays open. Delete this comment to make the next run try again."])


def _nonempty_answer(ctx):
    r = ctx.result
    ok = isinstance(r, dict) and isinstance(r.get("answer"), (str, list, dict, int, float)) \
        and str(r.get("answer")).strip() != ""
    return ok, [] if ok else ["answer is missing or empty"]


def run(env=None, api=None, client=None, out=print):
    """Returns the process exit code. `api` and `client` are injectable for tests."""
    env = dict(os.environ if env is None else env)
    try:
        cfg = settings(env)
    except RunnerConfigError as e:
        out("config error: %s" % e)
        return 2
    api = api or GitHubAPI(cfg["token"], cfg["repo"], cfg["api_url"])
    errors = 0
    try:
        issues = api.open_task_issues(cfg["label"])
    except GitHubError as e:
        out("error: cannot list issues: %s" % e)
        return 1

    pending = []        # (number, issue)
    for issue in issues:
        if len(pending) >= cfg["max_issues"]:
            break
        number = issue.get("number")
        if not isinstance(number, int) or "pull_request" in issue:
            continue
        if not author_allowed(issue, cfg):
            out("issue #%d: skipped, author not allowed" % number)
            continue
        try:
            state = find_marker(api.comments(number), number)
        except GitHubError as e:
            out("issue #%d: cannot read comments: %s" % (number, e))
            errors += 1
            continue
        if state == "completed":
            out("issue #%d: already answered; closing it" % number)
            try:
                api.close_issue(number)
            except GitHubError as e:
                out("issue #%d: close failed: %s" % (number, e))
                errors += 1
            continue
        if state == "failed":
            out("issue #%d: already has a failure comment, skipped" % number)
            continue
        body = issue.get("body") or ""
        pending.append((number, issue, len(body) > MAX_BODY_CHARS))

    if not pending:
        out("nothing to do")
        return 1 if errors else 0

    base = tempfile.mkdtemp(prefix="orch-gh-")
    try:
        sv_cfg = {"base_dir": base, "exit_when_idle": True, "workers": 2,
                  "attempt_timeout": float(cfg["issue_timeout"]),
                  "max_attempts": cfg["max_attempts"],
                  "max_run_seconds": float(cfg["max_run_seconds"]),
                  "lease_seconds": float(max(30, cfg["issue_timeout"] + 10)),
                  "ownership_ttl": 30.0, "shutdown_grace": 5.0, "poll_interval": 0.05,
                  "model": "auto"}
        if (env.get("GEMINI_MODEL") or "").strip():
            sv_cfg["gemini_model"] = env["GEMINI_MODEL"].strip()
        try:
            svc_client = client or build_client(load_config(sv_cfg), env)
            svc = Service(sv_cfg, client=svc_client)
        except ConfigError as e:
            out("config error: %s" % e)
            return 2
        svc.extra_verifiers["nonempty_answer"] = _nonempty_answer
        queued = {}
        for number, issue, too_long in pending:
            tid = "issue-%d" % number
            if too_long:
                queued[number] = {"id": tid, "status": "failed", "attempts": 0,
                                  "failure_kind": "invalid_input",
                                  "error": "issue body is longer than %d characters" % MAX_BODY_CHARS}
                continue
            doc = build_prompt(issue)
            submit_task(doc, base, task_id=tid, max_attempts=cfg["max_attempts"],
                        acceptance_name="nonempty_answer")
            queued[number] = None
        reason = svc.run()
        out("service run finished: %s" % reason)
        model_name = getattr(svc_client, "model", None) or svc_client.name
        for number, issue, _ in pending:
            result = queued[number]
            if result is None:
                path = os.path.join(base, "results", "issue-%d.json" % number)
                if not os.path.exists(path):
                    out("issue #%d: not finished this run (left untouched, will retry next run)" % number)
                    continue
                with open(path) as f:
                    result = json.load(f)
            errors += _publish(api, number, result, model_name, out)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return 1 if errors else 0


def _publish(api, number, result, model_name, out):
    """Post the comment, then close if verified. Returns number of errors (0 or 1)."""
    try:
        # re-check right before writing: never double-post
        if find_marker(api.comments(number), number):
            out("issue #%d: answered concurrently, nothing posted" % number)
            return 0
        if result.get("status") == "completed":
            api.post_comment(number, completed_comment(number, result, model_name))
            api.close_issue(number)
            out("issue #%d: verified answer posted, closed" % number)
        else:
            api.post_comment(number, failed_comment(number, result))
            out("issue #%d: FAILED (%s), failure comment posted, left open"
                % (number, result.get("failure_kind")))
        return 0
    except GitHubError as e:
        out("issue #%d: GitHub error while publishing: %s" % (number, e))
        return 1


def main(argv=None):
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
