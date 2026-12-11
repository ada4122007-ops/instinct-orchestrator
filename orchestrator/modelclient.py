"""Model client layer: the pluggable boundary between workers and LLM APIs.

Workers never talk to a provider directly. They call ``ModelClient.generate``
and handle a small, well-classified set of failures:

* ``ModelAuthError``        - no usable credentials (kind ``permanent``):
                              retrying the task cannot help until the
                              environment changes, so the failure is honest
                              and final.
* ``ModelTimeout``          - the call exceeded its budget (kind ``timeout``).
* ``ModelAPIError``         - the provider answered with an error status
                              (``retryable`` for 429/5xx, ``permanent`` for
                              other 4xx).
* ``MalformedModelOutput``  - the provider answered but the reply cannot be
                              interpreted (kind ``malformed_output``).

Two implementations ship here:

* ``MockModelClient``   - deterministic, offline, scripted; for tests.
* ``GeminiModelClient`` - stdlib-only HTTP client for the Gemini generateContent
                          API. The key comes from an environment variable
                          (default ``GEMINI_API_KEY``); when it is absent the
                          client fails cleanly with ``ModelAuthError`` before
                          any network use. No third-party packages.
"""
import datetime
import email.utils
import json
import os
import random
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_MODEL = "gemini-3.1-flash-lite"
# Names that answered a trivial prompt on the free key on 2026-12-01 (see PROBE in the stage 7
# report). Order: the proven default first, then other capacity pools.
DEFAULT_MODEL_CHAIN = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite",
                       "gemini-3.1-flash-lite-preview", "gemini-3-flash-preview")
DEFAULT_KEY_ENV = "GEMINI_API_KEY"
DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_TIMEOUT = 30.0

# Retry and backoff defaults. Both caps are global to one generate() call, never per
# provider: a chain of five providers must not multiply a consumer's budget by five.
DEFAULT_MAX_ATTEMPTS = 4          # provider calls one generate() may spend, chain-wide
DEFAULT_RETRIES_PER_ENTRY = 1     # retries of a single entry before the router moves on
DEFAULT_BACKOFF_BASE_S = 0.5      # first computed wait; doubles per retry of the same entry
DEFAULT_BACKOFF_MAX_S = 8.0       # ceiling for a computed wait (a provider's own window is not clipped)
DEFAULT_QUOTA_COOLDOWN_S = 60.0   # a 429 with no window: keep this provider out of the chain this long
DEFAULT_RETRY_AFTER_MAX_S = 120.0 # longest window this router will wait for; longer is skipped, never shortened


USAGE_LOG_ENV = "MODEL_USAGE_LOG"


def _usage(event, **fields):
    """One line per provider attempt, so usage can be seen and shared out later.

    It goes to stderr (which is the job log) and, when MODEL_USAGE_LOG names a file,
    to that file as JSON lines. It never carries a prompt or a key.
    """
    doc = {"event": event}
    doc.update({k: v for k, v in fields.items() if v is not None})
    line = "model_usage " + json.dumps(doc, ensure_ascii=False, sort_keys=True)
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - logging must never fail a call
        pass
    path = os.environ.get(USAGE_LOG_ENV)
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


class ModelError(Exception):
    """Base class for model-layer failures. `kind` matches the orchestrator's
    failure classification, so both ThreadRunner and workerlib map it without
    translation."""

    kind = "retryable"

    def __init__(self, message, kind=None):
        super().__init__(message)
        if kind is not None:
            self.kind = kind


class ModelAuthError(ModelError):
    """Missing or rejected credentials. Permanent: no retry fixes the environment."""

    kind = "permanent"


class ModelAPIError(ModelError):
    """The provider returned an error status or could not be reached.

    ``retry_after`` is the wait the provider itself asked for, in seconds, when it sent
    one (``Retry-After`` on a 429 or a 503); otherwise None. The adapters parse it, the
    router decides what to do with it, and nothing else has to know the header exists.
    """

    status = None
    retry_after = None


class ModelTimeout(ModelError, TimeoutError):
    """The model call exceeded its time budget."""

    kind = "timeout"


class MalformedModelOutput(ModelError):
    """The provider replied, but the reply cannot be interpreted."""

    kind = "malformed_output"


class EmptyModelResponse(MalformedModelOutput):
    """A 200 whose body carries no text at all.

    Its own class because the contract gives it its own row (retry once, then fall back),
    and because "the provider said nothing" is a different operational story from "the
    provider said something this client could not read". It still subclasses
    MalformedModelOutput, so every existing caller that catches the parent keeps working.
    """

    kind = "empty_response"


class ModelForbidden(ModelError):
    """HTTP 403: a configuration fault on this provider (an IP rule, a model not enabled).

    Not retried, because the request will keep being refused, but the router does move on:
    another provider may serve the same request, and the refusal has to be surfaced.
    """

    kind = "forbidden"
    status = 403


class ContentRefusal(ModelError):
    """The provider refused on policy grounds. A refusal is an answer.

    Final and never routed to another provider: asking a second provider the same question
    to get a different answer would be using fallback to bypass a policy decision.
    """

    kind = "content_refusal"


