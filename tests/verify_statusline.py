#!/usr/bin/env python3
"""Comprehensive regression tests for agy-statusline.py Option A (tool_confirmation_pending)."""

import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
import time

STATUSLINE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "sidebars", "agy-statusline.py"))


def make_env(
    tmpdir: str,
    fail_cmd: str = "",
    owner_pid: str | None = None,
    sync_dispatch: bool = True,
) -> tuple[dict, str, str]:
    log_path = os.path.join(tmpdir, "cmux-calls.jsonl")
    mock_bin = os.path.join(tmpdir, "mock-cmux")
    sock_path = os.path.join(tmpdir, "mock.sock")
    cache_dir = os.path.join(tmpdir, "cache")
    open(sock_path, "w").close()

    with open(mock_bin, "w", encoding="utf-8") as f:
        f.write(f"""#!/bin/sh
stdin_body=$(cat 2>/dev/null || true)
printf '%s\\t%s\\t%s\\n' "${{CMUX_ANTIGRAVITY_PID:-}}" "$*" "$stdin_body" >> {log_path!r}
if [ -n "$MOCK_FAIL_CMD" ]; then
  for a in "$@"; do
    if [ "$a" = "$MOCK_FAIL_CMD" ]; then
      exit 1
    fi
  done
fi
exit 0
""")
    os.chmod(mock_bin, os.stat(mock_bin).st_mode | stat.S_IXUSR)

    env = os.environ.copy()
    env.update({
        "CMUX_BUNDLED_CLI_PATH": mock_bin,
        "CMUX_SOCKET_PATH": sock_path,
        "CMUX_SURFACE_ID": "surface:test-sl-1",
        "CMUX_WORKSPACE_ID": "ws:test-sl-1",
        "AGY_CMUX_BRIDGE_CACHE_DIR": cache_dir,
        "AGY_CMUX_HOOK_SESSIONS_PATH": os.path.join(tmpdir, "hook-sessions.json"),
        "MOCK_FAIL_CMD": fail_cmd,
    })
    if sync_dispatch:
        env["AGY_STATUSLINE_SYNC_DISPATCH"] = "1"
    else:
        env.pop("AGY_STATUSLINE_SYNC_DISPATCH", None)
    if owner_pid is not None:
        env["AGY_CMUX_OWNER_PID"] = owner_pid
    else:
        env.pop("AGY_CMUX_OWNER_PID", None)
    env.pop("CMUX_ANTIGRAVITY_PID", None)
    env.pop("CMUX_ANTIGRAVITY_HOOKS_DISABLED", None)
    env.pop("AGY_CMUX_BRIDGE_DISABLED", None)
    env.pop("AGY_STATUSLINE_NO_CMUX_CONFIRM", None)
    return env, log_path, cache_dir


def run_statusline(
    payload: dict | str,
    env: dict,
    extra_args: list[str] | None = None,
) -> subprocess.CompletedProcess:
    stdin_text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, STATUSLINE, *(extra_args or [])],
        input=stdin_text,
        text=True,
        capture_output=True,
        env=env,
        timeout=5,
        check=True,
    )


def read_calls(log_path: str) -> list[dict]:
    if not os.path.exists(log_path):
        return []
    out = []
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            parts = line.split("\t", 2)
            pid_part = parts[0]
            args_part = parts[1] if len(parts) > 1 else ""
            body_part = parts[2] if len(parts) > 2 else ""
            body_obj = None
            if body_part.strip():
                try:
                    body_obj = json.loads(body_part)
                except Exception:
                    body_obj = body_part
            out.append({
                "pid_env": pid_part,
                "args": args_part.strip().split(),
                "stdin": body_obj,
            })
    return out


def base_payload(
    session_id: str = "conv-1",
    agent_state: str = "running",
    pending: bool | None = None,
    task_count: int | None = None,
) -> dict:
    p = {
        "session_id": session_id,
        "agent_state": agent_state,
        "model": {"display_name": "Gemini 4 Neon (High)"},
        "cycle_mode": "auto",
        "workspace": {"current_dir": "/tmp/demo"},
    }
    if pending is True:
        p["tool_confirmation_pending"] = True
    elif pending is False:
        p["tool_confirmation_pending"] = False
    if task_count is not None:
        p["task_count"] = task_count
    return p


def write_stop_state(cache_dir: str, surface_id: str, obj: dict) -> None:
    os.makedirs(cache_dir, exist_ok=True)
    safe = surface_id.replace(":", "_")
    path = os.path.join(cache_dir, f"stop-{safe}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)


def write_hook_sessions(env: dict, sessions: dict) -> None:
    path = env["AGY_CMUX_HOOK_SESSIONS_PATH"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"sessions": sessions}, f)


def test_steady_state_no_io() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env, log_path, cache_dir = make_env(tmp, owner_pid=str(os.getpid()))
        res = run_statusline(base_payload(pending=None), env)
        assert "Neon" in res.stdout, res.stdout
        assert res.stderr == "", res.stderr
        assert read_calls(log_path) == []
        state_file = os.path.join(cache_dir, "statusline-confirm-surface_test-sl-1.json")
        assert not os.path.exists(state_file), "steady false should not create state file"


