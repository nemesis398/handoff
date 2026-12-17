# adapters/antigravity/_common.py
"""Shared plumbing for the Antigravity hook adapters.

Antigravity's hooks differ from Claude Code's in the input field names and the
reply objects. This module maps the first, writes the second, and then runs
the same hook body the Claude adapters run, over the shared scripts/ modules.
Every adapter writes exactly one JSON object to stdout and exits 0, whatever
happens: `{}` is the non-blocking reply for SessionStart.

The captured hook input beside this adapter is galdr's fixture, copied into
this repository's tests/fixtures/antigravity/.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import handoff_state as hs  # noqa: E402


def disabled() -> bool:
    """The kill switch, read from the Claude module. Fails open if it cannot load."""
    try:
        return bool(claude_module("_common").disabled())
    except Exception:
        return False


def log(message: str) -> None:
    """Write to the exception log through the Claude module, fail open."""
    try:
        claude_module("_common").log(message)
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
    return fields


def emit(event: str, context: str) -> dict:
    """Context to inject on SessionStart, in Antigravity's shape."""
    return {"injectSteps": [{"userMessage": context}]}


# --- Shared hook bodies ------------------------------------------------------

_CLAUDE_MODULES: dict[str, object] = {}


def claude_module(name: str):
    """Load a shared Claude adapter module and return it.

    The hook logic lives once in adapters/claude/, over the shared scripts/.
    This adapter translates Antigravity's input and reply and calls that same
    body, the way the shim runs a Claude hook in Antigravity. While the module
    executes, `sys.modules["_common"]` is this module, so its `import _common`
    and `from _common import hs` resolve here and its emit uses Antigravity's
    shape. A module is cached only after it executes cleanly.
    """
    if name in _CLAUDE_MODULES:
        return _CLAUDE_MODULES[name]
    this = sys.modules.get(__name__)
    if this is None:
        raise ImportError("antigravity _common is not registered in sys.modules")
    claude_dir = Path(__file__).resolve().parents[1] / "claude"
    path = claude_dir / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_handoff_claude_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get("_common")
    sys.modules["_common"] = this
    try:
        spec.loader.exec_module(module)
    finally:
        if previous is None:
            sys.modules.pop("_common", None)
        else:
            sys.modules["_common"] = previous
    _CLAUDE_MODULES[name] = module
    return module


def run(handler) -> None:
    """Read Antigravity's input, run handler, print one JSON object, exit 0.

    Whatever goes wrong, the reply is `{}`: non-blocking on SessionStart.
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
