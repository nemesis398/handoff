"""config.example.json, the README's example of the handoff config.

What it pins: every key path the example sets has a row in the README key
table, and the example renders the Values block with no stop or step line.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "config.example.json"
README = ROOT / "README.md"
SCRIPT = ROOT / "skills" / "handoff" / "scripts" / "skill_values.py"


def leaves(node, prefix=""):
    """Dotted key paths: objects are descended, lists and scalars are leaves."""
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from leaves(value, f"{prefix}{key}.")
    else:
        yield prefix[:-1]


class Keys(unittest.TestCase):
    def test_every_example_key_has_a_readme_row(self):
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        rows = re.findall(r"^\| `([^`]+)` \|", README.read_text(encoding="utf-8"), re.M)
        for path in leaves(example):
            with self.subTest(key=path):
                self.assertTrue(any(path == k or path.startswith(k + ".") for k in rows),
                                f"no README row for {path}")


class Render(unittest.TestCase):
    def test_example_renders_without_a_stop(self):
        env = dict(os.environ, HANDOFF_CONFIG=str(EXAMPLE), PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, str(SCRIPT), "render"],
                              env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in done.stdout.splitlines():
            self.assertFalse(line.startswith("**Stop.**") or line.startswith("**Step"), line)


if __name__ == "__main__":
    unittest.main()
