"""Write the service config the Telegram room runs on, and check it before it is used.

    python3 scripts/service_config.py <state_dir> [--out path]

The worker list lives here rather than in the shell script for one reason: a service
config that fails validation stops the service at start-up, and a room whose service
never starts answers nothing while looking fine. This file is imported by the tests,
so a bad key is caught before a run instead of on the runner.
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The keys a worker process may see: the model chain and the usage log, nothing else.
MODEL_ENV = ["PATH", "HOME", "TMPDIR", "GEMINI_API_KEY", "GEMINI_MODELS",
             "EXTRA_PROVIDERS", "CLOUDFLARE_BASE_URL", "CLOUDFLARE_API_KEY",
             "CLOUDFLARE_MODELS", "OPENROUTER_API_KEY", "OPENROUTER_MODELS",
             "MODEL_USAGE_LOG"]


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _script(name):
    """An absolute path: the worker runs in a scratch directory of its own, so a
    relative path would not find the script at all."""
    return os.path.join(ROOT, "scripts", name)


def build(state, *, has_opencode=None):
    """The service config for one state directory."""
    if has_opencode is None:
        has_opencode = bool(shutil.which("opencode"))
    doc = {"base_dir": os.path.join(state, "data"), "model": "auto", "workers": 1,
           "poll_interval": 0.05, "attempt_timeout": 120, "max_attempts": 3,
           "shutdown_grace": 20, "exit_when_idle": False,
           "extra_workers": [
               # chatgpt: an open OpenAI model on Cloudflare, named here and never in
               # the task, so a payload cannot choose the provider or the bill.
               {"id": "chatgpt", "capabilities": ["chatgpt"],
                "command": ["python3", os.path.join(ROOT, "examples", "cli_worker.py"),
                            "--", "python3", _script("model_task.py"),
                            "cloudflare/@cf/openai/gpt-oss-120b", "{prompt}"],
                "env_allow": MODEL_ENV},
               # manus: the read-only web agent. It fetches public pages and answers;
               # it has no path to sign in, post, message or pay.
               {"id": "manus", "capabilities": ["manus"],
                "command": ["python3", os.path.join(ROOT, "examples", "cli_worker.py"),
                            "--", "python3", _script("web_task.py"), "{prompt}"],
                "env_allow": MODEL_ENV},
           ]}
    if has_opencode:
        # Only when the binary is on PATH: a session without it says "no worker for
        # opencode" instead of queueing work that cannot run.
        doc["extra_workers"].append(
            {"id": "opencode", "capabilities": ["opencode"],
             "command": ["python3", os.path.join(ROOT, "examples", "cli_worker.py"),
                         "--", "sh", _script("opencode_task.sh"), "{prompt}"],
             "env_allow": ["PATH", "HOME", "TMPDIR", "GEMINI_API_KEY", "OPENROUTER_API_KEY"]})
    return doc


def write(state, path=None):
    doc = build(state)
    path = path or os.path.join(state, "service.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, sort_keys=True)
    return path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        sys.stderr.write("usage: service_config.py <state_dir> [--out path]\n")
        return 2
    state = argv[0]
    out = None
    if "--out" in argv:
        out = argv[argv.index("--out") + 1]
    print("wrote", write(state, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