class InvalidModelOutputSchema(ModelError):
    """A usable reply that does not fit the shape the consumer asked for.

    One repair attempt belongs to whoever asked for the shape; the router neither retries
    the provider nor walks, because another provider would return the same shape problem.
    """

    kind = "invalid_output_schema"


def parse_retry_after(value, *, now=None):
    """A provider's ``Retry-After`` header -> seconds to wait, or None when unusable.

    Both forms RFC 9110 allows are accepted: a delta in seconds ("120", "0") and an
    HTTP-date ("Wed, 21 Oct 2026 07:28:00 GMT"). A date in the past is 0, and anything
    that is neither is None (no window was really given), so a garbled header never
    turns into a silent wait. The value comes back exactly as the provider gave it:
    whether the router is willing to wait that long is ``RetryPolicy.honour``'s decision,
    and a window it will not wait for is never shortened.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if seconds != seconds or seconds in (float("inf"), float("-inf")):
            return None
        return max(0.0, seconds)
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    base = datetime.datetime.now(datetime.timezone.utc) if now is None else now
    return max(0.0, (when - base).total_seconds())


def retry_after_from(err):
    """The parsed ``Retry-After`` of an HTTP error object, or None."""
    headers = getattr(err, "headers", None)
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None
    try:
        return parse_retry_after(getter("Retry-After"))
    except Exception:
        return None


UNHONOURABLE = object()
"""Returned by ``RetryPolicy.honour`` for a window this router will not wait for.

