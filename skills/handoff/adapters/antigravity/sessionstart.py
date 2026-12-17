#!/usr/bin/env python3
# adapters/antigravity/sessionstart.py
"""SessionStart hook: hand the new session the slice of the board it needs.

Antigravity's input is mapped to the shared SessionStart body and its reply is
Antigravity's injectSteps shape. Antigravity's SessionStart has no source
field, so every start behaves like Claude's startup start. A subagent's
SessionStart injects nothing: its conversationId differs from
rootConversationId.
"""
from __future__ import annotations

import _common


def handle(payload: dict) -> dict | None:
    root = payload.get("rootConversationId")
    if root and root != payload.get("conversationId"):
        return None
    sessionstart = _common.claude_module("sessionstart")
    return sessionstart.handle(_common.claude_fields(payload, "SessionStart"))


if __name__ == "__main__":
    _common.run(handle)