def test_edge_triggered_raise_dedupe_and_clear() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)

        # False -> True raises notification exactly once
        res = run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert "Neon" in res.stdout
        calls = read_calls(log_path)
        assert len(calls) == 1, calls
        assert calls[0]["args"][-2:] == ["antigravity", "notification"], calls[0]
        assert calls[0]["pid_env"] == my_pid, calls[0]
        assert calls[0]["stdin"]["notification_type"] == "permission_prompt", calls[0]
        assert calls[0]["stdin"]["session_id"] == "conv-1", calls[0]

        # 5 repeated True redraws emit ZERO extra calls
        for _ in range(5):
            run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # True -> False with active agent_state clears unread and emits prompt-submit
        run_statusline(base_payload(agent_state="running", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"], calls[1]
        assert calls[2]["args"][-2:] == ["antigravity", "prompt-submit"], calls[2]
        assert calls[2]["pid_env"] == my_pid, calls[2]

        # Subsequent False redraws emit ZERO extra calls
        for _ in range(5):
            run_statusline(base_payload(agent_state="running", pending=None), env)
        assert len(read_calls(log_path)) == 3


def test_deferred_resume_when_agent_state_lags() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)

        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Frame 1 after approval: pending=False, but agent_state still "idle"
        run_statusline(base_payload(agent_state="idle", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, calls
        assert "mark-notification-read" in calls[1]["args"]

        # Frame 2: agent_state flips to "thinking" -> emits prompt-submit once
        run_statusline(base_payload(agent_state="thinking", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert calls[2]["args"][-2:] == ["antigravity", "prompt-submit"]

        # Frame 3: still "thinking" -> no duplicate prompt-submit
        run_statusline(base_payload(agent_state="thinking", pending=None), env)
        assert len(read_calls(log_path)) == 3


def test_cancel_with_stop_does_not_emit_prompt_submit() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)

        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Bridge records Stop after raisedAt
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "Stop",
            "convId": "conv-1",
            "pendingAsks": {},
            "ts": time.time() + 1.0,
        })

        # Pending clears after user cancelled
        run_statusline(base_payload(agent_state="idle", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, calls
        assert "mark-notification-read" in calls[1]["args"]

        # Even if a later frame has active state, awaitingResume was NOT armed
        run_statusline(base_payload(agent_state="running", pending=None), env)
        assert len(read_calls(log_path)) == 2


def test_respects_pending_asks_both_ways() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)

        # Case A: ask_question is ALREADY open when tool_confirmation_pending turns True
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "PreAsk",
            "convId": "conv-1",
            "pendingAsks": {"call-1": {"convId": "conv-1", "rootConvId": "conv-1", "ts": time.time()}},
            "askPending": True,
            "ts": time.time(),
        })
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        # Should NOT clobber ask_question's notification message
        assert read_calls(log_path) == []

        # Case B: foreground confirmation opened first, then subagent ask_question opened
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "PostAsk",
            "convId": "conv-1",
            "pendingAsks": {},
            "askPending": False,
            "ts": time.time() - 5.0,
        })
        # Reset pending to False then True so foreground owns it
        run_statusline(base_payload(agent_state="running", pending=None), env)
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Subagent ask_question opens concurrently
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "PreAsk",
            "convId": "conv-1",
            "pendingAsks": {"sub-ask-1": {"convId": "sub-1", "rootConvId": "conv-1", "ts": time.time()}},
            "askPending": True,
            "ts": time.time(),
        })
        # Foreground confirmation clears while subagent ask_question is still pending -> MUST NOT clear Ruby
        run_statusline(base_payload(agent_state="running", pending=None), env)
        assert len(read_calls(log_path)) == 1, read_calls(log_path)


def test_conversation_switch_retires_old_and_handles_new() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)

        run_statusline(base_payload(session_id="conv-old", agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Old agy switched to conv-new (pending=False): MUST retire conv-old
        # via mark-notification-read + stop (NOT prompt-submit conv-new).
        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"], calls[1]
        assert calls[2]["args"][-2:] == ["antigravity", "stop"], calls[2]
        assert calls[2]["stdin"]["session_id"] == "conv-old", calls[2]
        assert calls[2]["pid_env"] == my_pid, calls[2]

        # New conversation later hits confirmation -> raises cleanly for conv-new
        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=True), env)
        calls = read_calls(log_path)
        assert len(calls) == 4, calls
        assert calls[3]["args"][-2:] == ["antigravity", "notification"]
        assert calls[3]["stdin"]["session_id"] == "conv-new"

        # Switching directly from conv-new (pending=True) into conv-third (pending=True)
        # retires conv-new AND raises conv-third in the same reconciliation.
        run_statusline(base_payload(session_id="conv-third", agent_state="idle", pending=True), env)
        calls = read_calls(log_path)
        assert len(calls) == 7, calls
        assert "mark-notification-read" in calls[4]["args"]
        assert calls[5]["args"][-2:] == ["antigravity", "stop"]
        assert calls[5]["stdin"]["session_id"] == "conv-new"
        assert calls[6]["args"][-2:] == ["antigravity", "notification"]
        assert calls[6]["stdin"]["session_id"] == "conv-third"


