"""Attach the same cmux turn ID to all submissions until a delivered stop.

Both callers hold the surface dispatch lock. A PreInvocation is a model
invocation, not necessarily a new user turn. In cmux 0.65.2 untagged
submissions each push a new frame which a single Stop cannot unwind.
"""

from __future__ import annotations

import os
from uuid import uuid4


def deliver(args, payload, cache_dir, surface_key, read, write, send):
    if args[:3] != ["hooks", "enqueue", "antigravity"] or not payload:
        return send(payload)
    event = args[3]
    conv = payload.get("conversationId") or payload.get("session_id")
    if not conv or not cache_dir or not surface_key or event not in (
        "prompt-submit", "stop", "session-end", "notification",
    ):
        return send(payload)

    path = os.path.join(cache_dir, f"turns-{surface_key}.json")
    turns = read(path)
    current = turns.get(conv)
    if not isinstance(current, dict):
        current = {}
    token = current.get("id")
    if event == "prompt-submit" and (not token or current.get("closed")):
        token = str(uuid4())
        # Save before delivery so an uncertain result can be retried with the same ID.
        turns.pop(conv, None)
        turns[conv] = {"id": token}
        if len(turns) > 64:
            turns = dict(list(turns.items())[-64:])
        if not write(path, turns):
            return False
    if not token or (current.get("closed") and event == "notification"):
        return send(payload)

    ok = send({**payload, "turn_id": token})
    if ok and event in ("stop", "session-end") and not current.get("closed"):
        turns[conv] = {"id": token, "closed": True}
        write(path, turns)
    return ok
