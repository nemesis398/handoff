# tests/test_antigravity_plugin.py
"""The plugin's Antigravity face: the native manifest, the root hooks.json,
the README section, and `agy plugin validate --strict` where agy exists."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from subprocess_env import subprocess_env

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "antigravity"


class TestAntigravityManifest(unittest.TestCase):
    def setUp(self):
        self.claude = json.loads((ROOT / ".claude-plugin" / "plugin.json")
                                 .read_text(encoding="utf-8"))
        self.native_path = ROOT / ".antigravity-plugin" / "plugin.json"
        self.assertTrue(self.native_path.is_file(),
                        "no .antigravity-plugin/plugin.json")
        self.native = json.loads(self.native_path.read_text(encoding="utf-8"))

    def test_name_version_and_description_match_the_claude_manifest(self):
        for key in ("name", "version", "description"):
            with self.subTest(key=key):
                self.assertEqual(self.native.get(key), self.claude.get(key))

    def test_the_metadata_carries_over(self):
        for key in ("author", "homepage", "repository", "license", "keywords"):
            with self.subTest(key=key):
                self.assertEqual(self.native.get(key), self.claude.get(key))


class TestRootHooks(unittest.TestCase):
    def setUp(self):
        self.hooks = json.loads((ROOT / "hooks.json").read_text(encoding="utf-8"))

    def test_keyed_by_plugin_name_with_sessionstart_only(self):
        self.assertEqual(list(self.hooks), ["handoff"])
        self.assertEqual(sorted(self.hooks["handoff"]), ["SessionStart"])

    def test_the_event_is_flat_and_runs_its_adapter_once(self):
        entries = self.hooks["handoff"]["SessionStart"]
        self.assertIsInstance(entries, list)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.get("type"), "command")
        self.assertEqual(
            entry.get("command"),
            "python3 -B ./skills/handoff/adapters/antigravity/sessionstart.py"
            " || true")
        self.assertLessEqual(entry.get("timeout", 30), 30)
        self.assertTrue(
            (ROOT / "skills" / "handoff" / "adapters" / "antigravity"
             / "sessionstart.py").is_file())

    def test_the_command_runs_from_the_plugin_root_and_answers_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = subprocess_env(HANDOFF_STATE_ROOT=os.path.join(tmp, "state"))
            command = self.hooks["handoff"]["SessionStart"][0]["command"]
            done = subprocess.run(
                ["sh", "-c", command], cwd=ROOT,
                input=(FIXTURES / "SessionStart.json").read_text(encoding="utf-8"),
                capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout), {})


class TestValidateWithAgy(unittest.TestCase):
    # Files that belong to the Claude side and are never loaded by
    # Antigravity: its strict validator warns about both, and they stay.
    IGNORED_WARNINGS = {"AGENTS.md", "hooks/hooks.json"}

    def test_agy_plugin_validate_strict_on_the_real_plugin_directory(self):
        """The plugin directory passes strict validation.

        Strict mode fails on warnings, and two of them are expected: the
        repository's AGENTS.md (plugins load rules only from rules/) and the
        Claude hooks/hooks.json (plugins read hooks only from the root
        hooks.json). Both belong to the Claude side and stay. Any other error
        or warning fails this test, and the validator must still see one hook
        and one skill.
        """
        agy = shutil.which("agy")
        if not agy:
            self.skipTest("agy is not on PATH; the strict validation runs where it exists")
        done = subprocess.run(
            [agy, "plugin", "validate", "--strict", "--json", "."],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        try:
            report = json.loads(done.stdout)
        except ValueError:
            self.fail(f"agy plugin validate did not print JSON\n"
                      f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}")
        self.assertIsInstance(report, dict)
        findings = report.get("findings") or []
        unexpected = [
            finding for finding in findings
            if finding.get("severity") == "error"
            or (finding.get("severity") == "warning"
                and finding.get("file") not in self.IGNORED_WARNINGS)
        ]
        self.assertEqual(unexpected, [],
                         f"stdout:\n{done.stdout}\nstderr:\n{done.stderr}")
        components = report.get("components") or {}
        self.assertEqual(components.get("hooks"), 1)
        self.assertEqual(components.get("skills"), 1)


class TestReadme(unittest.TestCase):
    def test_has_the_antigravity_section_and_install_line(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("## Antigravity", text)
        section = text.split("## Antigravity", 1)[1].split("\n## ", 1)[0]
        self.assertIn("agy plugin install https://github.com/nemesis398/handoff",
                      section)
        self.assertIn("ANTIGRAVITY_CONVERSATION_ID", section)
        self.assertIn("Stop", section)
        self.assertIn("PreCompact", section)
        self.assertNotIn("unproven", section)


if __name__ == "__main__":
    unittest.main()