def test_malformed_json_does_not_clear_pending() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env, log_path, _ = make_env(tmp, owner_pid=str(os.getpid()))
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Empty or malformed stdin must NOT flip True -> False
        run_statusline("", env)
        run_statusline("{broken json", env)
        run_statusline("{}", env)
        assert len(read_calls(log_path)) == 1


def test_opt_outs_and_title_mode_have_no_side_effects() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env, log_path, _ = make_env(tmp, owner_pid=str(os.getpid()))

        # --title mode
        res = run_statusline(base_payload(pending=True), env, extra_args=["--title"])
        assert "Neon" in res.stdout
        assert read_calls(log_path) == []

        # --no-cmux-confirm flag
        run_statusline(base_payload(pending=True), env, extra_args=["--no-cmux-confirm"])
        assert read_calls(log_path) == []

        # AGY_CMUX_BRIDGE_DISABLED=1 disables bridge/statusline side effects
        env_dis = dict(env, AGY_CMUX_BRIDGE_DISABLED="1")
        run_statusline(base_payload(pending=True), env_dis)
        assert read_calls(log_path) == []

        # Missing CMUX_SURFACE_ID
        env_no_surf = dict(env)
        env_no_surf.pop("CMUX_SURFACE_ID", None)
        run_statusline(base_payload(pending=True), env_no_surf)
        assert read_calls(log_path) == []

        # CMUX_ANTIGRAVITY_HOOKS_DISABLED=1 (used to silence duplicate cmux raw hooks)
        # MUST NOT disable statusline confirmation bridging
        env_raw_off = dict(env, CMUX_ANTIGRAVITY_HOOKS_DISABLED="1")
        run_statusline(base_payload(pending=True), env_raw_off)
        assert len(read_calls(log_path)) == 1


def test_detached_async_worker_mode() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)

        res = run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert "Neon" in res.stdout

        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 1:
            time.sleep(0.03)
        calls = read_calls(log_path)
        assert len(calls) == 1, f"expected detached worker call, got {calls}"
        assert calls[0]["args"][-2:] == ["antigravity", "notification"]
        assert calls[0]["pid_env"] == my_pid


def test_cmux_failure_does_not_break_rendering() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env, log_path, _ = make_env(tmp, fail_cmd="notification", owner_pid=str(os.getpid()))
        res = run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert "Neon" in res.stdout
        assert res.stderr == ""
        assert len(read_calls(log_path)) == 1


def test_render_never_blocks_when_dispatch_lock_held() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        os.makedirs(cache_dir, exist_ok=True)
        lock_path = os.path.join(cache_dir, "statusline-confirm-surface_test-sl-1.dispatch.lock")
        lf = open(lock_path, "w", encoding="utf-8")
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            t0 = time.monotonic()
            res = run_statusline(base_payload(agent_state="idle", pending=True), env)
            elapsed = time.monotonic() - t0
            assert "Neon" in res.stdout
            assert elapsed < 0.8, f"render blocked while dispatch.lock held: {elapsed:.2f}s"
            assert read_calls(log_path) == [], "worker must wait for dispatch.lock"
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            lf.close()

        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 1:
            time.sleep(0.03)
        calls = read_calls(log_path)
        assert len(calls) == 1 and calls[0]["args"][-2:] == ["antigravity", "notification"], calls


def test_fail_closed_pid_never_enqueues_hooks() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env, log_path, _ = make_env(tmp, owner_pid="none")
        # No verified live agy PID -> MUST NOT call hooks enqueue
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert read_calls(log_path) == [], read_calls(log_path)

        # Dead CMUX_ANTIGRAVITY_PID in env -> still MUST fail closed
        env_dead = dict(env, CMUX_ANTIGRAVITY_PID="99999999")
        run_statusline(base_payload(agent_state="idle", pending=True), env_dead)
        assert read_calls(log_path) == [], read_calls(log_path)


def test_running_to_idle_race_uses_freshest_obs() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Hold dispatch.lock while two rapid async redraws arrive: running -> idle
        env_async = dict(env)
        env_async.pop("AGY_STATUSLINE_SYNC_DISPATCH", None)
        lock_path = os.path.join(cache_dir, "statusline-confirm-surface_test-sl-1.dispatch.lock")
        lf = open(lock_path, "w", encoding="utf-8")
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            run_statusline(base_payload(agent_state="running", pending=None), env_async)
            run_statusline(base_payload(agent_state="idle", pending=None), env_async)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            lf.close()

        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 2:
            time.sleep(0.03)
        time.sleep(0.25)
        calls = read_calls(log_path)
        assert len(calls) == 2, f"stale running frame must NOT emit prompt-submit: {calls}"
        assert "mark-notification-read" in calls[1]["args"], calls[1]


