"""A read-only web task: the model reads pages and answers, and that is all it can do.

    python3 scripts/web_task.py "<the task>"

This is the stand-in for a browser-execution agent. It can fetch a public page and
read it; it cannot sign in, fill a form, post, message anyone, or pay - the script has
no code path for any of those, so a task that needs one fails honestly instead of
half-doing it. Every step is bounded: a fixed number of fetches, a size cap and a
timeout per page, and the loop ends with an answer or with a plain statement that it
could not get there.
"""
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orchestrator.modelclient import ModelError  # noqa: E402
from orchestrator.service import build_client  # noqa: E402

MAX_STEPS = 4
MAX_BYTES = 200_000
MAX_PAGE_CHARS = 6000
TIMEOUT = 20.0
UA = "Mozilla/5.0 (compatible; instinct-web-task/1.0)"

PLAN_PROMPT = """You are a careful research agent with one tool: fetching a public web page.

Task from the owner:
%s

Pages already read:
%s

Answer with JSON only, one of:
  {"action": "fetch", "url": "https://..."}
  {"action": "answer", "text": "..."}

Rules: fetch only public http(s) pages. You cannot sign in, submit a form, buy
anything, post, or send a message, so never plan those - if the task needs one, answer
saying plainly that it needs the owner's own action. Answer in the language of the
task. Prefer the page that owns the fact.
"""

_SCRIPT = re.compile(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>")
_TAG = re.compile(r"(?s)<[^>]+>")
_SPACE = re.compile(r"[ \t\r\f\v]+")
_BLANKS = re.compile(r"\n{3,}")


def html_to_text(raw):
    """Readable text from a page, without its markup."""
    text = _SCRIPT.sub(" ", raw)
    text = _TAG.sub(" ", text)
    text = html.unescape(text)
    text = _SPACE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return _BLANKS.sub("\n\n", text).strip()


def parse_step(raw):
    """One decision from the model, or None when it did not give a usable one."""
    if not raw:
        return None
    text = raw.strip()
    fence = re.match(r"(?s)^```[A-Za-z0-9_-]*\n(.*)\n```$", text)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        doc = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    action = str(doc.get("action") or "").strip().lower()
    if action == "fetch":
        url = str(doc.get("url") or "").strip()
        return ("fetch", url) if url else None
    if action == "answer":
        return ("answer", str(doc.get("text") or "").strip())
    return None


def safe_url(url):
    """Only a public http(s) URL; never a file, a local address or another scheme."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    host = parts.hostname or ""
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local"):
        return None
    return urllib.parse.urlunsplit(parts)


def fetch(url, opener=None):
    """The page's readable text, or a one-line reason it could not be read."""
    url = safe_url(url)
    if url is None:
        return None, "not a public http(s) URL"
    opener = opener or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                              "Accept": "text/html,application/xhtml+xml"})
    try:
        with opener(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return None, "HTTP %s" % e.code
    except Exception as e:  # noqa: BLE001 - a page that cannot be read is a step, not a crash
        return None, "%s: %s" % (type(e).__name__, str(e)[:120])
    text = html_to_text(raw)[:MAX_PAGE_CHARS]
    return text, None


def run(prompt, client, fetch=fetch, max_steps=MAX_STEPS):
    read = []
    for _step in range(max_steps):
        seen = "\n\n".join("- %s\n%s" % (u, t[:1500]) for u, t in read) or "(none yet)"
        try:
            raw = client.generate(PLAN_PROMPT % (prompt, seen))
        except ModelError as e:
            return None, "the model could not be reached (%s)" % getattr(e, "kind", "model_error")
        decision = parse_step(raw)
        if decision is None:
            # An unusable plan is not a second chance: the model's own words are the answer.
            return raw.strip(), None
        action, value = decision
        if action == "answer":
            return value, None
        text, err = fetch(value)
        if err:
            read.append((value, "(could not read: %s)" % err))
            continue
        read.append((value, text))
    seen = "\n\n".join("- %s\n%s" % (u, t[:1500]) for u, t in read)
    try:
        return client.generate("Using only these pages, answer the task in the task's own "
                               "language. Say what you could not check.\n\nTask: %s\n\n%s"
                               % (prompt, seen)).strip(), None
    except ModelError as e:
        return None, "the model could not be reached (%s)" % getattr(e, "kind", "model_error")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    prompt = argv[0] if argv else ""
    if not prompt.strip():
        sys.stderr.write("usage: web_task.py <task>\n")
        return 2
    client = build_client({"model": "auto"})
    answer, err = run(prompt, client)
    if err:
        sys.stderr.write("web_task: %s\n" % err)
        return 1
    sys.stdout.write((answer or "").strip() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
