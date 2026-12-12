#!/bin/sh
# Wire one agent's own bot: check the token, then put it in the repo's secrets.
#
#   GH_TOKEN=... sh scripts/wire_agent_bot.sh <agent> <token-file>
#
# <agent> is the roster handle (gemini, chatgpt, perplexity, manus, opencode, leader).
# The secret written is TELEGRAM_BOT_<AGENT>, which that agent's job in
# telegram-agents.yml already reads. Nothing but the bot's username and id is printed:
# the token never reaches the log, and a token Telegram rejects writes nothing at all.
set -eu
agent=${1:?usage: wire_agent_bot.sh <agent> <token-file>}
token_file=${2:?usage: wire_agent_bot.sh <agent> <token-file>}
[ -f "$token_file" ] || { echo "wire_agent_bot: no such file: $token_file" >&2; exit 2; }
secret=$(printf 'TELEGRAM_BOT_%s' "$(printf '%s' "$agent" | tr '[:lower:]' '[:upper:]')")

python3 - "$agent" "$token_file" <<'PY'
import json, sys, urllib.request
agent, path = sys.argv[1], sys.argv[2]
token = open(path, encoding="utf-8").read().strip()
if not token:
    raise SystemExit("wire_agent_bot: the token file is empty")
try:
    with urllib.request.urlopen(
            "https://api.telegram.org/bot%s/getMe" % token, timeout=20) as r:
        me = json.loads(r.read().decode())["result"]
except Exception as e:  # noqa: BLE001 - a rejected token is the answer
    detail = getattr(e, "code", None) or type(e).__name__
    raise SystemExit("wire_agent_bot: %s rejected the token (%s); nothing was written"
                     % (agent, detail))
print("%s  @%s  id=%s  token ok" % (agent, me.get("username"), me.get("id")))
PY

gh secret set "$secret" --repo "${REPO:-ada4122007-ops/instinct-orchestrator}" < "$token_file"
echo "wrote secret $secret"
echo "next: dispatch bots-health.yml, then agent-bot-probe.yml with agent=$agent"