def test_failed_clear_rpc_retries_cleanly() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env_ok, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        run_statusline(base_payload(agent_state="idle", pending=True), env_ok)
        assert len(read_calls(log_path)) == 1

        # Clear while prompt-submit fails: mark-notification-read succeeds, needSettle stays True
        env_fail = dict(env_ok, MOCK_FAIL_CMD="prompt-submit")
        run_statusline(base_payload(agent_state="running", pending=None), env_fail)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"]
        assert calls[2]["args"][-2:] == ["antigravity", "prompt-submit"]

        # Backdate lastSpawnTs past backoff so next redraw retries ONLY prompt-submit
        obs_path = os.path.join(cache_dir, "statusline-obs-surface_test-sl-1.json")
        with open(obs_path, "r", encoding="utf-8") as f:
            obs = json.load(f)
        obs["lastSpawnTs"] = time.time() - 5.0
        with open(obs_path, "w", encoding="utf-8") as f:
            json.dump(obs, f)

        run_statusline(base_payload(agent_state="running", pending=None), env_ok)
        calls = read_calls(log_path)
        assert len(calls) == 4, calls
        assert calls[3]["args"][-2:] == ["antigravity", "prompt-submit"], calls[3]

        # Further redraws after recovery do nothing
        run_statusline(base_payload(agent_state="running", pending=None), env_ok)
        assert len(read_calls(log_path)) == 4


def test_delayed_raise_aborted_on_stop_and_session_end() -> None:
    for ev_name in ("Stop", "SessionEnd"):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            my_pid = os.getpid()
            env, log_path, cache_dir = make_env(tmp, owner_pid=str(my_pid))
            os.makedirs(cache_dir, exist_ok=True)
            now = time.time()
            # Pre-write pending obs at T-2s, then Stop/SessionEnd at T-1s
            obs_path = os.path.join(cache_dir, "statusline-obs-surface_test-sl-1.json")
            with open(obs_path, "w", encoding="utf-8") as f:
                json.dump({
                    "pending": True,
                    "agentState": "idle",
                    "convId": "conv-1",
                    "cwd": "/tmp/demo",
                    "ownerPid": my_pid,
                    "ownerConvId": "conv-1",
                    "obsTs": now - 2.0,
                    "edgeTs": now - 2.0,
                    "lastSpawnTs": now - 2.0,
                }, f)
            write_stop_state(cache_dir, "surface:test-sl-1", {
                "event": ev_name,
                "convId": "conv-1",
                "pendingAsks": {},
                "ts": now - 1.0,
            })
            subprocess.run(
                [sys.executable, STATUSLINE, "--cmux-sync-surface", "surface:test-sl-1"],
                env=env,
                timeout=5,
                check=True,
            )
            assert read_calls(log_path) == [], f"delayed raise should abort on {ev_name}"


def test_idle_cancel_without_stop_settles_after_grace() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.15"

        run_statusline(base_payload(agent_state="idle", pending=True), env)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 1:
            time.sleep(0.03)
        assert len(read_calls(log_path)) == 1

        # Clear to idle with NO Stop hook and NO further redraws -> detached idle-check settles via stop
        run_statusline(base_payload(agent_state="idle", pending=None), env)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 3:
            time.sleep(0.04)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"], calls[1]
        assert calls[2]["args"][-2:] == ["antigravity", "stop"], calls[2]
        assert calls[2]["stdin"]["session_id"] == "conv-1", calls[2]
        assert calls[2]["pid_env"] == my_pid, calls[2]


def test_bridge_clobber_triggers_reraise() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)

        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 1

        # Simulate a bridge prompt-submit landing after appliedAt while confirmation is still open
        time.sleep(0.02)
        clobber_ts = time.time()
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "PostAsk",
            "convId": "conv-1",
            "pendingAsks": {},
            "ts": clobber_ts,
            "cmuxPromptSubmitTs": clobber_ts,
        })
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, calls
        assert calls[1]["args"][-2:] == ["antigravity", "notification"]

        # Subsequent redraw with same clobber timestamp must NOT re-raise in a loop
        run_statusline(base_payload(agent_state="idle", pending=True), env)
        assert len(read_calls(log_path)) == 2


def test_conv_switch_retains_failed_stop_and_never_substitutes_dead_pid() -> None:
    # Part A: Dead old-conv PID must NOT be substituted with new conv's live PID
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        os.makedirs(cache_dir, exist_ok=True)
        now = time.time()
        with open(os.path.join(cache_dir, "statusline-confirm-surface_test-sl-1.json"), "w", encoding="utf-8") as f:
            json.dump({
                "appliedPending": True,
                "appliedConvId": "conv-exited",
                "appliedAt": now - 5.0,
                "ownerPid": 99999999,
                "ownerConvId": "conv-exited",
                "ts": now - 5.0,
            }, f)
        run_statusline(base_payload(session_id="conv-fresh", agent_state="idle", pending=None), env)
        calls = read_calls(log_path)
        assert len(calls) == 1, f"must NOT emit stop with new agy PID for dead old conv: {calls}"
        assert "mark-notification-read" in calls[0]["args"]

    # Part B: Transient stop failure on conv-switch retains retirement and retries cleanly
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env_ok, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        run_statusline(base_payload(session_id="conv-old", agent_state="idle", pending=True), env_ok)
        assert len(read_calls(log_path)) == 1

        env_fail = dict(env_ok, MOCK_FAIL_CMD="stop")
        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=None), env_fail)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"]
        assert calls[2]["args"][-2:] == ["antigravity", "stop"]

        # Backdate lastSpawnTs so next redraw retries ONLY stop for conv-old
        obs_path = os.path.join(cache_dir, "statusline-obs-surface_test-sl-1.json")
        with open(obs_path, "r", encoding="utf-8") as f:
            obs = json.load(f)
        obs["lastSpawnTs"] = time.time() - 5.0
        with open(obs_path, "w", encoding="utf-8") as f:
            json.dump(obs, f)

        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=None), env_ok)
        calls = read_calls(log_path)
        assert len(calls) == 4, calls
        assert calls[3]["args"][-2:] == ["antigravity", "stop"]
        assert calls[3]["stdin"]["session_id"] == "conv-old"


