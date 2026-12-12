#!/bin/sh
# Point one bot at the Worker, or take it back off it.
#
#   sh scripts/set_webhook.sh set  <agent> <bot-token-file> <worker-base-url> <path-secret>
#   sh scripts/set_webhook.sh del  <agent> <bot-token-file>
#
# Setting the webhook is the switch that turns getUpdates off for that bot: from that
# moment the Worker answers it and the GitHub poller stands down (it asks
# scripts/bot_webhook_url.py first). Deleting it puts the bot back on the poller.
# Nothing here prints the token, and nothing here posts a message to anybody.
set -eu
action=${1:?usage: set_webhook.sh set|del <agent> <token-file> [base-url] [secret]}
agent=${2:?usage: set_webhook.sh set|del <agent> <token-file> [base-url] [secret]}
token_file=${3:?usage: set_webhook.sh set|del <agent> <token-file> [base-url] [secret]}
[ -f "$token_file" ] || { echo "set_webhook: no such file: $token_file" >&2; exit 2; }

python3 - "$action" "$agent" "$token_file" "${4:-}" "${5:-}" <<'PY'
import json, sys, urllib.parse, urllib.request

action, agent, path, base, secret = sys.argv[1:6]
token = open(path, encoding="utf-8").read().strip()
if not token:
    raise SystemExit("set_webhook: the token file is empty")

if action == "set":
    if not base or not secret:
        raise SystemExit("set_webhook: set needs the worker base url and the path secret")
    url = "%s/tg/%s/%s" % (base.rstrip("/"), agent, secret)
    body = urllib.parse.urlencode({"url": url, "allowed_updates": json.dumps(["message"])})
    method = "setWebhook"
elif action == "del":
    body = urllib.parse.urlencode({})
    method = "deleteWebhook"
else:
    raise SystemExit("set_webhook: action must be set or del")

req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (token, method),
                             data=body.encode(), method="POST")
try:
    with urllib.request.urlopen(req, timeout=25) as r:
        doc = json.loads(r.read().decode())
except Exception as e:  # noqa: BLE001 - the failure is the answer
    body_text = ""
    try:
        body_text = e.read().decode()[:200]
    except Exception:
        pass
    raise SystemExit("set_webhook: %s failed for %s (%s) %s"
                     % (method, agent, getattr(e, "code", type(e).__name__), body_text))
if not doc.get("ok"):
    raise SystemExit("set_webhook: %s refused: %s" % (method, doc.get("description")))
print("%s: %s ok for %s" % (method, "webhook" if action == "set" else "no webhook", agent))
PY
