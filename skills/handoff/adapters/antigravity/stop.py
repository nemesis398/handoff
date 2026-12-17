#!/usr/bin/env python3
# adapters/antigravity/stop.py
"""Stop hook: measure the context and advise when to compact or start fresh.

The shared Stop body runs over the Antigravity transcript: the context size is
the last PLANNER_RESPONSE's input_tokens plus cache_read_tokens, and the turn's
signals are read from the converted steps. Antigravity's Stop reply carries
text only as a continue reason, so the advice goes there; `{}` allows the stop.
"""
from __future__ import annotations

import _common


def handle(payload: dict) -> dict | None:
    stop = _common.claude_module("stop")
    reply = stop.handle(_common.claude_fields(payload, "Stop"))
    if not isinstance(reply, dict):
        return None
    message = reply.get("systemMessage")
    if not isinstance(message, str) or not message:
        return None
    return {"decision": "continue", "reason": message}


if __name__ == "__main__":
    _common.run(handle)