def test_fast_clear_edge_while_raise_inflight_still_reconciles() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        os.makedirs(cache_dir, exist_ok=True)
        lock_path = os.path.join(cache_dir, "statusline-confirm-surface_test-sl-1.dispatch.lock")
        lf = open(lock_path, "w", encoding="utf-8")
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            # Both True and False edges arrive while worker 1 is blocked on dispatch.lock
            run_statusline(base_payload(agent_state="idle", pending=True), env)
            run_statusline(base_payload(agent_state="running", pending=None), env)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            lf.close()

        time.sleep(0.35)
        # Because latest obs is already pending=False before worker 1 acquired dispatch.lock,
        # worker 1 sees desired=False and applied=False -> clean 0-call no-op (never stuck Ruby!).
        assert read_calls(log_path) == [], read_calls(log_path)


def test_background_task_and_tool_use_stay_working_after_confirm_clear() -> None:
    # Part A: Clearing confirm while idle + active background task (task_count > 0) must
    # resume working (`prompt-submit`) and NEVER emit `stop`.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)
        run_statusline(base_payload(agent_state="idle", pending=True, task_count=1), env)
        assert len(read_calls(log_path)) == 1

        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert "mark-notification-read" in calls[1]["args"], calls[1]
        assert calls[2]["args"][-2:] == ["antigravity", "prompt-submit"], calls[2]

    # Part B: `tool_use` and `calling_tools` are treated as active states (no stop on clear)
    for active_state in ("tool_use", "calling_tools"):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            my_pid = str(os.getpid())
            env, log_path, _ = make_env(tmp, owner_pid=my_pid)
            run_statusline(base_payload(agent_state="idle", pending=True), env)
            run_statusline(base_payload(agent_state=active_state, pending=None), env)
            calls = read_calls(log_path)
            assert len(calls) == 3, (active_state, calls)
            assert calls[2]["args"][-2:] == ["antigravity", "prompt-submit"], (active_state, calls[2])

    # Part C: camelCase `toolConfirmationPending` and blocked `agent_state` also raise Ruby
    for variant in (
        {**base_payload(agent_state="idle", pending=None), "toolConfirmationPending": True},
        base_payload(agent_state="permission", pending=None),
    ):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            my_pid = str(os.getpid())
            env, log_path, _ = make_env(tmp, owner_pid=my_pid)
            run_statusline(variant, env)
            calls = read_calls(log_path)
            assert len(calls) == 1, (variant, calls)
            assert calls[0]["args"][-2:] == ["antigravity", "notification"], calls[0]


def test_bg_task_heals_stopped_cmux_session_and_dedupes() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "Stop",
                "agentLifecycle": "running",
                "runtimeStatus": "needsInput",
            },
        })

        # First redraw with active background task heals cmux: mark-notification-read + prompt-submit
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, calls
        assert "mark-notification-read" in calls[0]["args"], calls[0]
        assert calls[1]["args"][-2:] == ["antigravity", "prompt-submit"], calls[1]
        assert calls[1]["pid_env"] == my_pid, calls[1]
        assert calls[1]["stdin"]["session_id"] == "conv-1", calls[1]

        # cmux updates session store to PreInvocation; subsequent redraws emit ZERO calls
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "PreInvocation",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
        })
        env_fast = dict(env, AGY_STATUSLINE_BG_CHECK_SECS="0")
        for _ in range(4):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env_fast)
        assert len(read_calls(log_path)) == 2


def test_bg_task_already_working_or_ruby_in_cmux_emits_zero_calls() -> None:
    for hook_ev in ("PreInvocation", "Notification"):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            my_pid = str(os.getpid())
            env, log_path, _ = make_env(tmp, owner_pid=my_pid)
            write_hook_sessions(env, {
                "conv-1": {
                    "sessionId": "conv-1",
                    "hookEventName": hook_ev,
                    "agentLifecycle": "running",
                    "runtimeStatus": "running",
                },
            })
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
            assert read_calls(log_path) == [], (hook_ev, read_calls(log_path))


def test_bg_task_silent_cancel_settles_to_stop_after_grace() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.15"
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "Stop",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
        })

        # Heal stopped session while task_count=1
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 2:
            time.sleep(0.03)
        assert len(read_calls(log_path)) == 2, read_calls(log_path)

        # User cancels task silently: task_count 1 -> 0, agent_state stays idle, no bridge Stop
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "PreInvocation",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 3:
            time.sleep(0.04)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert calls[2]["args"][-2:] == ["antigravity", "stop"], calls[2]
        assert calls[2]["stdin"]["session_id"] == "conv-1", calls[2]
        assert calls[2]["pid_env"] == my_pid, calls[2]


