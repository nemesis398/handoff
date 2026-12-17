# tests/test_antigravity_adapters.py
"""The Antigravity adapters: field mapping, the reply shapes and the
SessionStart behavior over Antigravity's fixtures.

The hook input is galdr's captured fixture (`agy` 1.5.21), copied into
tests/fixtures/antigravity/.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
ADAPTERS = SKILL / "adapters" / "antigravity"
FIXTURES = TESTS / "fixtures" / "antigravity"

sys.path.insert(0, str(SKILL / "scripts"))
import handoff_state as hs  # noqa: E402

sys.path.insert(0, str(TESTS))
from subprocess_env import subprocess_env  # noqa: E402


def load_common():
    """Load adapters/antigravity/_common.py without importing it as `_common`.

    test_claude_adapters.py imports the Claude module by that name; loading
    this one under a private name keeps the two test files independent. The
    module is registered under its own private name, as an import would be,
    because claude_module looks itself up in sys.modules.
    """
    spec = importlib.util.spec_from_file_location(
        "handoff_antigravity_common_under_test", ADAPTERS / "_common.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ag = load_common()


def load_sessionstart(common):
    """Load adapters/antigravity/sessionstart.py bound to `common`."""
    saved = sys.modules.get("_common")
    sys.modules["_common"] = common
    try:
        spec = importlib.util.spec_from_file_location(
            "handoff_antigravity_sessionstart_under_test",
            ADAPTERS / "sessionstart.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is None:
            sys.modules.pop("_common", None)
        else:
            sys.modules["_common"] = saved
    return module


def fixture(name, **overrides):
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    data.update(overrides)
    return data


class TestInputMapping(unittest.TestCase):
    def test_sessionstart_maps_the_fixture_to_claude_fields(self):
        payload = fixture("SessionStart.json")
        fields = ag.claude_fields(payload, "SessionStart")
        self.assertEqual(fields["hook_event_name"], "SessionStart")
        self.assertEqual(fields["session_id"], payload["conversationId"])
        self.assertEqual(fields["cwd"], payload["cwd"])
        self.assertEqual(fields["transcript_path"], payload["transcriptPath"])
        self.assertEqual(fields["source"], "startup")

    def test_apply_env_sets_the_variables_the_shim_sets(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ["PLUGIN_ROOT"] = "/opt/plugin"
        ag.apply_env({"cwd": "/home/user/project/sub",
                      "workspacePaths": ["/home/user/project"]})
        self.assertEqual(os.environ["CLAUDE_PLUGIN_ROOT"], "/opt/plugin")
        self.assertEqual(os.environ["CLAUDE_PROJECT_DIR"], "/home/user/project")
        self.assertEqual(os.environ["AGENT_HARNESS"], "antigravity")

    def test_apply_env_falls_back_on_a_blank_workspace(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.pop("PLUGIN_ROOT", None)
        ag.apply_env({"cwd": "/home/user/project", "workspacePaths": ["  "]})
        self.assertEqual(os.environ["CLAUDE_PLUGIN_ROOT"], os.getcwd())
        self.assertEqual(os.environ["CLAUDE_PROJECT_DIR"], "/home/user/project")


class AdapterCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._old_state = os.environ.get("HANDOFF_STATE_ROOT")
        os.environ["HANDOFF_STATE_ROOT"] = str(self.state)
        self.addCleanup(self._restore_state)
        self.env = subprocess_env(HANDOFF_STATE_ROOT=str(self.state))

    def _restore_state(self):
        if self._old_state is None:
            os.environ.pop("HANDOFF_STATE_ROOT", None)
        else:
            os.environ["HANDOFF_STATE_ROOT"] = self._old_state

    def drive(self, script, payload, env=None):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run(
            [sys.executable, "-B", str(ADAPTERS / script)],
            input=text, capture_output=True, text=True,
            env=env or self.env, timeout=60)

    def reply(self, done):
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def layout(self, identifier="PROJ", project_id="u-proj", name="Project"):
        cfg = self.root / "projects.json"
        cfg.write_text(json.dumps({"workspaces": {"home": {
            "default": True,
            "projects": {identifier: {
                "id": project_id, "name": name, "dirs": [str(self.repo)]}}}}}),
            encoding="utf-8")
        return str(cfg)


class TestAdaptersNeverFail(AdapterCase):
    def test_garbage_empty_and_non_object_input_take_the_fail_open_reply(self):
        for text in ("}{ not json", "", "[]"):
            with self.subTest(input=text):
                done = self.drive("sessionstart.py", text)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads(done.stdout), {})
                self.assertEqual(done.stderr, "")

    def test_an_exception_is_logged_and_never_reaches_stdout(self):
        cfg = self.root / "empty-layout.json"
        cfg.write_text(json.dumps({"workspaces": {"home": {"projects": {}}}}),
                       encoding="utf-8")
        env = dict(self.env, HANDOFF_PROJECTS=str(cfg))
        done = self.drive("sessionstart.py", {
            "hookEventName": "SessionStart", "conversationId": "s1",
            "cwd": 123, "transcriptPath": "/home/user/project/t.jsonl",
            "workspacePaths": [str(self.repo)]}, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {})
        self.assertEqual(done.stderr, "")
        log = (self.state / "handoff.log").read_text(encoding="utf-8")
        self.assertIn("Traceback", log)
        self.assertIn("TypeError", log)


class TestSessionStartAdapter(AdapterCase):
    def test_missing_layout_names_the_key_and_injects_nothing(self):
        done = self.drive("sessionstart.py",
                          fixture("SessionStart.json", cwd=str(self.repo)))
        self.assertEqual(self.reply(done), {})
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, done.stderr)
        self.assertIn("`handoff.workspaces`", lines[0])
        self.assertIn(self.env["HANDOFF_CONFIG"], lines[0])

    def test_an_unreachable_board_injects_a_notice_in_antigravity_shape(self):
        env = dict(self.env, HANDOFF_PROJECTS=self.layout(),
                   PLANE_API_TOKEN="test-token",
                   PLANE_MCP_URL="http://127.0.0.1:1/unreachable")
        done = self.drive("sessionstart.py",
                          fixture("SessionStart.json", cwd=str(self.repo)), env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual(set(result), {"injectSteps"})
        steps = result["injectSteps"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(set(steps[0]), {"userMessage"})
        text = steps[0]["userMessage"]
        self.assertIn("unreachable", text.lower())
        self.assertIn("NOT an empty board", text)
        self.assertNotIn("No open work items", text)

    def test_a_main_session_with_equal_conversation_ids_injects(self):
        payload = fixture("SessionStart.json", cwd=str(self.repo))
        payload["rootConversationId"] = payload["conversationId"]
        env = dict(self.env, HANDOFF_PROJECTS=self.layout(),
                   PLANE_API_TOKEN="test-token",
                   PLANE_MCP_URL="http://127.0.0.1:1/unreachable")
        done = self.drive("sessionstart.py", payload, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("injectSteps", self.reply(done))

    def test_a_subagent_gets_no_injection(self):
        env = dict(self.env, HANDOFF_PROJECTS=self.layout(),
                   PLANE_API_TOKEN="test-token",
                   PLANE_MCP_URL="http://127.0.0.1:1/unreachable")
        payload = fixture(
            "SessionStart.json", cwd=str(self.repo),
            rootConversationId="11111111-1111-1111-1111-111111111111")
        done = self.drive("sessionstart.py", payload, env=env)
        self.assertEqual(self.reply(done), {})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")

    def test_nothing_to_inject_is_an_empty_object(self):
        cfg = self.root / "no-dirs.json"
        cfg.write_text(json.dumps({"workspaces": {"home": {"projects": {}}}}),
                       encoding="utf-8")
        env = dict(self.env, HANDOFF_PROJECTS=str(cfg))
        done = self.drive("sessionstart.py",
                          fixture("SessionStart.json", cwd=str(self.repo)), env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {})
        self.assertEqual(done.stderr, "")

    def test_a_layout_without_a_gateway_names_the_key_and_injects_nothing(self):
        env = dict(self.env, HANDOFF_PROJECTS=self.layout(),
                   PLANE_API_TOKEN="test-token")
        env.pop("PLANE_MCP_URL", None)
        done = self.drive("sessionstart.py",
                          fixture("SessionStart.json", cwd=str(self.repo)), env=env)
        self.assertEqual(self.reply(done), {})
        lines = done.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, done.stderr)
        self.assertIn("`plane.mcpUrl`", lines[0])
        self.assertIn(env["HANDOFF_CONFIG"], lines[0])
        self.assertNotIn("unreachable", lines[0].lower())

    def test_project_owned_stands_down(self):
        marker = self.repo / ".claude"
        marker.mkdir()
        (marker / "handoff.json").write_text('{"owner": "project"}',
                                             encoding="utf-8")
        done = self.drive("sessionstart.py",
                          fixture("SessionStart.json", cwd=str(self.repo)))
        self.assertEqual(self.reply(done), {})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "sessionstart")
        self.assertEqual(got["reason"], "project_owned")

    def test_disabled_emits_the_empty_reply_and_records_the_standdown(self):
        env = dict(self.env, HANDOFF_PROJECTS=self.layout(),
                   PLANE_API_TOKEN="test-token",
                   PLANE_MCP_URL="http://127.0.0.1:1/unreachable")
        payload = fixture("SessionStart.json", cwd=str(self.repo))
        baseline = self.drive("sessionstart.py", payload, env=env)
        self.assertIn("injectSteps", self.reply(baseline))
        done = self.drive("sessionstart.py", payload,
                          env=subprocess_env(disabled=True, **{
                              "HANDOFF_STATE_ROOT": str(self.state),
                              "HANDOFF_PROJECTS": env["HANDOFF_PROJECTS"],
                              "PLANE_API_TOKEN": env["PLANE_API_TOKEN"],
                              "PLANE_MCP_URL": env["PLANE_MCP_URL"]}))
        self.assertEqual(self.reply(done), {})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "sessionstart")
        self.assertEqual(got["reason"], "disabled")


class TestClaudeModuleDelegation(unittest.TestCase):
    def test_a_privately_loaded_common_still_gets_the_antigravity_reply(self):
        sessionstart = ag.claude_module("sessionstart")
        self.assertIs(sessionstart._common, ag)
        self.assertEqual(
            sessionstart._common.emit("SessionStart", "hello"),
            {"injectSteps": [{"userMessage": "hello"}]})


class TestClaimAndSessionStartAgreeOnTheKey(AdapterCase):
    """The claim key and the SessionStart pointer read are the same id.

    Claim runs through the CLI with Antigravity's environment. SessionStart
    runs the adapter handler in process with plane stubbed.
    """

    ROOT = "22222222-2222-2222-2222-222222222222"
    OTHER = "33333333-3333-3333-3333-333333333333"

    def setUp(self):
        super().setUp()
        import plane
        self.addCleanup(setattr, plane, "open_items", plane.open_items)
        self.addCleanup(setattr, plane, "newest_comment", plane.newest_comment)
        plane.open_items = lambda *a, **k: [{"name": "x", "state_name": "Todo"}]
        plane.newest_comment = lambda *a, **k: None
        self.projects = self.layout()
        previous = os.environ.get("HANDOFF_PROJECTS")
        os.environ["HANDOFF_PROJECTS"] = self.projects
        self.addCleanup(self._restore_projects, previous)
        self.sessionstart = load_sessionstart(ag)

    def _restore_projects(self, previous):
        if previous is None:
            os.environ.pop("HANDOFF_PROJECTS", None)
        else:
            os.environ["HANDOFF_PROJECTS"] = previous

    def claim(self, root, conversation):
        env = dict(self.env, HANDOFF_PROJECTS=self.projects,
                   ANTIGRAVITY_ROOT_CONVERSATION_ID=root,
                   ANTIGRAVITY_CONVERSATION_ID=conversation)
        done = subprocess.run(
            [sys.executable, "-B", str(SKILL / "scripts" / "handoff_state.py"),
             "claim", "--session", "", "--workspace", "home",
             "--project", "u-proj", "--parent", "p1",
             "--identifier", "PROJ-11"],
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def text_for(self, conversation, root):
        payload = fixture("SessionStart.json", cwd=str(self.repo),
                          conversationId=conversation,
                          rootConversationId=root)
        reply = self.sessionstart.handle(payload)
        self.assertIsInstance(reply, dict)
        return reply["injectSteps"][0]["userMessage"]

    def test_the_claimed_stream_is_active_in_sessionstart(self):
        self.claim(self.ROOT, self.ROOT)
        text = self.text_for(self.ROOT, self.ROOT)
        self.assertIn("Active stream: PROJ-11", text)

    def test_another_conversation_sees_the_most_recently_claimed_stream(self):
        self.claim(self.ROOT, self.ROOT)
        text = self.text_for(self.OTHER, self.OTHER)
        self.assertIn("PROJ-11 is the one most recently claimed", text)
        self.assertNotIn("Active stream", text)


if __name__ == "__main__":
    unittest.main()
