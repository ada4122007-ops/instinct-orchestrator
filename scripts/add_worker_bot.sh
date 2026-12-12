#!/bin/sh
# Bring one more bot onto the tg-agents Worker, end to end, without touching a token.
#
#   sh scripts/add_worker_bot.sh <handle> <bot-username> <token-file> [soul-file]
#
# <handle> is the roster name (qwen, muse, ...). <bot-username> is what getMe returns.
# The script refuses if the token belongs to a different bot than the one named, so a
# wrong vault item cannot be wired silently. It writes: the username table in
# scripts/build_worker_agents.py, the agent entry in agents/team.json, the Worker secret
# <HANDLE>_BOT_TOKEN, a fresh deploy, and the webhook that points the bot at the Worker.
# Nothing prints the token; wrangler reads it on stdin.
#
# After it runs, two things are still the owner's: adding the bot to the group, and
# making it an admin (or /setprivacy -> Disable) so it sees messages that do not
# mention it. Until then it only receives mentions and replies.
set -eu
handle=${1:?usage: add_worker_bot.sh <handle> <bot-username> <token-file> [soul-file]}
username=${2:?usage: add_worker_bot.sh <handle> <bot-username> <token-file> [soul-file]}
token_file=${3:?usage: add_worker_bot.sh <handle> <bot-username> <token-file> [soul-file]}
soul_file=${4:-agents/souls/$handle.md}
[ -f "$token_file" ] || { echo "add_worker_bot: no such file: $token_file" >&2; exit 2; }
[ -f "$soul_file" ] || { echo "add_worker_bot: no soul at $soul_file" >&2; exit 2; }

python3 - "$handle" "$username" "$token_file" <<'PY'
import json, sys, urllib.request
handle, want, path = sys.argv[1:4]
token = open(path, encoding="utf-8").read().strip()
with urllib.request.urlopen("https://api.telegram.org/bot%s/getMe" % token, timeout=20) as r:
    me = json.loads(r.read().decode())["result"]
if me.get("username", "").lower() != want.lower():
    raise SystemExit("add_worker_bot: the token belongs to @%s, not @%s; nothing written"
                     % (me.get("username"), want))
print("token ok: @%s id=%s (%s)" % (me.get("username"), me.get("id"), me.get("first_name")))
PY

python3 - "$handle" "$username" "$soul_file" <<'PY'
import json, os, sys
handle, username, soul = sys.argv[1:4]
build = "scripts/build_worker_agents.py"
s = open(build, encoding="utf-8").read()
line = '    "%s": "%s",\n' % (handle, username)
if line not in s:
    anchor = '    "leader": "Instinctagent006_bot",\n'
    s = s.replace(anchor, anchor + line, 1)
    open(build, "w", encoding="utf-8").write(s)
team_path = "agents/team.json"
team = json.load(open(team_path, encoding="utf-8"))
team["agents"] = [a for a in team["agents"] if a["handle"] != handle]
team["agents"].append({
    "handle": handle, "name": handle.capitalize(),
    "description": "بوت مستقل باسمه", "soul": os.path.relpath(soul, "agents"),
    "requires": ["llm"], "enabled": True, "served": True,
    "aliases": [handle.capitalize(), handle],
})
json.dump(team, open(team_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("roster and username table updated for", handle)
PY

python3 scripts/build_worker_agents.py

: "${CLOUDFLARE_API_TOKEN:?export CLOUDFLARE_API_TOKEN first}"
export CLOUDFLARE_ACCOUNT_ID=${CLOUDFLARE_ACCOUNT_ID:-97f421e50dda65a981dde4fe150edb6e}
secret=$(printf '%s_BOT_TOKEN' "$(printf '%s' "$handle" | tr '[:lower:]' '[:upper:]')")
( cd workers/telegram-bot && npx --yes wrangler@latest secret put "$secret" < "$token_file" )
( cd workers/telegram-bot && npx --yes wrangler@latest deploy )

secret_path=${WEBHOOK_SECRET_FILE:-/tmp/tg-webhook-secret}
[ -s "$secret_path" ] || { echo "add_worker_bot: no path secret at $secret_path" >&2; exit 2; }
sh scripts/set_webhook.sh set "$handle" "$token_file" \
  "${WORKER_BASE:-https://tg-agents.ada4122007.workers.dev}" "$(cat "$secret_path")"
echo "wired $handle. Owner still has to: add @$username to the group, and make it admin"
echo "(or BotFather /setprivacy -> Disable) so it sees messages that do not mention it."