def test_bg_task_normal_wakeup_and_bridge_stop_skip_duplicate_calls() -> None:
    # Case A: agy wakes up into active agent_state as task finishes -> zero extra calls
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "Stop"},
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        assert len(read_calls(log_path)) == 2

        run_statusline(base_payload(agent_state="running", pending=None, task_count=0), env)
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 2, read_calls(log_path)

    # Case B: bridge already emitted Stop after bg heal -> zero duplicate stop
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "Stop"},
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        assert len(read_calls(log_path)) == 2

        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "Stop",
            "convId": "conv-1",
            "pendingAsks": {},
            "ts": time.time() + 1.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 2, read_calls(log_path)


def test_bg_task_respects_ruby_priority_and_conv_switch() -> None:
    # Part A: Ruby confirmation wins over bg heal
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "Stop"},
        })
        run_statusline(base_payload(agent_state="idle", pending=True, task_count=1), env)
        calls = read_calls(log_path)
        assert len(calls) == 1 and calls[0]["args"][-2:] == ["antigravity", "notification"], calls

    # Part B: Open ask_question blocks bg heal
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "Stop"},
        })
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "event": "PreAsk",
            "convId": "conv-1",
            "pendingAsks": {"ask-1": {"convId": "conv-1", "rootConvId": "conv-1", "ts": time.time()}},
            "ts": time.time(),
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        assert read_calls(log_path) == [], read_calls(log_path)

    # Part C: Conversation switch retires bg-asserted old conv via stop
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid)
        write_hook_sessions(env, {
            "conv-old": {"sessionId": "conv-old", "hookEventName": "Stop"},
        })
        run_statusline(base_payload(session_id="conv-old", agent_state="idle", pending=None, task_count=1), env)
        assert len(read_calls(log_path)) == 2

        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 3, calls
        assert calls[2]["args"][-2:] == ["antigravity", "stop"], calls[2]
        assert calls[2]["stdin"]["session_id"] == "conv-old", calls[2]


def test_bg_task_duplicate_stop_race_caught_by_bg_recheck() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, _ = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        # cmux initially still shows PreInvocation when agent yields to background task
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "PreInvocation"},
        })
        run_statusline(base_payload(agent_state="running", pending=None, task_count=1), env)
        time.sleep(0.15)
        assert read_calls(log_path) == []

        # Turn yields to idle while background task continues
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=1), env)
        # 150ms later, simulate duplicate cmux Stop hook overwriting hook-sessions.json
        # with NO further statusline redraws
        time.sleep(0.15)
        write_hook_sessions(env, {
            "conv-1": {"sessionId": "conv-1", "hookEventName": "Stop"},
        })

        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 2:
            time.sleep(0.05)
        calls = read_calls(log_path)
        assert len(calls) == 2, f"expected --cmux-bg-recheck to heal duplicate Stop: {calls}"
        assert "mark-notification-read" in calls[0]["args"], calls[0]
        assert calls[1]["args"][-2:] == ["antigravity", "prompt-submit"], calls[1]