A declared window is never shortened and never ignored: the provider is left out of the
chain for the window it asked for, so the router cannot re-ask it early by accident.
"""


class RetryPolicy:
    """How one ``generate()`` spends provider calls and waits.

    Two caps, both global to the call: ``max_attempts`` counts every provider call in
    the chain, and ``max_elapsed_s`` bounds the whole call, so a longer chain does not
    buy more time. A provider's own ``Retry-After`` wins over the computed backoff, and
    no wait is taken that would land past the consumer's deadline: a window longer than
    the caller can afford is not ours to wait for, so the router falls back instead of
    stalling a task that has somewhere else to go.

    ``sleep`` and ``clock`` are injected so tests never wait and never race a real clock.
    Every wait actually taken is recorded in ``waits`` for the task evidence.
    """

    def __init__(self, *, max_attempts=DEFAULT_MAX_ATTEMPTS, retries_per_entry=DEFAULT_RETRIES_PER_ENTRY,
                 base_s=DEFAULT_BACKOFF_BASE_S, max_s=DEFAULT_BACKOFF_MAX_S, max_elapsed_s=None,
                 quota_cooldown_s=DEFAULT_QUOTA_COOLDOWN_S, retry_after_max_s=DEFAULT_RETRY_AFTER_MAX_S,
                 jitter=0.0, sleep=None, clock=None):
        self.max_attempts = None if max_attempts is None else max(1, int(max_attempts))
        self.retries_per_entry = max(0, int(retries_per_entry))
        self.base_s = max(0.0, float(base_s))
        self.max_s = max(0.0, float(max_s))
        self.max_elapsed_s = None if max_elapsed_s is None else max(0.1, float(max_elapsed_s))
        self.quota_cooldown_s = max(0.0, float(quota_cooldown_s))
        self.retry_after_max_s = None if retry_after_max_s is None else max(0.0, float(retry_after_max_s))
        self.jitter = min(1.0, max(0.0, float(jitter)))
        self.waits = []
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._random = random.Random(0)

    @classmethod
    def disabled(cls):
        """No retries and no waits: one call per entry, exactly the pre-policy behaviour.

        This is the default for a bare ``FallbackChain`` so that mocks, tests and every
        existing caller keep their behaviour byte for byte; a production chain gets the
        real policy from ``build_client``. There is no attempt cap here because the cap
        exists to bound retries, and with no retries the chain still gives every entry
        exactly one call, as it always did.
        """
        return cls(max_attempts=None, retries_per_entry=0, base_s=0.0, max_s=0.0,
                   quota_cooldown_s=0.0, retry_after_max_s=0.0)

    def now(self):
        return self._clock()

    def backoff(self, retry_index):
        """Computed wait before retry number ``retry_index`` (0-based), capped at ``max_s``."""
        if self.base_s <= 0.0:
            return 0.0
        wait = self.base_s * (2 ** max(0, int(retry_index)))
        if self.jitter:
            wait = wait * (1.0 + self.jitter * (self._random.random() - 0.5))
        return max(0.0, min(self.max_s, wait))

    def honour(self, retry_after):
        """A provider's window as a wait we are willing to take.

        ``None`` when the provider sent no window at all (the caller then uses its
        computed backoff), the number of seconds when the window fits inside
        ``retry_after_max_s``, and ``UNHONOURABLE`` when it does not.

        An unhonourable window is not a licence to ask again sooner: retrying before the
        window the provider declared breaks its instruction, and shortening the window is
        the same thing with extra steps. ``MODEL_RETRY_AFTER_MAX_S=0`` therefore means
        "this router never waits", not "ignore the window and retry at once": the caller
        leaves the provider out for the window it asked for and falls over.
        """
        if retry_after is None:
            return None
        seconds = max(0.0, float(retry_after))
        limit = self.retry_after_max_s
        if limit is not None and seconds > limit:
            return UNHONOURABLE
        return seconds

    def wait(self, seconds, **meta):
        """Take one wait, recording it. A zero wait is recorded but not slept."""
        seconds = max(0.0, float(seconds))
        entry = dict(meta)
        entry["seconds"] = round(seconds, 3)
        self.waits.append(entry)
        if seconds > 0.0:
            self._sleep(seconds)
        return seconds


def _env_number(environ, name, cast, default):
    raw = (environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


def retry_policy_from(environ):
    """The production retry policy, tunable from the environment without a code change.

    Every knob is optional and a value that does not parse falls back to the default, so a
    typo in one variable cannot leave a chain with no cap at all. A zero ``max_elapsed_s``
    is not accepted: an unbounded call is what this policy exists to prevent.
    """
    return RetryPolicy(
        max_attempts=_env_number(environ, "MODEL_MAX_ATTEMPTS", int, DEFAULT_MAX_ATTEMPTS),
        retries_per_entry=_env_number(environ, "MODEL_RETRIES_PER_ENTRY", int, DEFAULT_RETRIES_PER_ENTRY),
        base_s=_env_number(environ, "MODEL_BACKOFF_BASE_S", float, DEFAULT_BACKOFF_BASE_S),
        max_s=_env_number(environ, "MODEL_BACKOFF_MAX_S", float, DEFAULT_BACKOFF_MAX_S),
        max_elapsed_s=_env_number(environ, "MODEL_MAX_ELAPSED_S", float, None),
        quota_cooldown_s=_env_number(environ, "MODEL_QUOTA_COOLDOWN_S", float, DEFAULT_QUOTA_COOLDOWN_S),
        retry_after_max_s=_env_number(environ, "MODEL_RETRY_AFTER_MAX_S", float, DEFAULT_RETRY_AFTER_MAX_S),
    )


class ModelClient:
    """Interface every model client implements."""

    name = "base"

    def generate(self, prompt, *, timeout=None):
        """Return the model's reply text for `prompt`.

        Raises a ModelError subclass on any failure; never returns None.
        """
        raise NotImplementedError


class MockModelClient(ModelClient):
    """Scripted offline client for tests and zero-budget runs.

    Each queued item is either a string (returned verbatim), an exception
    (raised), or a callable taking the prompt (its return value is returned).
    Every call is recorded in ``calls`` as {"prompt", "timeout"}.

    ``default`` is the open-ended reply for when the script is exhausted: a
    string, a callable taking the prompt, or None (the default), which keeps
    the strict behaviour of raising ModelError on exhaustion. A service that
    runs without an API key uses a default so it can answer forever.
    """

    name = "mock"

    def __init__(self, *script, default=None):
        self._script = list(script)
        self._default = default
        self.calls = []

    def generate(self, prompt, *, timeout=None):
        self.calls.append({"prompt": prompt, "timeout": timeout})
        if not self._script:
            if self._default is None:
                raise ModelError("MockModelClient script exhausted after %d call(s)"
                                 % len(self.calls))
            item = self._default
        else:
            item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(prompt)
        if not isinstance(item, str):
            raise ModelError("bad script item %r: expected str, exception or callable"
                             % (item,))
        return item


class GeminiModelClient(ModelClient):
    """Free-tier Gemini generateContent client, standard library only.

    ``api_key`` may be passed directly; otherwise the key is read from the
    environment variable named by ``key_env`` at call time (not at
    construction), so a process that was started without the key reports the
    problem at the moment of use, with the variable's name in the message.

    ``opener`` is the transport: a callable (request, timeout=...) -> response,
    defaulting to urllib.request.urlopen. Tests inject a fake here, which keeps
    the whole client exercised without any network access.
    """

    name = "gemini"

    def __init__(self, *, model=DEFAULT_MODEL, key_env=DEFAULT_KEY_ENV, api_key=None,
                 endpoint=DEFAULT_ENDPOINT, opener=None, default_timeout=DEFAULT_TIMEOUT):
        self.model = model
        self.key_env = key_env
        self._api_key = api_key
        self.endpoint = endpoint
        self._opener = opener or urllib.request.urlopen
        self.default_timeout = float(default_timeout)

    def _key(self):
        if self._api_key:
            return self._api_key
        key = os.environ.get(self.key_env, "")
        return key.strip() or None

    def _url(self):
        # the key travels in the x-goog-api-key header, never in the URL (URLs end up in logs)
        return self.endpoint.format(model=urllib.parse.quote(self.model, safe=""))

    def generate(self, prompt, *, timeout=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ModelError("prompt must be a non-empty string", kind="invalid_input")
        key = self._key()
        if not key:
            raise ModelAuthError(
                "no Gemini API key configured: set the %s environment variable; "
                "refusing to call the API without credentials" % self.key_env)
        budget = self.default_timeout if timeout is None else max(0.1, float(timeout))
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }).encode("utf-8")
        req = urllib.request.Request(self._url(), data=body,
                                     headers={"Content-Type": "application/json",
                                              "x-goog-api-key": key})
        try:
            resp = self._opener(req, timeout=budget)
        except urllib.error.HTTPError as e:
            raise self._http_error(e)
        except (socket.timeout, TimeoutError) as e:
            raise ModelTimeout("Gemini call timed out after %.1fs: %r" % (budget, e))
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
                raise ModelTimeout("Gemini call timed out after %.1fs: %r" % (budget, e))
            raise ModelAPIError("Gemini endpoint unreachable: %r" % (e,))
        except OSError as e:
            raise ModelAPIError("Gemini call failed at the transport level: %r" % (e,))
        try:
            raw = resp.read()
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()
        return self._extract_text(raw)

    def _http_error(self, err):
        try:
            detail = err.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        code = err.code
        window = retry_after_from(err)
        if code == 401:
            return ModelAuthError(
                "Gemini rejected the API key from %s (HTTP %d): %s"
                % (self.key_env, code, detail))
        if code == 403:
            e = ModelForbidden(
                "Gemini refused this request (HTTP %d): %s" % (code, detail))
            e.status = code
            return e
        if code == 429:
            e = ModelAPIError("Gemini API error (HTTP %d, quota): %s" % (code, detail), kind="quota")
            e.status = code
            e.retry_after = window
            return e
        if code >= 500:
            e = ModelAPIError("Gemini API error (HTTP %d, retryable): %s" % (code, detail))
            e.status = code
            e.retry_after = window
            return e
        e = ModelAPIError("Gemini API error (HTTP %d, permanent): %s" % (code, detail),
                          kind="permanent")
        e.status = code
        return e

    @staticmethod
    def _extract_text(raw):
        try:
            doc = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (ValueError, UnicodeDecodeError) as e:
            raise MalformedModelOutput("Gemini reply is not valid JSON: %r" % (e,))
        if not isinstance(doc, dict):
            raise MalformedModelOutput("Gemini reply is a %s, expected an object"
                                       % type(doc).__name__)
        candidates = doc.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise MalformedModelOutput("Gemini reply has no candidates: keys %s"
                                       % sorted(doc)[:8])
        parts = []
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            content = cand.get("content") or {}
            for part in content.get("parts") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
        text = "".join(parts).strip()
        if not text:
            raise EmptyModelResponse("Gemini reply contained no text parts")
        return text


def parse_model_list(text):
    """'a, b,,a' -> ['a', 'b'] (order kept, duplicates and blanks dropped)."""
    out = []
    for m in str(text or "").split(","):
        m = m.strip()
        if m and m not in out:
            out.append(m)
    return out


def _walkable(err):
    """Errors another model could plausibly avoid: overload, rate limit, network, timeout,
    a reply this client could not read (HTTP 200 that is not a usable completion), or
    this model name not existing (404). Auth and bad request never walk.

    A malformed reply used to stop the whole chain: one provider answering 200 with
    an error body, an empty completion or a non-JSON page took every other provider
    down with it. It is the provider's fault, not the request's, so it walks."""
    if isinstance(err, ModelAuthError):
        # A rejected key is this provider's problem, not the request's. With a chain, the
        # task must not die because one provider's key is wrong: the provider is dropped
        # and the next one is asked. It is still never retried, and the router reports it
        # as a configuration error, including when every provider rejects its key.
        return True
    if isinstance(err, (ContentRefusal, InvalidModelOutputSchema)):
        return False
    if isinstance(err, ModelForbidden):
        return True
    if getattr(err, "status", None) == 404:
        return True
    if isinstance(err, MalformedModelOutput):
        return True
    return getattr(err, "kind", None) in ("retryable", "timeout", "quota")


def model_label(provider, model):
    """How a model is named in comments: plain for Gemini, provider/model for any other provider."""
    return str(model) if provider in (None, "", "gemini") else "%s/%s" % (provider, model)


class OpenAICompatClient(ModelClient):
    """OpenAI-compatible /chat/completions client (Groq, OpenRouter, anything that speaks it).

    The key goes in the Authorization header only, never in the URL, and is scrubbed from any
    error text. JSON mode: response_format json_object plus a system line asking for one JSON
    object. If the endpoint rejects response_format (HTTP 400/422 naming it), the call is retried
    once without it. Errors use the same taxonomy as GeminiModelClient."""

    def __init__(self, *, base_url, model, provider="openai-compat", api_key=None, key_env=None,
                 opener=None, default_timeout=DEFAULT_TIMEOUT, json_mode=True,
                 unwrap_text=False):
        if not isinstance(base_url, str) or not base_url.startswith(("https://", "http://")):
            raise ValueError("base_url must start with https:// or http://")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.name = provider
        self.provider = provider
        self._api_key = api_key
        self.key_env = key_env
        self._opener = opener or urllib.request.urlopen
        self.default_timeout = float(default_timeout)
        self.json_mode = bool(json_mode)
        # Some gateways wrap the answer in {"text": "..."} / {"response": "..."}. The
        # room's own provider entries unwrap it; a directly constructed client keeps
        # the raw content so nothing else changes behaviour.
        self.unwrap_text = bool(unwrap_text)

    def last_call(self):
        """Single-model client: the model that answered is always this one."""
        return {"model": self.model, "provider": self.provider, "skipped": []}

    def _key(self):
        if self._api_key:
            return self._api_key
        return (os.environ.get(self.key_env or "", "").strip()) or None

    def _scrub(self, text, key):
        text = str(text)
        return text.replace(key, "***") if key else text

    def _post(self, key, body, budget):
        req = urllib.request.Request(
            self.base_url + "/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                     "Accept": "application/json", "User-Agent": "p2-orchestrator/1.0"})
        resp = self._opener(req, timeout=budget)
        try:
            return resp.read()
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()

    def generate(self, prompt, *, timeout=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ModelError("prompt must be a non-empty string", kind="invalid_input")
        key = self._key()
        if not key:
            raise ModelAuthError("no API key configured for provider %s: set the %s environment variable"
                                 % (self.provider, self.key_env or "(unset)"))
        budget = self.default_timeout if timeout is None else max(0.1, float(timeout))
        body = {"model": self.model, "stream": False,
                "messages": [{"role": "system", "content": "Reply with a single valid JSON object and nothing else."},
                             {"role": "user", "content": prompt}]}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            try:
                raw = self._post(key, body, budget)
            except urllib.error.HTTPError as e:
                err = self._http_error(e, key)
                rejected = (self.json_mode and getattr(err, "status", None) in (400, 422)
                            and any(w in str(err).lower() for w in ("response_format", "json_object", "json mode")))
                if not rejected:
                    raise err
                body.pop("response_format", None)
                raw = self._post(key, body, budget)
        except urllib.error.HTTPError as e:
            raise self._http_error(e, key)
        except ModelError:
            raise
        except (socket.timeout, TimeoutError) as e:
            raise ModelTimeout("%s call timed out after %.1fs: %s" % (self.provider, budget, self._scrub(repr(e), key)))
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
                raise ModelTimeout("%s call timed out after %.1fs" % (self.provider, budget))
            raise ModelAPIError("%s endpoint unreachable: %s" % (self.provider, self._scrub(repr(e), key)))
        except OSError as e:
            raise ModelAPIError("%s call failed at the transport level: %s" % (self.provider, self._scrub(repr(e), key)))
        return self._extract_text(raw, key)

    def _classify(self, code, detail, key, retry_after=None):
        detail = self._scrub(detail, key)[:500]
        if code == 401:
            e = ModelAuthError("%s rejected the API key (HTTP %d): %s" % (self.provider, code, detail))
        elif code == 403:
            e = ModelForbidden("%s refused this request (HTTP %d): %s" % (self.provider, code, detail))
        elif code == 429:
            e = ModelAPIError("%s API error (HTTP %d, quota): %s" % (self.provider, code, detail),
                              kind="quota")
        elif code == 408 or code >= 500:
            e = ModelAPIError("%s API error (HTTP %d, retryable): %s" % (self.provider, code, detail))
        else:
            e = ModelAPIError("%s API error (HTTP %d, permanent): %s" % (self.provider, code, detail),
                              kind="permanent")
        e.status = code
        if retry_after is not None:
            e.retry_after = retry_after
        return e

    def _http_error(self, err, key):
        try:
            detail = err.read().decode("utf-8", "replace")
        except Exception:
            detail = ""
        return self._classify(err.code, detail, key, retry_after=retry_after_from(err))

    def _extract_text(self, raw, key):
        try:
            doc = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (ValueError, UnicodeDecodeError) as e:
            raise MalformedModelOutput("%s reply is not valid JSON: %r" % (self.provider, e))
        if not isinstance(doc, dict):
            raise MalformedModelOutput("%s reply is a %s, expected an object" % (self.provider, type(doc).__name__))
        choices = doc.get("choices")
        if not choices and isinstance(doc.get("error"), dict):
            # some gateways (OpenRouter) answer HTTP 200 with an error body
            code = doc["error"].get("code")
            code = int(code) if isinstance(code, (int, str)) and str(code).isdigit() else 502
            raise self._classify(code, json.dumps(doc["error"]), key)
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise MalformedModelOutput("%s reply has no choices" % self.provider)
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if not isinstance(content, str) or not content.strip():
            raise EmptyModelResponse("%s reply contained no text" % self.provider)
        return unwrap_json_text(content.strip()) if self.unwrap_text else content.strip()


def unwrap_json_text(text):
    """Some OpenAI-compatible gateways (OpenRouter, notably on :free models) put the
    answer inside a JSON string: {"text": "..."} or {"response": "..."}. The room must
    show prose, not the wrapper. Only a single-key text/response/answer object is
    unwrapped; anything else is returned untouched, so real JSON answers survive."""
    stripped = text.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return stripped
    try:
        doc = json.loads(stripped)
    except ValueError:
        return stripped
    if not isinstance(doc, dict):
        return stripped
    for key in ("text", "response", "answer"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip() and len(doc) == 1:
            return value.strip()
    return stripped


class CohereClient(ModelClient):
    """Cohere v2/chat, which is not OpenAI-shaped, so it gets its own small client.

    Trial keys are free and rate limited; the key comes from COHERE_API_KEY unless
    another variable is named. No third-party packages, same error taxonomy as the
    other clients so the fallback chain treats it like any other provider."""

    name = "cohere"
    ENDPOINT = "https://api.cohere.com/v2/chat"

    def __init__(self, model="command-a-plus", api_key=None, key_env="COHERE_API_KEY",
                 provider="cohere", opener=None, default_timeout=DEFAULT_TIMEOUT):
        self.model = model
        self.provider = provider
        self.key_env = key_env
        self._api_key = api_key
        self._opener = opener or urllib.request.urlopen
        self.default_timeout = float(default_timeout)

    def last_call(self):
        return {"model": self.model, "provider": self.provider, "skipped": []}

    def _key(self):
        if self._api_key:
            return self._api_key
        return (os.environ.get(self.key_env or "", "").strip()) or None

    def generate(self, prompt, *, timeout=None):
        key = self._key()
        if not key:
            raise ModelAuthError("no Cohere key in %s" % (self.key_env or "COHERE_API_KEY"))
        body = json.dumps({"model": self.model,
                           "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
        req = urllib.request.Request(
            self.ENDPOINT, data=body, method="POST",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                     "Accept": "application/json"})
        try:
            with self._opener(req, timeout=float(timeout or self.default_timeout)) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:400]
            except Exception:  # noqa: BLE001 - the detail is best effort
                pass
            if e.code in (401, 403):
                raise ModelAuthError("cohere rejected the key: %s" % detail)
            if e.code == 429 or e.code >= 500:
                err = ModelAPIError("cohere http %s: %s" % (e.code, detail))
                err.status = e.code
                raise err
            err = ModelAPIError("cohere http %s: %s" % (e.code, detail))
            err.status = e.code
            err.kind = "permanent"
            raise err
        except (socket.timeout, TimeoutError) as e:
            raise ModelTimeout("cohere timed out: %s" % e)
        except urllib.error.URLError as e:
            raise ModelAPIError("cohere unreachable: %s" % e)
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise MalformedModelOutput("cohere reply is not JSON: %r" % e)
        message = doc.get("message") if isinstance(doc, dict) else None
        parts = (message or {}).get("content") if isinstance(message, dict) else None
        text = ""
        if isinstance(parts, list):
            text = "".join(p.get("text", "") for p in parts
                           if isinstance(p, dict) and p.get("type") in (None, "text"))
        if not text.strip():
            raise EmptyModelResponse("cohere reply contained no text")
        return text.strip()


class FallbackChain(ModelClient):
    """Ordered (provider, model) entries. A call goes to the first live entry; on a walkable
    failure (see _walkable) it moves to the next. last_call() (per thread) gives the provider and
    model that answered and every entry skipped on the way."""

    name = "chain"

    def __init__(self, entries, policy=None):
        """entries: list of dicts {provider, model, make} where make() returns a ModelClient.

        ``policy`` is a RetryPolicy. Left out, the chain behaves exactly as it did before
        retries existed (one call per entry, no waits), which is what mocks and every
        existing caller get; a production chain is given the real policy by build_client.
        """
        self.entries = list(entries)
        if not self.entries:
            raise ValueError("a fallback chain needs at least one model")
        self.models = [e["model"] for e in self.entries]
        self.model = self.models[0]
        self.policy = policy if policy is not None else RetryPolicy.disabled()
        self._clients = {}
        self._dead = set()          # entries the API said do not exist (404): not retried this process
        self._cooling = {}          # provider -> monotonic time it may be used again (quota with no window)
        self._tl = threading.local()
        self.skipped_providers = []  # filled by build_client: providers left out (no key, no models)

    def last_call(self):
        return getattr(self._tl, "info", None)

    @staticmethod
    def _id(e):
        return (e["provider"], e["model"])

    def _client(self, e):
        c = self._clients.get(self._id(e))
        if c is None:
            c = self._clients[self._id(e)] = e["make"]()
        return c

    def cooling_down(self, entry):
        """Seconds left before this provider may be used again, or 0.0 when it is free."""
        until = self._cooling.get(entry["provider"])
        if until is None:
            return 0.0
        left = until - self.policy.now()
        if left <= 0.0:
            self._cooling.pop(entry["provider"], None)
            return 0.0
        return left

    def _cool_down(self, entry, seconds):
        if seconds and seconds > 0.0:
            self._cooling[entry["provider"]] = self.policy.now() + float(seconds)

    def _retry_delay(self, entry, err, retries):
        """Seconds to wait before retrying this same entry, or None to move on.

        A rate limit with a window is retried after that window. A rate limit without one
        is a quota wall: the provider is put in a cooldown and left alone rather than
        hammered. An overload, a timeout or an unreadable 200 gets the computed backoff.
        A window this policy will not wait for is never shortened either: the provider is
        left out for the window it asked for and the chain moves on. Anything final
        (auth, bad request, a refusal, a missing model) is never retried.
        """
        policy = self.policy
        if retries >= policy.retries_per_entry:
            return None
        status = getattr(err, "status", None)
        if status == 429:
            window = getattr(err, "retry_after", None)
            if window is None:
                self._cool_down(entry, policy.quota_cooldown_s)
                return None
            honoured = policy.honour(window)
            if honoured is UNHONOURABLE:
                self._cool_down(entry, max(window, policy.quota_cooldown_s))
                return None
            return honoured
        if isinstance(err, ModelAuthError):
            return None
        if not _walkable(err):
            return None
        window = getattr(err, "retry_after", None)
        if status is not None and status >= 500:
            # A provider that sends a window with a 503 is telling us when to come back;
            # that beats our own curve, and the router never re-asks before it.
            honoured = policy.honour(window)
            if honoured is UNHONOURABLE:
                self._cool_down(entry, max(window, policy.quota_cooldown_s))
                return None
            return honoured if honoured is not None else policy.backoff(retries)
        if getattr(err, "kind", None) in ("retryable", "timeout", "malformed_output",
                                          "empty_response"):
            honoured = policy.honour(window)
            if honoured is UNHONOURABLE:
                self._cool_down(entry, max(window, policy.quota_cooldown_s))
                return None
            return honoured if honoured is not None else policy.backoff(retries)
        return None

    @staticmethod
    def _fits(delay, deadline, now):
        """A wait is only taken when it still lands inside the caller's deadline."""
        if deadline is None:
            return True
        return now + max(0.0, delay) <= deadline

    def generate(self, prompt, *, timeout=None):
        policy = self.policy
        started = policy.now()
        total = None if timeout is None else max(0.1, float(timeout))
        if policy.max_elapsed_s is not None:
            total = policy.max_elapsed_s if total is None else min(total, policy.max_elapsed_s)
        deadline = None if total is None else started + total
        attempts = 0
        skipped, errors = [], []
        live = [e for e in self.entries if self._id(e) not in self._dead] or list(self.entries)
        n = len(live)
        for i, e in enumerate(live):
            label = model_label(e["provider"], e["model"])
            cooling = self.cooling_down(e)
            if cooling:
                skipped.append({"provider": e["provider"], "model": e["model"],
                                "kind": "quota_cooldown",
                                "error": "provider cooling down for another %.1fs after a quota error"
                                         % cooling})
                continue
            retries, waited = 0, 0.0
            while True:
                if policy.max_attempts is not None and attempts >= policy.max_attempts:
                    skipped.append({"provider": e["provider"], "model": e["model"],
                                    "kind": "attempt_cap",
                                    "error": "the call used its %d provider attempt(s) before this entry"
                                             % policy.max_attempts,
                                    "retries": retries, "waited_s": round(waited, 3)})
                    break
                budget = None
                if total is not None:
                    remaining = max(0.1, deadline - policy.now())
                    # leave time for the rest of the chain: every entry but the last gets half
                    budget = remaining if i == n - 1 else max(0.1, remaining * 0.5)
                attempts += 1
                began = policy.now()
                try:
                    text = self._client(e).generate(prompt, timeout=budget)
                except ModelError as err:
                    errors.append((label, err))
                    _usage("model_fail", provider=e["provider"], model=e["model"],
                           status=getattr(err, "status", None),
                           kind=getattr(err, "kind", None),
                           ms=int((policy.now() - began) * 1000),
                           attempt=attempts)
                    if getattr(err, "status", None) == 404:
                        self._dead.add(self._id(e))
                    delay = self._retry_delay(e, err, retries)
                    if delay is not None and self._fits(delay, deadline, policy.now()):
                        policy.wait(delay, provider=e["provider"], model=e["model"],
                                    kind=getattr(err, "kind", None), attempt=attempts)
                        waited += delay
                        retries += 1
                        continue
                    skipped.append({"provider": e["provider"], "model": e["model"], "kind": err.kind,
                                    "error": str(err)[:160].replace("\n", " "),
                                    "retries": retries, "waited_s": round(waited, 3)})
                    if not _walkable(err):
                        self._tl.info = {"model": None, "provider": None, "skipped": skipped,
                                         "attempts": attempts}
                        raise
                    break
                self._tl.info = {"model": e["model"], "provider": e["provider"], "skipped": skipped,
                                 "attempts": attempts, "retries": retries, "waited_s": round(waited, 3)}
                _usage("model_ok", provider=e["provider"], model=e["model"],
                       ms=int((policy.now() - began) * 1000), attempt=attempts)
                return text
        self._tl.info = {"model": None, "provider": None, "skipped": skipped, "attempts": attempts}
        all404 = bool(errors) and all(getattr(err, "status", None) == 404 for _, err in errors)
        detail = "; ".join("%s: %s" % (m, str(err)[:100].replace("\n", " ")) for m, err in errors)
        if errors and all(isinstance(err, ModelAuthError) for _, err in errors):
            # Every provider rejected its credentials: that is one configuration fault, and
            # it must not read as a generic provider failure. The message names each one.
            raise ModelAuthError(
                "every provider rejected its credentials (%d): %s" % (len(errors), detail))
        quota_only = bool(errors) and all(getattr(err, "kind", None) == "quota" for _, err in errors)
        kind = "quota" if quota_only else ("permanent" if all404 else "retryable")
        _usage("model_exhausted", attempts=attempts, kind=kind, entries=len(self.entries))
        raise ModelAPIError("all %d model(s) failed: %s" % (len(errors), detail), kind=kind)


