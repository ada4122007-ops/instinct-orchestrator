"""The service config the room runs on must pass the service's own validation.

A config error stops the service at start-up. The room would still poll and take
messages, and nothing would ever answer them - so this is checked here, not on a
runner at 3am.
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import service_config  # noqa: E402
from orchestrator.service import load_config  # noqa: E402


class ServiceConfigTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_the_config_the_room_writes_is_valid(self):
        cfg = load_config(service_config.build(self.dir, has_opencode=True))
        caps = {c for w in cfg["extra_workers"] for c in w["capabilities"]}
        self.assertEqual(caps, {"chatgpt", "manus", "opencode"})
        self.assertEqual(cfg["model"], "auto")

    def test_it_is_valid_without_opencode_too(self):
        cfg = load_config(service_config.build(self.dir, has_opencode=False))
        caps = {c for w in cfg["extra_workers"] for c in w["capabilities"]}
        self.assertEqual(caps, {"chatgpt", "manus"})

    def test_every_command_names_a_file_that_exists(self):
        # The worker runs in a scratch directory, so a relative path would not find
        # the script: every command must be absolute and real.
        cfg = load_config(service_config.build(self.dir, has_opencode=True))
        for worker in cfg["extra_workers"]:
            for part in worker["command"]:
                if part.endswith((".py", ".sh")):
                    self.assertTrue(os.path.isabs(part), part)
                    self.assertTrue(os.path.exists(part), part)

    def test_the_written_file_is_the_one_that_validates(self):
        path = service_config.write(self.dir)
        cfg = load_config(path)
        self.assertEqual(len(cfg["extra_workers"]), 2)
        with open(path, encoding="utf-8") as f:
            self.assertIn("chatgpt", json.dumps(json.load(f)))