def test_dropped_stop_self_heal_and_guards() -> None:
    # Case 1: stopDeliveryFailed=True in stop-<surface>.json heals once and clears flag.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "ts": time.time(),
            "stopDeliveryFailed": True,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 1, calls
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]
        assert calls[0]["pid_env"] == my_pid, calls[0]
        assert calls[0]["stdin"]["session_id"] == "conv-1", calls[0]

        stop_doc = json.load(open(os.path.join(cache_dir, "stop-surface_test-sl-1.json"), "r", encoding="utf-8"))
        assert not stop_doc.get("stopDeliveryFailed"), stop_doc

        # Subsequent idle redraws emit ZERO extra calls.
        for _ in range(3):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 1

    # Case 2: No stopDeliveryFailed, but cmux hook-sessions.json stuck on working past grace.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        stop_ts = time.time() - 10.0
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "ts": stop_ts,
        })
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "PreInvocation",
                "agentLifecycle": "running",
                "runtimeStatus": "working",
            },
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 1, calls
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]

        # Deduped by lastIdleHealStopTs even if hook-sessions.json hasn't flushed yet.
        for _ in range(3):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 1

    # Case 3: Safety guards — NEVER fires during active SwarmWait (`phase == "working"`),
    # Ruby Notification, or open pendingAsks.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "PreInvocation",
                "agentLifecycle": "running",
                "runtimeStatus": "working",
            },
        })
        # 3a. Active swarm coordinator (`phase == "working"`, `agent_state == "idle"`)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "Stop",
            "convId": "conv-1",
            "ts": time.time() - 30.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert read_calls(log_path) == []

        # 3b. Open pendingAsk even if phase somehow stale
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "pendingAsks": {"tc-1": {"ts": time.time()}},
            "ts": time.time() - 30.0,
            "stopDeliveryFailed": True,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert read_calls(log_path) == []

        # 3c. cmux holds a Notification (Ruby needs_input)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "ts": time.time() - 30.0,
        })
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "Notification",
                "runtimeStatus": "needs_input",
            },
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert read_calls(log_path) == []

        # 3d. SessionStart is NOT treated as stuck working
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "SessionStart",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert read_calls(log_path) == []

    # Case 4: Real conv-1 is already Stop, but surface-keyed phantom is stuck on UserPromptSubmit ->
    # statusline emits ONE session-less cleanup stop and dedupes subsequent redraws.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "ts": time.time() - 10.0,
        })
        write_hook_sessions(env, {
            "conv-1": {
                "sessionId": "conv-1",
                "hookEventName": "Stop",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
            "surface:test-sl-1": {
                "sessionId": "surface:test-sl-1",
                "surfaceId": "surface:test-sl-1",
                "hookEventName": "UserPromptSubmit",
                "agentLifecycle": "running",
                "runtimeStatus": "running",
            },
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 1, calls
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]
        assert "session_id" not in calls[0]["stdin"] and "conversationId" not in calls[0]["stdin"], calls[0]

        for _ in range(3):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 1


def test_esc_silent_cancel_settles_working_turn_after_grace() -> None:
    # Case 1: Active foreground turn (`working` -> `idle` on Esc, no Stop hook, no further redraws)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.15"

        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "askPending": False,
            "unread": False,
            "activeWorkers": {},
            "swarmActive": False,
            "swarmCount": 0,
            "ts": time.time() - 4.0,
        })
        run_statusline(base_payload(agent_state="working", pending=None, task_count=0), env)
        time.sleep(0.1)
        assert read_calls(log_path) == []

        # User hits Esc -> agy draws a single idle frame with NO Stop hook
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(read_calls(log_path)) < 2:
            time.sleep(0.04)
        calls = read_calls(log_path)
        assert len(calls) == 2, f"expected stop + mark-notification-read after grace: {calls}"
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]
        assert calls[0]["stdin"]["session_id"] == "conv-1", calls[0]
        assert calls[0]["stdin"].get("terminationReason") == "USER_CANCELED", calls[0]
        assert calls[0]["pid_env"] == my_pid, calls[0]
        assert "mark-notification-read" in calls[1]["args"], calls[1]

        # stop-<surface>.json updated atomically to idle
        stop_doc = json.load(open(os.path.join(cache_dir, "stop-surface_test-sl-1.json"), "r", encoding="utf-8"))
        assert stop_doc.get("phase") == "idle", stop_doc
        assert stop_doc.get("event") == "Stop", stop_doc
        assert stop_doc.get("terminationReason") == "STATUSLINE_IDLE_CANCEL", stop_doc

        # Subsequent idle redraws emit ZERO extra calls
        for _ in range(3):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        time.sleep(0.25)
        assert len(read_calls(log_path)) == 2, read_calls(log_path)

    # Case 2: Brand-new pane (no obs/state files yet) -> PreInvocation -> immediate Esc
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 1.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, calls
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]
        assert "mark-notification-read" in calls[1]["args"], calls[1]

    # Case 3: PostAsk resume (with bridge-clobber timestamp slightly newer than stop.ts) -> Esc
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
        t0 = time.time() - 2.0
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PostAsk",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": t0,
        })
        with open(os.path.join(cache_dir, "bridge-clobber-surface_test-sl-1.json"), "w", encoding="utf-8") as f:
            json.dump({"ts": t0 + 0.05, "source": "post-ask", "convId": "conv-1"}, f)
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 2, f"PostAsk with post-write clobber must still settle on Esc: {calls}"
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]

    # Case 4: Tool confirmation cancelled while stop-<surface>.json is working/PreInvocation ->
    # Branch 2 settles stop AND updates stop-<surface>.json so no duplicate cancel stop fires.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 5.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=True, task_count=0), env)
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 3, read_calls(log_path)
        for _ in range(3):
            run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        assert len(read_calls(log_path)) == 3, f"must not double-fire stop after confirm settle: {read_calls(log_path)}"


def test_esc_silent_cancel_aborts_on_resume_new_turn_or_normal_stop() -> None:
    # Case A: Transient idle blip -> agent resumes working before grace expires -> 0 calls
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.25"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 1.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        time.sleep(0.06)
        run_statusline(base_payload(agent_state="working", pending=None, task_count=0), env)
        time.sleep(0.35)
        assert read_calls(log_path) == [], f"transient idle blip must emit zero calls: {read_calls(log_path)}"
        stop_doc = json.load(open(os.path.join(cache_dir, "stop-surface_test-sl-1.json"), "r", encoding="utf-8"))
        assert stop_doc.get("phase") == "working", stop_doc

    # Case B: User presses Esc then immediately submits a new prompt (PreInvocation ts advances)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.25"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 2.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        time.sleep(0.06)
        # Newer PreInvocation lands before grace expires
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time(),
        })
        time.sleep(0.35)
        assert read_calls(log_path) == [], f"new PreInvocation must abort cancel settle: {read_calls(log_path)}"

    # Case C: Normal Stop hook arrives during grace -> zero duplicate stop
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.25"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 2.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        time.sleep(0.06)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "idle",
            "event": "Stop",
            "convId": "conv-1",
            "pendingAsks": {},
            "ts": time.time(),
        })
        time.sleep(0.35)
        assert read_calls(log_path) == [], f"normal Stop must abort cancel settle: {read_calls(log_path)}"

    # Case D: StopSuppressed (SwarmWait) lands during grace -> zero calls
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=False)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0.25"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 2.0,
        })
        run_statusline(base_payload(agent_state="idle", pending=None, task_count=0), env)
        time.sleep(0.06)
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "StopSuppressed",
            "convId": "conv-1",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": True,
            "ts": time.time(),
        })
        time.sleep(0.35)
        assert read_calls(log_path) == [], f"StopSuppressed must abort cancel settle: {read_calls(log_path)}"


