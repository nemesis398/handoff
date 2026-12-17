# adapters/antigravity/_common.py
"""Shared plumbing for the Antigravity hook adapters.

Antigravity's hooks differ from Claude Code's in the input field names, the
reply objects and the transcript format. This module maps the first, writes
the second, and reads the third, and then runs the same hook body the Claude
adapters run, over the shared scripts/ modules. Every adapter writes exactly
one JSON object to stdout and exits 0, whatever happens: `{}` is the
non-blocking reply for SessionStart and Stop.

The transcript contract is in galdr's docs/antigravity-adapters.md; the
captured hook inputs beside this adapter are galdr's fixtures, copied into
this repository's tests/fixtures/antigravity/.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import handoff_state as hs  # noqa: E402

# The same tail window as the Claude adapters: transcripts reach megabytes and
# this runs on every turn end.
TAIL_BYTES = 262_144


def disabled() -> bool:
    """The kill switch. HANDOFF_DISABLED=1 and nothing else means off."""
    return os.environ.get("HANDOFF_DISABLED") == "1"


def log(message: str) -> None:
    try:
        target = hs.state_root() / "handoff.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(message.rstrip() + "\n")
    except Exception:
        pass


def apply_env(payload: dict) -> None:
    """Set the environment the shim gives a Claude hook.

    Antigravity sets PLUGIN_ROOT and PLUGIN_DATA, not CLAUDE_PLUGIN_ROOT. The
    plugin root is PLUGIN_ROOT, else the working directory (Antigravity runs a
    plugin hook from the plugin root). The project directory is
    workspacePaths[0], else cwd. Nothing here reads these variables, but a
    shared module or a hook added later may.
    """
    plugin_root = os.environ.get("PLUGIN_ROOT") or os.getcwd()
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) else ""
    project = cwd
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list) and workspaces:
        first = workspaces[0]
        if isinstance(first, str) and first.strip():
            project = first
    os.environ["CLAUDE_PLUGIN_ROOT"] = plugin_root
    os.environ["CLAUDE_PROJECT_DIR"] = project
    os.environ["AGENT_HARNESS"] = "antigravity"


def claude_fields(payload: dict, event: str) -> dict:
    """The Claude hook payload the shared adapter body expects."""
    session = payload.get("conversationId")
    fields = {
        "hook_event_name": event,
        "session_id": session if isinstance(session, str) else "",
        "cwd": payload.get("cwd"),
        "transcript_path": payload.get("transcriptPath"),
    }
    if event == "SessionStart":
        # Antigravity's SessionStart has no source field.
        fields["source"] = "startup"
    elif event == "Stop":
        active = payload.get("continuationActive")
        fields["stop_hook_active"] = active if isinstance(active, bool) else False
    return fields


def emit(event: str, context: str) -> dict:
    """Context to inject on SessionStart, in Antigravity's shape."""
    return {"injectSteps": [{"userMessage": context}]}


# --- Antigravity transcript --------------------------------------------------

_USER_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def _user_text(content) -> str:
    if not isinstance(content, str):
        return ""
    match = _USER_REQUEST.search(content)
    return match.group(1) if match else content


