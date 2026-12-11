"""Print the room's recent events without the room's words.

The job log of a public repository is readable by anyone who can read the
repository, so only the routing facts leave the runner: which message, in which
chat, and what happened to it - never what it said. The full log stays in the
state directory, which travels sealed.

    tail -n 200 "$LOG" | python3 scripts/telegram_room_log_summary.py 25
"""

import json
import sys

# Everything the job log needs to answer "did the room answer, and which message
# was it". Anything else on an event - the text, the reply, a traceback that
# quotes either - stays on the runner.
KEEP = (
    "ts",
    "event",
    "kind",
    "agent",
    "chat_id",
    "message_id",
    "reason",
    "updates",
    "handled",
    "sent",
    "saved",
    "restored",
    "periodic",
    "queued",
    "failed",
)


def summarise(lines, limit):
    rows = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            # Plain lines come from the service and the checkpoint script; they are
            # counts and notices, but they are also free text, so they do not leave.
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if not isinstance(doc, dict):
            continue
        rows.append({key: doc[key] for key in KEEP if key in doc})
    return rows[-limit:]


def main(argv):
    limit = int(argv[1]) if len(argv) > 1 else 25
    for row in summarise(sys.stdin, limit):
        print(json.dumps(row, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