def test_esc_silent_cancel_safety_guards() -> None:
    guard_cases = [
        ("StopSuppressed", {"phase": "working", "event": "StopSuppressed", "convId": "conv-1", "ts": time.time() - 10.0}, "idle", 0),
        ("StopWorking", {"phase": "working", "event": "Stop", "convId": "conv-1", "ts": time.time() - 10.0}, "idle", 0),
        ("SwarmActive", {"phase": "working", "event": "PreInvocation", "convId": "conv-1", "swarmActive": True, "ts": time.time() - 10.0}, "idle", 0),
        ("ActiveWorkers", {"phase": "working", "event": "PreInvocation", "convId": "conv-1", "activeWorkers": {"w-1": time.time()}, "ts": time.time() - 10.0}, "idle", 0),
        ("PendingAsk", {"phase": "working", "event": "PreInvocation", "convId": "conv-1", "pendingAsks": {"a-1": {"ts": time.time()}}, "ts": time.time() - 10.0}, "idle", 0),
        ("ConvMismatch", {"phase": "working", "event": "PreInvocation", "convId": "conv-other", "ts": time.time() - 10.0}, "idle", 0),
        ("UnknownAgentState", {"phase": "working", "event": "PreInvocation", "convId": "conv-1", "ts": time.time() - 10.0}, "compacting", 0),
        ("BgTasksActive", {"phase": "working", "event": "PreInvocation", "convId": "conv-1", "ts": time.time() - 10.0}, "idle", 1),
    ]
    for name, stop_doc, state_str, tasks in guard_cases:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            my_pid = str(os.getpid())
            env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
            env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "0"
            write_stop_state(cache_dir, "surface:test-sl-1", stop_doc)
            run_statusline(base_payload(agent_state=state_str, pending=None, task_count=tasks), env)
            assert read_calls(log_path) == [], f"guard {name} must emit 0 calls: {read_calls(log_path)}"

    # Esc followed immediately by /new (conv switch during grace) retires old conv via Branch 0
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        my_pid = str(os.getpid())
        env, log_path, cache_dir = make_env(tmp, owner_pid=my_pid, sync_dispatch=True)
        env["AGY_STATUSLINE_IDLE_SETTLE_SECS"] = "30"
        write_stop_state(cache_dir, "surface:test-sl-1", {
            "phase": "working",
            "event": "PreInvocation",
            "convId": "conv-old",
            "pendingAsks": {},
            "activeWorkers": {},
            "swarmActive": False,
            "ts": time.time() - 2.0,
        })
        run_statusline(base_payload(session_id="conv-old", agent_state="idle", pending=None, task_count=0), env)
        assert read_calls(log_path) == []

        run_statusline(base_payload(session_id="conv-new", agent_state="idle", pending=None, task_count=0), env)
        calls = read_calls(log_path)
        assert len(calls) == 1, calls
        assert calls[0]["args"][-2:] == ["antigravity", "stop"], calls[0]
        assert calls[0]["stdin"]["session_id"] == "conv-old", calls[0]
        stop_doc = json.load(open(os.path.join(cache_dir, "stop-surface_test-sl-1.json"), "r", encoding="utf-8"))
        assert stop_doc.get("phase") == "idle", stop_doc


def main() -> None:
    tests = [
        test_steady_state_no_io,
        test_edge_triggered_raise_dedupe_and_clear,
        test_deferred_resume_when_agent_state_lags,
        test_cancel_with_stop_does_not_emit_prompt_submit,
        test_respects_pending_asks_both_ways,
        test_conversation_switch_retires_old_and_handles_new,
        test_malformed_json_does_not_clear_pending,
        test_opt_outs_and_title_mode_have_no_side_effects,
        test_detached_async_worker_mode,
        test_cmux_failure_does_not_break_rendering,
        test_render_never_blocks_when_dispatch_lock_held,
        test_fail_closed_pid_never_enqueues_hooks,
        test_running_to_idle_race_uses_freshest_obs,
        test_failed_clear_rpc_retries_cleanly,
        test_delayed_raise_aborted_on_stop_and_session_end,
        test_idle_cancel_without_stop_settles_after_grace,
        test_bridge_clobber_triggers_reraise,
        test_conv_switch_retains_failed_stop_and_never_substitutes_dead_pid,
        test_fast_clear_edge_while_raise_inflight_still_reconciles,
        test_background_task_and_tool_use_stay_working_after_confirm_clear,
        test_bg_task_heals_stopped_cmux_session_and_dedupes,
        test_bg_task_already_working_or_ruby_in_cmux_emits_zero_calls,
        test_bg_task_silent_cancel_settles_to_stop_after_grace,
        test_bg_task_normal_wakeup_and_bridge_stop_skip_duplicate_calls,
        test_bg_task_respects_ruby_priority_and_conv_switch,
        test_bg_task_duplicate_stop_race_caught_by_bg_recheck,
        test_dropped_stop_self_heal_and_guards,
        test_esc_silent_cancel_settles_working_turn_after_grace,
        test_esc_silent_cancel_aborts_on_resume_new_turn_or_normal_stop,
        test_esc_silent_cancel_safety_guards,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(f"\nAll {len(tests)}/{len(tests)} statusline Option A tests passed.")


if __name__ == "__main__":
    main()
