"""Optional macOS integration test. Real cmux hook consumer, fake GUI, empty home.

Run with python3 tests/probe_cmux.py [--root PATH] [--report-only].
The shim forwards only Antigravity hook payloads to the synchronous consumer.
No installed cmux sessions, panes, shell configuration, or network are used.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from uuid import uuid4

CLI = "/Applications/cmux.app/Contents/Resources/bin/cmux"
ROOT = Path(__file__).resolve().parents[1]


def reply(listener, ws, surface):
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        with client, client.makefile("rb") as stream:
            try:
                for line in stream:
                    if not line.startswith(b"{"):
                        client.sendall(b"OK\n")
                        continue
                    req = json.loads(line)
                    result = {"workspace_id": ws, "surface_id": surface, "source": "surface",
                              "surfaces": [{"id": surface, "ref": "surface:1"}]}
                    client.sendall((json.dumps({"id": req.get("id"), "ok": True, "result": result}) + "\n").encode())
            except OSError:
                continue


def probe(root, tmp, listener):
    ws, surface = str(uuid4()), str(uuid4())
    sock = str(tmp / "fake.sock")
    listener.bind(sock)
    listener.listen()
    threading.Thread(target=reply, args=(listener, ws, surface), daemon=True).start()
    shim = tmp / "consumer"
    shim.write_text(f"""#!/bin/sh
if [ "$1" = --socket ] && [ "$2" = "{sock}" ] && [ "$3 $4 $5" = "hooks enqueue antigravity" ]; then
    if [ "$6" = "prompt-submit" ] && [ -f "$HOME/drop-once" ]; then
        mv "$HOME/drop-once" "$HOME/dropped"
        cat >/dev/null
        exit 0
    fi
    exec "{CLI}" --socket "{sock}" hooks antigravity "$6"
fi
exit 0
""")
    shim.chmod(0o700)
    env = dict(HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp),
               PATH="/usr/bin:/bin", CMUX_SOCKET_PATH=sock, CMUX_ALLOW_SOCKET_OVERRIDE="1",
               CMUX_AGENT_HOOK_STATE_DIR=str(tmp), CMUX_WORKSPACE_ID=ws, CMUX_SURFACE_ID=surface,
               CMUX_BUNDLED_CLI_PATH=str(shim), AGY_CMUX_BRIDGE_CACHE_DIR=str(tmp),
               AGY_CMUX_OWNER_PID=str(os.getpid()))
    scripts = root.resolve() / "sidebars"
    results = {}
    for name, events in [
        ("single", "ps"), ("repeated", "pppps"), ("yield", "pyps"),
        ("ask", "paqps"), ("two_turns", "ppspps"), ("statusline_resume", "prps"),
        ("medium", "p" * 11 + "s"), ("long", "p" * 65 + "s"),
        ("lost_first_submit", "dpps"), ("duplicate_stop", "ppss"), ("mixed_hooks", "plps"),
        ("legacy", "llpps"), ("root_ask", "paqps"), ("root_repeated", "ppps"),
        ("root_legacy", "llpps"), ("root_migrated", "llmpps"),
    ]:
        case = tmp / name
        case.mkdir()
        store = case / "antigravity-hook-sessions.json"
        env.update(CMUX_AGENT_HOOK_STATE_DIR=str(case), AGY_CMUX_BRIDGE_CACHE_DIR=str(case),
                   AGY_CMUX_HOOK_SESSIONS_PATH=str(store))
        env.pop("CMUX_SUPPRESS_SUBAGENT_NOTIFICATIONS", None)
        if name.startswith("root_"):
            # Test an explicitly foreground agent independently of the test host's ancestors.
            env["CMUX_SUPPRESS_SUBAGENT_NOTIFICATIONS"] = "0"
        conv = str(uuid4())
        depths = []
        settled = []
        observations = []
        for i, char in enumerate(events):
            if char == "d":
                (tmp / "drop-once").touch()
                char = "p"
            mode = dict(p="pre-invocation", a="pre-ask", q="post-ask", s="stop", y="stop").get(char)
            payload = {"conversationId": conv, "session_id": conv, "cwd": str(tmp)}
            if char == "m":
                # Model an offline migration ONLY inside this synthetic fixture.
                assert store.parent.parent == tmp
                doc = json.loads(store.read_text())
                doc["sessions"][conv].pop("activePromptDepth")
                store.write_text(json.dumps(doc))
                depths.clear()
                continue
            if char in "lr":
                payload["hookEventName"] = "PreInvocation"
                if char == "l":  # Seed two anonymous submissions, as in pre-upgrade sessions.
                    cmd = [CLI, "--socket", sock, "hooks", "antigravity", "prompt-submit"]
                else:
                    cmd = [sys.executable, "-c", """
import json, runpy, sys
sys.path.insert(0, sys.argv[1])
mod = runpy.run_path(sys.argv[1] + '/agy-statusline.py')
assert mod['_run_cmux'](['hooks','enqueue','antigravity','prompt-submit'], json.load(sys.stdin))
""", str(scripts)]
            else:
                if char in "sy":
                    payload.update(fullyIdle=char == "s", terminationReason="NO_TOOL_CALL")
                if char in "aq":
                    payload["toolCall"] = {"id": "q1"}
                if char == "p":
                    payload["invocationNum"] = i
                cmd = [sys.executable, str(scripts / "agy-cmux-bridge.py"), mode]
            subprocess.run(cmd, input=json.dumps(payload), env=env, cwd=tmp,
                           text=True, capture_output=True, timeout=10, check=True)
            if events[i] == "d":
                assert (tmp / "dropped").exists() and not store.exists()
                continue
            record = json.loads(store.read_text())["sessions"][conv]
            if char in "pr":
                observations.append(record.get("agentLifecycle") == "running")
            if name.endswith("ask"):
                print(char, record.get("agentLifecycle"), record.get("runtimeStatus"), record.get("turnSettled"))
            depths.append(record.get("activePromptDepth", 0))
            if char == "s":
                settled.append(record.get("turnSettled") is True and record.get("agentLifecycle") == "idle")
        print(name, "peak", max(depths), "end", depths[-1], "settled", settled, flush=True)
        results[name] = all(settled) and all(observations) and max(depths) == 1
    trace = [json.loads(row) for f in tmp.glob("*/trace.jsonl") for row in f.read_text().splitlines()]
    assert not [a for r in trace for a in r["actions"] if ":err" in a]
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp") as td, socket.socket(socket.AF_UNIX) as sock:
        outcomes = probe(args.root, Path(td), sock)
    print("Did not settle cleanly:", [name for name, ok in outcomes.items() if not ok])
    if not args.report_only:
        assert all(outcomes.values()), outcomes
