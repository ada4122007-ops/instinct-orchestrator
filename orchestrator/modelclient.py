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
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_KEY_ENV = "GEMINI_API_KEY"
DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_TIMEOUT = 30.0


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
    """The provider returned an error status or could not be reached."""


class ModelTimeout(ModelError, TimeoutError):
    """The model call exceeded its time budget."""

    kind = "timeout"


class MalformedModelOutput(ModelError):
    """The provider replied, but the reply cannot be interpreted."""

    kind = "malformed_output"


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
        if code in (401, 403):
            return ModelAuthError(
                "Gemini rejected the API key from %s (HTTP %d): %s"
                % (self.key_env, code, detail))
        if code == 429 or code >= 500:
            return ModelAPIError("Gemini API error (HTTP %d, retryable): %s"
                                 % (code, detail))
        return ModelAPIError("Gemini API error (HTTP %d, permanent): %s" % (code, detail),
                             kind="permanent")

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
            raise MalformedModelOutput("Gemini reply contained no text parts")
        return text
