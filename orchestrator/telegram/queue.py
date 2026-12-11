"""Two ways to reach the queue, one interface.

The front does not run work and does not keep state about work. It hands a task to
the service that already exists and reads the verdict back:

* ``InboxQueue`` writes the documented inbox file and reads ``results/<id>.json``,
  ``inbox/accepted/`` and ``inbox/rejected/``. It needs no token and no port, and
  it is the default because it is the same door the CLI uses.
* ``HttpQueue`` speaks to ``orchestrator.http_api`` when the operator has turned it
  on. It is the only one of the two that can cancel a task.

Both refuse a duplicate task id before writing anything, so a redelivered update
cannot run the same work twice.
"""
import json
import os
import re
import urllib.error
import urllib.request

ID_OK = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MAX_PROMPT_CHARS = 100000


class QueueError(Exception):
    def __init__(self, message, kind="queue"):
        super().__init__(message)
        self.kind = kind


def _atomic_json(path, doc):
    tmp = "%s.tmp-%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class InboxQueue(object):
    """The directory protocol, as a client."""

    def __init__(self, base_dir, *, max_attempts=None):
        self.base_dir = os.path.abspath(base_dir)
        self.inbox = os.path.join(self.base_dir, "inbox")
        self.results = os.path.join(self.base_dir, "results")
        self.max_attempts = max_attempts
        os.makedirs(self.inbox, exist_ok=True)

    def describe(self):
        return {"kind": "inbox", "base_dir": self.base_dir}

    def submit(self, task_id, prompt, requires=("llm",), effect=None, max_attempts=None):
        if not ID_OK.match(str(task_id or "")):
            raise QueueError("bad task id %r" % (task_id,), kind="input")
        prompt = prompt or ""
        if not prompt.strip():
            raise QueueError("empty prompt", kind="input")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise QueueError("prompt is %d characters; the limit is %d"
                             % (len(prompt), MAX_PROMPT_CHARS), kind="input")
        requires = list(requires or ["llm"])
        if not requires or not all(isinstance(r, str) and r for r in requires):
            raise QueueError("requires must be a non-empty list of strings", kind="input")
        doc = {"id": task_id, "prompt": prompt, "requires": requires}
        attempts = max_attempts or self.max_attempts
        if attempts:
            doc["max_attempts"] = int(attempts)
        if effect:
            doc["effect"] = effect
        final = os.path.join(self.inbox, task_id + ".json")
        accepted = os.path.join(self.inbox, "accepted", task_id + ".json")
        rejected = os.path.join(self.inbox, "rejected", task_id + ".json")
        if os.path.exists(final) or os.path.exists(accepted) or os.path.exists(rejected):
            raise QueueError("task %r already exists in the inbox" % task_id, kind="duplicate")
        try:
            _atomic_json(final, doc)
        except OSError as e:
            raise QueueError("cannot write the task file: %s" % e)
        return task_id

    def status(self, task_id):
        result = _read_json(os.path.join(self.results, task_id + ".json"))
        if isinstance(result, dict):
            return {"state": result.get("status") or "completed", "terminal": True,
                    "result": result}
        reason = _read_json(os.path.join(self.inbox, "rejected", task_id + ".json.reason"))
        if isinstance(reason, dict):
            return {"state": "rejected", "terminal": True,
                    "reason": str(reason.get("reason") or "refused by the service")}
        if os.path.exists(os.path.join(self.inbox, "accepted", task_id + ".json")):
            return {"state": "accepted", "terminal": False}
        if os.path.exists(os.path.join(self.inbox, task_id + ".json")):
            return {"state": "waiting", "terminal": False}
        return {"state": "unknown", "terminal": False}

    def result(self, task_id):
        doc = _read_json(os.path.join(self.results, task_id + ".json"))
        return doc if isinstance(doc, dict) else None

    def cancel(self, task_id):
        """The directory protocol has no cancel: the service owns the queue, and a
        file dropped into inbox/ cannot reach back into it."""
        return False

    def can_cancel(self):
        return False


class HttpQueue(object):
    """The loopback API, as a client."""

    def __init__(self, base_url="http://127.0.0.1:8765", token=None, *, timeout=10.0,
                 opener=None):
        if not token:
            raise QueueError("the HTTP front needs a bearer token", kind="config")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = float(timeout)
        self._opener = opener or self._urlopen

    def describe(self):
        return {"kind": "http", "base_url": self.base_url}

    def _urlopen(self, method, url, payload, timeout):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + self._token})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = json.loads(e.read().decode() or "{}")
            except Exception:  # noqa: BLE001 - the status is what matters
                pass
            raise QueueError(str((body or {}).get("error") or "HTTP %s" % e.code),
                             kind="http_%s" % e.code)
        except (urllib.error.URLError, OSError) as e:
            raise QueueError("cannot reach the API: %s" % e, kind="network")

    def submit(self, task_id, prompt, requires=("llm",), effect=None, max_attempts=None):
        body = {"id": task_id, "prompt": prompt, "requires": list(requires or ["llm"])}
        if effect:
            body["effect"] = effect
        if max_attempts:
            body["max_attempts"] = int(max_attempts)
        self._opener("POST", self.base_url + "/tasks", body, self.timeout)
        return task_id

    def status(self, task_id):
        try:
            doc = self._opener("GET", "%s/tasks/%s" % (self.base_url, task_id), None, self.timeout)
        except QueueError as e:
            if e.kind == "http_404":
                return {"state": "unknown", "terminal": False}
            raise
        state = str((doc or {}).get("status") or "unknown")
        out = {"state": state, "terminal": state in ("completed", "failed", "canceled")}
        if (doc or {}).get("error"):
            out["reason"] = doc["error"]
        return out

    def result(self, task_id):
        try:
            return self._opener("GET", "%s/tasks/%s/result" % (self.base_url, task_id),
                                None, self.timeout)
        except QueueError as e:
            if e.kind == "http_404":
                return None
            raise

    def cancel(self, task_id):
        try:
            self._opener("DELETE", "%s/tasks/%s" % (self.base_url, task_id), None, self.timeout)
            return True
        except QueueError:
            return False

    def can_cancel(self):
        return True