class GeminiFallbackClient(FallbackChain):
    """Ordered list of Gemini models (the stage 7 client): a FallbackChain with one provider."""

    name = "gemini"

    def __init__(self, models, *, client_factory=None, policy=None, **kw):
        names = list(models)
        if not names:
            raise ValueError("GeminiFallbackClient needs at least one model name")
        factory = client_factory or (lambda m: GeminiModelClient(model=m, **kw))
        super().__init__([{"provider": "gemini", "model": m, "make": (lambda m=m: factory(m))} for m in names],
                         policy=policy)


# Presets so "groq" or "openrouter" in EXTRA_PROVIDERS needs only a key and a model list.
PROVIDER_PRESETS = {
    "groq": {"base_url": "https://api.groq.com/openai/v1", "key_env": "GROQ_API_KEY",
             "models": ["openai/gpt-oss-120b"]},
    "cohere": {"base_url": "https://api.cohere.com/v2", "key_env": "COHERE_API_KEY",
               "models": ["command-a-plus"]},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                   "models": ["nvidia/nemotron-3.5-super-vl:free", "baidu/ernie-5.5-flash-preview:free",
                              "google/gemma-4-31b-it:free"]},
}


def alt_provider_specs(environ):
    """Read EXTRA_PROVIDERS and per-provider settings from environ.

    For each name N (upper-cased, non-alphanumerics become _): N_BASE_URL (preset default),
    N_KEY_ENV (name of the variable holding the key; preset or N_API_KEY by default), N_MODELS
    (comma separated, required). A provider with no key, no models or no base URL is left out and
    reported. Returns (specs, skipped); specs hold the key value only in memory, never printed."""
    specs, skipped = [], []
    for name in parse_model_list(environ.get("EXTRA_PROVIDERS")):
        tag = "".join(ch if ch.isalnum() else "_" for ch in name).upper()
        preset = PROVIDER_PRESETS.get(name.lower(), {})
        base = (environ.get(tag + "_BASE_URL") or "").strip() or preset.get("base_url")
        key_env = (environ.get(tag + "_KEY_ENV") or "").strip() or preset.get("key_env") or (tag + "_API_KEY")
        models = parse_model_list(environ.get(tag + "_MODELS")) or list(preset.get("models") or [])
        key = (environ.get(key_env) or "").strip()
        if not base:
            skipped.append({"provider": name, "reason": "no base URL (set %s_BASE_URL)" % tag})
        elif not models:
            skipped.append({"provider": name, "reason": "no models (set %s_MODELS)" % tag})
        elif not key:
            skipped.append({"provider": name, "reason": "no API key in %s" % key_env})
        else:
            specs.append({"provider": name, "base_url": base, "key_env": key_env, "models": models, "key": key})
    return specs, skipped


