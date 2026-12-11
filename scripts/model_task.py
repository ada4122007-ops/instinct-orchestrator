"""One task, answered by one named model - for a capability with no bot of its own.

    python3 scripts/model_task.py cloudflare/@cf/openai/gpt-oss-120b "<the task>"

The model is named by the operator in the worker's command, never by the task: a
payload that could choose its own provider would choose the operator's bill. When the
named model cannot answer, the script says so on stderr and exits non-zero, so the
queue records a real failure instead of a made-up answer.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orchestrator.modelclient import ModelError  # noqa: E402
from orchestrator.service import build_pinned_provider_client  # noqa: E402


def answer(ref, prompt, environ=None):
    environ = os.environ if environ is None else environ
    client = build_pinned_provider_client(ref, environ)
    if client is None:
        raise SystemExit("model_task: %r is not a configured provider (EXTRA_PROVIDERS, "
                         "<NAME>_MODELS and its key)" % ref)
    return client.generate(prompt)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or not argv[0].strip() or not argv[1].strip():
        sys.stderr.write("usage: model_task.py <provider/model> <prompt>\n")
        return 2
    ref, prompt = argv[0].strip(), argv[1]
    try:
        text = answer(ref, prompt)
    except ModelError as e:
        sys.stderr.write("model_task: %s: %s\n" % (getattr(e, "kind", "model_error"), str(e)[:300]))
        return 1
    sys.stdout.write(text.strip() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
