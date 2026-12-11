"""The Bot API, and only the four calls the front needs.

Long polling rather than a webhook: the front runs behind no public address, and a
webhook would need a certificate, a public host and an inbound port that this
project does not have. ``getUpdates`` costs one held request per poll.

Three rules hold everywhere in this file:

* the token is read from a file or the environment and never appears in a log, an
  exception, a task payload or a result - every string that leaves this module
  passes through ``_scrub`` first;
* a 401/404 is a permanent auth failure (the token is wrong or revoked) and is
  raised as such, never retried in a loop;
* a 429 carries the server's own ``retry_after`` and is waited out exactly, not
  guessed at.
"""
import json
import os
import socket
import time
import urllib.error
import urllib.request

API_ROOT = "https://api.telegram.org"
MAX_MESSAGE_CHARS = 4096
SAFE_MESSAGE_CHARS = 3800   # leaves room for a prefix and keeps well under the limit


class TelegramError(Exception):
    def __init__(self, message, kind="api", retry_after=None, status=None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after
        self.status = status


class TelegramAuthError(TelegramError):
    def __init__(self, message, status=None):
        super().__init__(message, kind="auth", status=status)


class TelegramRateLimited(TelegramError):
    def __init__(self, message, retry_after):
        super().__init__(message, kind="rate_limit", retry_after=retry_after, status=429)


class TelegramUnavailable(TelegramError):
    def __init__(self, message):
        super().__init__(message, kind="network")


def read_token(path=None, env="TELEGRAM_BOT_TOKEN"):
    """The token, from a file first, then the environment.

    The file is the preferred route: an environment variable is visible to every
    child process and to ``ps e`` on some systems, a 0600 file is not.
    """
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as e:
            raise TelegramError("cannot read the token file: %s" % e.strerror, kind="config")
        if not token:
            raise TelegramError("the token file is empty", kind="config")
        return token
    token = (os.environ.get(env) or "").strip()
    if not token:
        raise TelegramError("no bot token: set %s or point at a token file" % env, kind="config")
    return token


class TelegramAPI(object):
    """One bot, one token, four methods."""

    def __init__(self, token, *, base_url=API_ROOT, timeout=30.0, opener=None,
                 sleeper=time.sleep, clock=time.time):
        if not token or not isinstance(token, str):
            raise TelegramError("a bot token is required", kind="config")
        self._token = token.strip()
        self._base = base_url.rstrip("/")
        self.timeout = float(timeout)
        self._opener = opener or self._urlopen
        self._sleep = sleeper
        self._clock = clock
        self.calls = 0

    # -- identity --------------------------------------------------------
    @property
    def bot_id(self):
        """The numeric id, taken from the token itself (``<id>:<secret>``)."""
        head = self._token.split(":", 1)[0]
        try:
            return int(head)
        except ValueError:
            return None

    def _scrub(self, text):
        out = str(text)
        if self._token and self._token in out:
            out = out.replace(self._token, "<bot-token>")
        secret = self._token.split(":", 1)[1] if ":" in self._token else ""
        if len(secret) >= 8 and secret in out:
            out = out.replace(secret, "<bot-token>")
        return out

    def __repr__(self):
        return "<TelegramAPI bot %s>" % self.bot_id

    # -- transport -------------------------------------------------------
    def _urlopen(self, url, payload, timeout):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode()[:400]
            except Exception:  # noqa: BLE001 - the status is what matters
                pass
            raise TelegramError("HTTP %s: %s" % (e.code, body), kind="http", status=e.code)
        except (urllib.error.URLError, socket.timeout, TimeoutError) as e:
            raise TelegramUnavailable("network: %s" % (getattr(e, "reason", None) or e))
        except ValueError as e:
            raise TelegramError("reply was not JSON: %s" % e, kind="protocol")

    def _call(self, method, payload=None, *, timeout=None):
        url = "%s/bot%s/%s" % (self._base, self._token, method)
        self.calls += 1
        try:
            doc = self._opener(url, payload, self.timeout if timeout is None else timeout)
        except TelegramError as e:
            message = self._scrub(e)
            if e.status in (401, 403, 404):
                raise TelegramAuthError(message, status=e.status)
            if isinstance(e, TelegramRateLimited):
                raise TelegramRateLimited(message, e.retry_after)
            if isinstance(e, TelegramUnavailable):
                raise TelegramUnavailable(message)
            raise TelegramError(message, kind=e.kind, status=e.status)
        if not isinstance(doc, dict):
            raise TelegramError("%s: reply was not an object" % method, kind="protocol")
        if not doc.get("ok"):
            desc = self._scrub(doc.get("description") or "no description")
            code = doc.get("error_code")
            params = doc.get("parameters") or {}
            if code == 429 or isinstance(params.get("retry_after"), (int, float)):
                raise TelegramRateLimited(desc, float(params.get("retry_after") or 1.0))
            if code in (401, 403, 404):
                raise TelegramAuthError(desc, status=code)
            raise TelegramError("%s: %s" % (method, desc), kind="api", status=code)
        return doc.get("result")

    # -- the four calls --------------------------------------------------
    def get_me(self):
        result = self._call("getMe")
        return result if isinstance(result, dict) else {}

    def get_updates(self, offset=None, timeout=25, limit=50, allowed_updates=None):
        payload = {"timeout": int(timeout), "limit": int(limit)}
        if offset is not None:
            payload["offset"] = int(offset)
        payload["allowed_updates"] = allowed_updates or ["message"]
        # The HTTP timeout has to outlive the server-side long poll.
        result = self._call("getUpdates", payload, timeout=self.timeout + timeout + 10)
        return result if isinstance(result, list) else []

    def send_message(self, chat_id, text, reply_to_message_id=None, thread_id=None,
                     disable_preview=True, retries=2):
        """Send plain text, split to Telegram's limit, in order.

        No parse mode: an agent's answer is arbitrary text and Markdown would turn
        a stray ``*`` or ``_`` into a rejected message. Plain text always arrives.
        """
        chunks = split_message(text)
        sent = []
        for i, chunk in enumerate(chunks):
            payload = {"chat_id": chat_id, "text": chunk,
                       "disable_web_page_preview": bool(disable_preview),
                       "disable_notification": i > 0}
            if reply_to_message_id is not None and i == 0:
                payload["reply_to_message_id"] = int(reply_to_message_id)
            if thread_id is not None:
                # A forum topic: the answer belongs in the topic it was asked in.
                payload["message_thread_id"] = int(thread_id)
                payload["allow_sending_without_reply"] = True
            attempt = 0
            while True:
                try:
                    sent.append(self._call("sendMessage", payload))
                    break
                except TelegramRateLimited as e:
                    if attempt >= retries:
                        raise
                    attempt += 1
                    self._sleep(min(30.0, max(1.0, e.retry_after)))
                except TelegramUnavailable:
                    if attempt >= retries:
                        raise
                    attempt += 1
                    self._sleep(2.0 * attempt)
        return sent

    def send_typing(self, chat_id, thread_id=None):
        try:
            payload = {"chat_id": chat_id, "action": "typing"}
            if thread_id is not None:
                payload["message_thread_id"] = int(thread_id)
            self._call("sendChatAction", payload)
            return True
        except TelegramError:
            return False

    def delete_webhook(self):
        """Long polling and a webhook are mutually exclusive; this clears the way."""
        try:
            return bool(self._call("deleteWebhook", {"drop_pending_updates": False}))
        except TelegramError:
            return False


def split_message(text, limit=SAFE_MESSAGE_CHARS):
    """Split text into messages Telegram will accept, preferring line breaks."""
    text = "" if text is None else str(text)
    limit = max(64, min(int(limit), MAX_MESSAGE_CHARS))
    if not text:
        return [""]
    out = []
    rest = text
    while len(rest) > limit:
        window = rest[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip("\n")
    if rest or not out:
        out.append(rest)
    return out