def _tail_lines(path: str, tail_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            chunk = fh.read().decode("utf-8", "ignore")
    except OSError:
        return []
    return chunk.splitlines()


def _tail_steps(path: str, tail_bytes: int = TAIL_BYTES):
    """Antigravity steps from the tail, newest first."""
    for line in reversed(_tail_lines(path, tail_bytes)):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if isinstance(step, dict):
            yield step


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def last_usage_tokens(transcript_path: str, tail_bytes: int = TAIL_BYTES) -> int | None:
    """Current context size, from the last PLANNER_RESPONSE step.

    Antigravity reports the step's input tokens and the cached prefix
    separately; the context size is their sum. The newer GENERIC result steps
    carry no token counts, so the scan skips them.
    """
    if not transcript_path:
        return None
    for step in _tail_steps(transcript_path, tail_bytes):
        if step.get("type") != "PLANNER_RESPONSE":
            continue
        return (_as_int(step.get("input_tokens"))
                + _as_int(step.get("cache_read_tokens")))
    return None


def goal_is_active(transcript_path: str, tail_bytes: int = TAIL_BYTES) -> bool:
    """Antigravity has no /goal and no goal_status records in its transcript."""
    return False


# The subset of the shim's tool map that the advisor reads in a transcript
# (see galdr's docs/antigravity-adapters.md and plugins/galdr/shim/README.md):
# run_command, edit_file, write_file and call_mcp_tool. Any other tool keeps
# its own name and its args object.
def _claude_call(call: dict) -> tuple[str, dict]:
    name = call.get("name")
    args = call.get("args")
    args = args if isinstance(args, dict) else {}
    if name == "run_command":
        return "Bash", {"command": args.get("CommandLine") or ""}
    if name == "read_file":
        return "Read", {"file_path": args.get("Path") or ""}
    if name == "edit_file":
        return "Edit", {"file_path": args.get("Path") or "",
                        "old_string": args.get("Target") or "",
                        "new_string": args.get("Replacement") or ""}
    if name == "write_file":
        return "Write", {"file_path": args.get("Path") or "",
                         "content": args.get("Content") or ""}
    if name == "search_web":
        return "WebSearch", {"query": args.get("query") or ""}
    if name == "call_mcp_tool":
        server = args.get("ServerName") or ""
        tool = args.get("ToolName") or ""
        arguments = args.get("Arguments")
        return (f"mcp__{server}__{tool}",
                arguments if isinstance(arguments, dict) else {})
    return (name if isinstance(name, str) else ""), args


def tail_records(transcript_path: str, tail_bytes: int = TAIL_BYTES) -> list[dict]:
    """The tail's Antigravity steps as Claude-shaped records, oldest first.

    The shared advisor reads Claude's record shape: a user prompt, assistant
    tool_use blocks and user tool_result blocks. Antigravity writes one step
    per line: USER_INPUT holds the prompt inside <USER_REQUEST>, a
    PLANNER_RESPONSE holds `tool_calls`, and the GENERIC step after a call
    holds its result. Calls get synthetic ids paired with the following GENERIC
    steps in order, which is the only order the transcript records.
    """
    out: list[dict] = []
    pending: list[str] = []
    serial = 0
    for step in reversed(list(_tail_steps(transcript_path, tail_bytes))):
        kind = step.get("type")
        if kind == "USER_INPUT":
            out.append({"type": "user", "message": {
                "role": "user", "content": _user_text(step.get("content"))}})
        elif kind == "PLANNER_RESPONSE":
            content: list[dict] = []
            text = step.get("content")
            if isinstance(text, str) and text:
                content.append({"type": "text", "text": text})
            calls = step.get("tool_calls")
            if isinstance(calls, list):
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    name, tool_input = _claude_call(call)
                    serial += 1
                    tool_id = f"antigravity-{serial}"
                    pending.append(tool_id)
                    content.append({"type": "tool_use", "id": tool_id,
                                    "name": name, "input": tool_input})
            if content:
                out.append({"type": "assistant", "message": {"content": content}})
        elif kind == "GENERIC":
            serial += 1
            tool_id = pending.pop(0) if pending else f"antigravity-result-{serial}"
            raw = step.get("content")
            result_content = raw if isinstance(raw, (str, list)) else ""
            exit_code = step.get("exit_code")
            failed = exit_code not in (None, 0, "0", False)
            out.append({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": tool_id,
                "content": result_content, "is_error": bool(failed)}]}})
    return out


# --- Shared hook bodies ------------------------------------------------------

_CLAUDE_MODULES: dict[str, object] = {}


def claude_module(name: str):
    """Load a shared Claude adapter module and return it.

    The hook logic lives once in adapters/claude/, over the shared scripts/.
    This adapter translates Antigravity's input and reply and calls that same
    body, the way the shim runs a Claude hook in Antigravity. The loaded
    module's `import _common` resolves to this module, so its transcript
    readers and emit use Antigravity's shapes.
    """
    if name in _CLAUDE_MODULES:
        return _CLAUDE_MODULES[name]
    claude_dir = Path(__file__).resolve().parents[1] / "claude"
    if str(claude_dir) not in sys.path:
        sys.path.insert(0, str(claude_dir))
    path = claude_dir / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_handoff_claude_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    _CLAUDE_MODULES[name] = module
    spec.loader.exec_module(module)
    return module


def run(handler) -> None:
    """Read Antigravity's input, run handler, print one JSON object, exit 0.

    Whatever goes wrong, the reply is `{}`: non-blocking on SessionStart and
    Stop.
    """
    try:
        raw = sys.stdin.read()
        if disabled():
            try:
                loaded = json.loads(raw) if raw.strip() else {}
                cwd = loaded.get("cwd") if isinstance(loaded, dict) else None
            except ValueError:
                cwd = None
            if not isinstance(cwd, str):
                cwd = None
            try:
                hs.record_standdown(cwd, Path(sys.argv[0]).stem, "disabled")
            except Exception:
                pass
            result = {}
        elif not raw.strip():
            result = {}
        else:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("hook input is not a JSON object")
            apply_env(payload)
            result = handler(payload)
        print(json.dumps(result if isinstance(result, dict) else {},
                         ensure_ascii=False))
    except BaseException:
        log(traceback.format_exc())
        try:
            print("{}")
        except Exception:
            pass
    raise SystemExit(0)
