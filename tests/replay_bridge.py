"""Replay redacted hook traces through the FSM and estimate prompt depth.

This models cmux 0.65.2 for clean sessions. It is not a measurement of the UI.
Run against a local cache with python3 tests/replay_bridge.py ~/.cache/cmux-agy/trace.jsonl{.1,}
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys


def replay(files, root):
    sys.path.insert(0, str(root / "sidebars/lib"))
    import bridge_fsm as fsm
    if (root / "sidebars/lib/turn_identity.py").exists():
        from turn_identity import deliver
    else:
        def deliver(args, payload, cache, surface, read, write, send):
            return send(payload)

    rows = [json.loads(line) for path in files for line in path.read_text().splitlines() if line.strip()]
    roots = {}
    for r in rows:
        if not r["sub"]:
            roots.setdefault(r["surf"], r["conv"])
    docs, states = {}, {}
    counts = Counter()
    active = defaultdict(list)
    complete = defaultdict(bool)
    starts = set()
    for r in rows:
        surface = r["surf"]
        if surface not in roots:
            counts["unbound"] += 1
            continue
        if not r["sub"] and r["mode"] in ("session-start", "pre-invocation"):
            roots[surface] = r["conv"]
        if r["mode"] not in ("session-start", "pre-invocation", "stop", "session-end"):
            raise ValueError("Trace lacks enough payload detail for this event")
        inp = r["in"]
        payload = dict(conversationId=r["conv"], invocationNum=inp.get("invNum"),
                       fullyIdle=inp.get("fullyIdle"), terminationReason=inp.get("reason"))
        if r["sub"]:
            payload["rootConversationId"] = roots[surface]
            payload["parentConversationId"] = roots[surface]
        state = states.setdefault(surface, fsm.SurfaceState(phase=r["before"], conv_id=roots[surface]))
        ext = fsm.ExternalContext(now=r["ts"], has_statusline_confirm=r["confirm"])
        result = fsm.step(state, r["mode"], payload, ext)
        states[surface] = result.state
        counts["events"] += 1
        if (result.state.phase, result.state.unread, len(result.state.active_workers),
            fsm.displayed_swarm_count(result.state.active_workers, result.state.swarm_active)) != (
            r["after"], r["unread"], r["workers"], r["swarm"]
        ):
            counts["state_mismatches"] += 1

        def send(body):
            token = body.get("turn_id")
            stack = active[(surface, r["conv"])]
            if event == "prompt-submit":
                counts["prompts"] += 1
                if not token or not stack or stack[-1] != token:
                    stack.append(token)
                if (surface, r["conv"]) not in starts:
                    starts.add((surface, r["conv"]))
                    complete[surface] = inp.get("invNum") == 0
            else:
                counts["stops"] += 1
                if stack:
                    stack.pop()
                if complete[surface]:
                    counts["full_stops"] += 1
                    if not stack:
                        counts["full_settled"] += 1
                if not stack:
                    counts["settled"] += 1
                complete[surface] = True
            return True

        for action in result.actions:
            if action.kind not in ("cmux_prompt_submit", "cmux_stop"):
                continue
            event = "prompt-submit" if action.kind == "cmux_prompt_submit" else "stop"
            assert deliver(["hooks", "enqueue", "antigravity", event], payload, "memory", surface,
                           lambda path: dict(docs.get(path, {})),
                           lambda path, doc: docs.update({path: dict(doc)}) or True, send)
    print("surfaces", len(states), dict(counts))
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    replay(args.files, args.root)