# A chain of one entry has nowhere to fall back to, so every walkable failure
# (rate limit, overload, a malformed reply, an outage) ends the run. That is a
# production hazard worth saying out loud at start, and worth refusing.
MIN_CHAIN_ENTRIES = 2


def chain_entries(client):
    """How many (provider, model) entries a client can fall back through. A single
    client is one entry."""
    entries = getattr(client, "entries", None)
    return len(entries) if entries else 1


def provider_count_problem(client):
    """(warning, error) for a chain too short to fall back through.

    The warning is for any such chain, at start. The error is for a real provider
    client, where a production run must have somewhere to walk to; a mock client is
    never refused, it is not a production provider.
    """
    n = chain_entries(client)
    if n >= MIN_CHAIN_ENTRIES:
        return None, None
    label = "%s/%s" % (getattr(client, "provider", None) or getattr(client, "name", "?"),
                       getattr(client, "model", None) or "?")
    warn = ("model chain has one entry (%s): nothing to fall back to, so a retryable "
            "failure, a malformed reply or an outage ends the run" % label)
    if isinstance(client, MockModelClient):
        return warn, None
    err = ("a production run needs at least two providers in the chain, got 1 (%s); "
           "add a second model to GEMINI_MODELS or configure one with EXTRA_PROVIDERS" % label)
    return warn, err
