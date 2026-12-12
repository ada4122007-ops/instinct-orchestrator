"""Print the webhook URL a bot currently has, or nothing when it has none.

    python3 scripts/bot_webhook_url.py "$TELEGRAM_ROOM_BOT_TOKEN"

A bot answers either through a webhook or through getUpdates, never both. The
scheduled poller asks this before it starts, so a bot that has moved to the Worker is
not polled at the same time: two readers of one token means missed and doubled
messages.
"""
import json
import sys
import urllib.request


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or not argv[0].strip():
        return 2
    token = argv[0].strip()
    try:
        with urllib.request.urlopen(
                "https://api.telegram.org/bot%s/getWebhookInfo" % token, timeout=15) as r:
            doc = json.loads(r.read().decode())
    except Exception:  # noqa: BLE001 - an unreadable answer means "no webhook known"
        return 0
    url = ((doc or {}).get("result") or {}).get("url") or ""
    if url:
        print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
