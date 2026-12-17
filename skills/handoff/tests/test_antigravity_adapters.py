# tests/test_antigravity_adapters.py
"""The Antigravity adapters: field mapping, the reply shapes, the transcript
reader, and the SessionStart and Stop behavior over Antigravity's fixtures.

The hook inputs are galdr's captured fixtures (`agy` 1.5.21), copied into
tests/fixtures/antigravity/. The transcript fixture is written by hand in
Antigravity's JSONL shape; no real conversation is copied.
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
    this one under a private name keeps the two test files independent.
    """
    spec = importlib.util.spec_from_file_location(
        "handoff_antigravity_common_under_test", ADAPTERS / "_common.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ag = load_common()


def fixture(name, **overrides):
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def user_step(text, index=0):
    return {"step_index": index, "source": "USER_EXPLICIT",
            "type": "USER_INPUT", "status": "DONE",
            "created_at": "2026-12-17T12:00:00Z",
            "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
                       "<ADDITIONAL_METADATA>\n{}\n</ADDITIONAL_METADATA>"}


def planner_step(index=1, input_tokens=1000, cache_read_tokens=0,
                 content=None, tool_calls=None):
    step = {"step_index": index, "source": "MODEL",
            "type": "PLANNER_RESPONSE", "status": "DONE",
            "created_at": "2026-12-17T12:00:01Z",
            "model": "gemini-4-neon-high",
            "input_tokens": input_tokens, "cache_read_tokens": cache_read_tokens,
            "output_tokens": 8}
    if content is not None:
        step["content"] = content
    if tool_calls is not None:
        step["tool_calls"] = tool_calls
    return step


def generic_step(content="ok", exit_code=0, index=2):
    return {"step_index": index, "source": "MODEL", "type": "GENERIC",
            "status": "DONE", "exit_code": exit_code,
            "created_at": "2026-12-17T12:00:02Z", "content": content}


class TestInputMapping(unittest.TestCase):
    def test_sessionstart_maps_the_fixture_to_claude_fields(self):
        payload = fixture("SessionStart.json")
        fields = ag.claude_fields(payload, "SessionStart")
        self.assertEqual(fields["hook_event_name"], "SessionStart")
        self.assertEqual(fields["session_id"], payload["conversationId"])
        self.assertEqual(fields["cwd"], payload["cwd"])
        self.assertEqual(fields["transcript_path"], payload["transcriptPath"])
        self.assertEqual(fields["source"], "startup")

    def test_stop_maps_continuation_active_to_stop_hook_active(self):
        payload = fixture("Stop.json")
        for value, want in ((True, True), (False, False), ("yes", False)):
            with self.subTest(value=value):
                fields = ag.claude_fields(dict(payload, continuationActive=value), "Stop")
                self.assertIs(fields["stop_hook_active"], want)
        missing = dict(payload)
        missing.pop("continuationActive")
        self.assertIs(ag.claude_fields(missing, "Stop")["stop_hook_active"], False)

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


class TestTranscriptReading(unittest.TestCase):
    def test_the_fixture_context_size_sums_input_and_cache_read_tokens(self):
        self.assertEqual(ag.last_usage_tokens(str(FIXTURES / "transcript.jsonl")),
                         2331 + 14544)

    def test_a_later_non_planner_step_does_not_win(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text(
                json.dumps(planner_step(index=1, input_tokens=100,
                                        cache_read_tokens=50)) + "\n" +
                json.dumps(generic_step(content="Command exited with code 0.")) + "\n",
                encoding="utf-8")
            self.assertEqual(ag.last_usage_tokens(str(path)), 150)

    def test_missing_file_and_no_planner_response_give_none(self):
        self.assertIsNone(ag.last_usage_tokens("/nonexistent/transcript.jsonl"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text(json.dumps(user_step("hello")) + "\n", encoding="utf-8")
            self.assertIsNone(ag.last_usage_tokens(str(path)))

    def test_tail_records_converts_the_fixture_steps(self):
        records = ag.tail_records(str(FIXTURES / "transcript.jsonl"))
        self.assertEqual(records[0]["type"], "user")
        self.assertEqual(records[0]["message"]["content"],
                         "Run the shell command `true` once.")
        tool_use = [block for record in records if record["type"] == "assistant"
                    for block in record["message"]["content"]
                    if block.get("type") == "tool_use"]
        self.assertEqual(len(tool_use), 1)
        self.assertEqual(tool_use[0]["name"], "Bash")
        self.assertEqual(tool_use[0]["input"], {"command": "true"})
        results = [block for record in records if record["type"] == "user"
                   and isinstance(record["message"]["content"], list)
                   for block in record["message"]["content"]
                   if block.get("type") == "tool_result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["tool_use_id"], tool_use[0]["id"])
        self.assertFalse(results[0]["is_error"])
        self.assertEqual(results[0]["content"], "Command exited with code 0.")
        self.assertEqual(records[-1]["message"]["content"][0]["text"], "ok")

    def test_tail_records_maps_the_tools_and_pairs_results_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            steps = [
                user_step("go"),
                planner_step(index=1, tool_calls=[
                    {"name": "call_mcp_tool",
                     "args": {"ServerName": "plane", "ToolName": "workitem",
                              "Arguments": {"action": "list"}}},
                    {"name": "edit_file",
                     "args": {"Path": "/home/user/project/notes.txt",
                              "Target": "a", "Replacement": "b"}},
                ]),
                generic_step("first result", index=2),
                generic_step("second result", exit_code=1, index=3),
            ]
            path.write_text("".join(json.dumps(step) + "\n" for step in steps),
                            encoding="utf-8")
            records = ag.tail_records(str(path))
        uses = [block for record in records if record["type"] == "assistant"
                for block in record["message"]["content"]
                if block.get("type") == "tool_use"]
        self.assertEqual([use["name"] for use in uses],
                         ["mcp__plane__workitem", "Edit"])
        self.assertEqual(uses[0]["input"], {"action": "list"})
        self.assertEqual(uses[1]["input"],
                         {"file_path": "/home/user/project/notes.txt",
                          "old_string": "a", "new_string": "b"})
        results = [block for record in records if record["type"] == "user"
                   and isinstance(record["message"]["content"], list)
                   for block in record["message"]["content"]
                   if block.get("type") == "tool_result"]
        self.assertEqual([result["tool_use_id"] for result in results],
                         [use["id"] for use in uses])
        self.assertEqual([result["content"] for result in results],
                         ["first result", "second result"])
        self.assertEqual([result["is_error"] for result in results],
                         [False, True])

    def test_an_unknown_tool_keeps_its_name_and_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text(
                json.dumps(user_step("go")) + "\n" +
                json.dumps(planner_step(index=1, tool_calls=[
                    {"name": "other_tool", "args": {"x": 1}}])) + "\n",
                encoding="utf-8")
            records = ag.tail_records(str(path))
        uses = [block for record in records if record["type"] == "assistant"
                for block in record["message"]["content"]
                if block.get("type") == "tool_use"]
        self.assertEqual(uses[0]["name"], "other_tool")
        self.assertEqual(uses[0]["input"], {"x": 1})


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

    def write_steps(self, name, *steps):
        path = self.root / name
        path.write_text("".join(json.dumps(step) + "\n" for step in steps),
                        encoding="utf-8")
        return path


class TestAdaptersNeverFail(AdapterCase):
    def test_garbage_empty_and_non_object_input_take_the_fail_open_reply(self):
        for script in ("sessionstart.py", "stop.py"):
            for text in ("}{ not json", "", "[]"):
                with self.subTest(script=script, input=text):
                    done = self.drive(script, text)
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


class TestStopAdapter(AdapterCase):
    SESSION = "00000000-0000-0000-0000-000000000000"

    def high_transcript(self, tokens=450_000, name="high.jsonl"):
        return self.write_steps(
            name, user_step("go on"),
            planner_step(index=1, input_tokens=tokens - 1000,
                         cache_read_tokens=1000, content="done"))

    def stop_payload(self, transcript, **overrides):
        return fixture("Stop.json", cwd=str(self.repo),
                       transcriptPath=str(transcript), **overrides)

    def test_the_fixture_transcript_below_threshold_is_silent(self):
        payload = self.stop_payload(FIXTURES / "transcript.jsonl")
        done = self.drive("stop.py", payload)
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION), {})
        self.assertEqual(hs.read_standdown(str(self.repo)), {})

    def test_the_hard_threshold_reads_the_antigravity_transcript_and_advises(self):
        transcript = self.high_transcript()
        done = self.drive("stop.py", self.stop_payload(transcript))
        self.assertEqual(done.returncode, 0, done.stderr)
        reply = json.loads(done.stdout)
        self.assertEqual(set(reply), {"decision", "reason"})
        self.assertEqual(reply["decision"], "continue")
        self.assertIn("Context at 450,000 tokens", reply["reason"])
        self.assertIn("487,000", reply["reason"])
        self.assertIn("Suggest:", reply["reason"])
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION),
                         {"last_fired": 400_000})

    def test_the_soft_threshold_waits_for_a_natural_break(self):
        transcript = self.write_steps(
            "soft-mid.jsonl", user_step("go on"),
            planner_step(index=1, input_tokens=250_000, cache_read_tokens=0,
                         content="still working"))
        done = self.drive("stop.py", self.stop_payload(transcript))
        self.assertEqual(self.reply(done), {})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "stop")
        self.assertEqual(got["reason"], "awaiting_boundary")
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION), {})

    def test_the_soft_threshold_speaks_at_a_commit_boundary(self):
        transcript = self.write_steps(
            "soft-commit.jsonl", user_step("go on"),
            planner_step(index=1, input_tokens=250_000, cache_read_tokens=0,
                         tool_calls=[{"name": "run_command", "args": {
                             "CommandLine": 'git commit -m "feat(x): ship it"',
                             "WaitMsBeforeAsync": 5000,
                             "toolSummary": "Commit"}}]),
            generic_step("[main 1a2b3c4] feat(x): ship it\n 1 file changed"))
        done = self.drive("stop.py", self.stop_payload(transcript))
        self.assertEqual(done.returncode, 0, done.stderr)
        reply = json.loads(done.stdout)
        self.assertEqual(reply.get("decision"), "continue")
        self.assertIn("Natural break: commit 1a2b3c4 feat(x): ship it",
                      reply["reason"])
        self.assertIn("/compact", reply["reason"])

    def test_continuation_active_is_silent_and_keeps_the_stamp(self):
        transcript = self.high_transcript()
        hs.write_stamp(str(self.repo), self.SESSION, {"last_fired": 250_000})
        payload = self.stop_payload(transcript, continuationActive=True)
        done = self.drive("stop.py", payload)
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION),
                         {"last_fired": 250_000})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "stop")
        self.assertEqual(got["reason"], "stop_hook_active")

    def test_a_non_boolean_continuation_active_reads_as_false(self):
        transcript = self.high_transcript()
        payload = self.stop_payload(transcript, continuationActive="yes")
        done = self.drive("stop.py", payload)
        reply = self.reply(done)
        self.assertEqual(reply.get("decision"), "continue")

    def test_project_owned_stands_down_before_touching_the_stamp(self):
        marker = self.repo / ".claude"
        marker.mkdir()
        (marker / "handoff.json").write_text('{"owner": "project"}',
                                             encoding="utf-8")
        transcript = self.high_transcript()
        hs.write_stamp(str(self.repo), self.SESSION, {"last_fired": 50_000})
        done = self.drive("stop.py", self.stop_payload(transcript))
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION),
                         {"last_fired": 50_000})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "stop")
        self.assertEqual(got["reason"], "project_owned")

    def test_disabled_emits_the_empty_reply_and_keeps_the_stamp(self):
        transcript = self.high_transcript()
        payload = self.stop_payload(transcript)
        baseline = self.drive("stop.py", payload)
        self.assertEqual(self.reply(baseline).get("decision"), "continue")
        hs.write_stamp(str(self.repo), self.SESSION, {"last_fired": 50_000})
        env = subprocess_env(disabled=True,
                             HANDOFF_STATE_ROOT=str(self.state))
        done = self.drive("stop.py", payload, env=env)
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_stamp(str(self.repo), self.SESSION),
                         {"last_fired": 50_000})
        got = hs.read_standdown(str(self.repo))
        self.assertEqual(got["adapter"], "stop")
        self.assertEqual(got["reason"], "disabled")

    def test_a_missing_transcript_is_recorded(self):
        payload = self.stop_payload("/home/user/project/t.jsonl")
        payload.pop("transcriptPath")
        done = self.drive("stop.py", payload)
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_standdown(str(self.repo))["reason"],
                         "no_transcript")

    def test_a_transcript_without_a_model_step_is_no_usage(self):
        transcript = self.write_steps("empty.jsonl", user_step("hello"))
        done = self.drive("stop.py", self.stop_payload(transcript))
        self.assertEqual(self.reply(done), {})
        self.assertEqual(hs.read_standdown(str(self.repo))["reason"], "no_usage")

    def test_it_fires_once_per_band(self):
        transcript = self.high_transcript()
        payload = self.stop_payload(transcript)
        first = self.reply(self.drive("stop.py", payload))
        self.assertEqual(first.get("decision"), "continue")
        second = self.reply(self.drive("stop.py", payload))
        self.assertEqual(second, {})


if __name__ == "__main__":
    unittest.main()
