#!/bin/sh
# Deploy the tg-agents Worker and give it the secrets it needs.
#
#   sh scripts/deploy_worker.sh <cloudflare-token-file> [agent:token-file ...]
#
# The token needs Workers Scripts:Edit and Workers AI:Read on the account. Each
# agent:token-file pair adds that bot's token as a Worker secret, so a bot can be
# brought up one at a time. Nothing prints a token: wrangler reads each one on stdin.
# The path secret Telegram must present is created once and kept in
# /tmp/tg-webhook-secret (mode 600) for scripts/set_webhook.sh.
set -eu
cf_token_file=${1:?usage: deploy_worker.sh <cloudflare-token-file> [agent:token-file ...]}
shift || true
[ -f "$cf_token_file" ] || { echo "deploy_worker: no such file: $cf_token_file" >&2; exit 2; }

CLOUDFLARE_API_TOKEN=$(cat "$cf_token_file")
CLOUDFLARE_ACCOUNT_ID=${CLOUDFLARE_ACCOUNT_ID:-97f421e50dda65a981dde4fe150edb6e}
export CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID

python3 scripts/build_worker_agents.py

SECRET_FILE=/tmp/tg-webhook-secret
if [ ! -s "$SECRET_FILE" ]; then
  python3 -c 'import secrets;print(secrets.token_hex(24))' > "$SECRET_FILE"
  chmod 600 "$SECRET_FILE"
fi

cd workers/telegram-bot
npx --yes wrangler@latest deploy 2>&1 | tail -20

for pair in "$@"; do
  agent=${pair%%:*}
  path=${pair#*:}
  env_name=$(printf '%s_BOT_TOKEN' "$(printf '%s' "$agent" | tr '[:lower:]' '[:upper:]')")
  [ -f "$path" ] || { echo "deploy_worker: no token file for $agent: $path" >&2; exit 2; }
  npx --yes wrangler@latest secret put "$env_name" < "$path" >/dev/null
  echo "secret set: $env_name"
done

npx --yes wrangler@latest secret put WEBHOOK_SECRET < "$SECRET_FILE" >/dev/null
echo "secret set: WEBHOOK_SECRET (kept at $SECRET_FILE for set_webhook.sh)"
