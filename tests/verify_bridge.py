#!/usr/bin/env python3
"""Comprehensive regression tests for single-writer agy-cmux-bridge.py."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "sidebars", "agy-cmux-bridge.py"))


def make_env(tmpdir: str, fail_cmd: str = "", owner_pid: str | None = None) -> tuple[dict, str]:
    log_path = os.path.join(tmpdir, "cmux-calls.jsonl")
    mock_bin = os.path.join(tmpdir, "mock-cmux")
    sock_path = os.path.join(tmpdir, "mock.sock")
    open(sock_path, "w").close()

    with open(mock_bin, "w", encoding="utf-8") as f:
        f.write(f"""#!/bin/sh
cat >/dev/null 2>&1 || true
printf '%s\\t%s\\n' "${{CMUX_ANTIGRAVITY_PID:-}}" "$*" >> {log_path!r}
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
        "CMUX_SURFACE_ID": "surface:test-1",
        "CMUX_WORKSPACE_ID": "ws:test-1",
        "AGY_CMUX_BRIDGE_CACHE_DIR": os.path.join(tmpdir, "cache"),
        "AGY_CMUX_HOOK_SESSIONS_PATH": os.path.join(tmpdir, "hook-sessions.json"),
        "CMUX_ANTIGRAVITY_HOOKS_DISABLED": "1",
        "MOCK_FAIL_CMD": fail_cmd,
    })
    if owner_pid is not None:
        env["AGY_CMUX_OWNER_PID"] = owner_pid
    else:
        env.pop("AGY_CMUX_OWNER_PID", None)
    env.pop("CMUX_ANTIGRAVITY_PID", None)
    env.pop("AGY_CMUX_BRIDGE_DISABLED", None)
    return env, log_path


def run_bridge(mode: str, payload: dict, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, BRIDGE, mode],
        input=json.dumps(payload),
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
            pid_part, _, args_part = line.partition("\t")
            out.append({"pid_env": pid_part, "args": args_part.strip().split()})
    return out


def test_stop_suppressed_then_pre_ask():
    """Intermediate yield Stop (`fullyIdle: false`) emits ZERO calls; pre-ask emits Ruby notification."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": False,
            "cwd": "/tmp",
        }, env)
        res = run_bridge("pre-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question", "args": {"questions": [{"question": "Deploy?"}]}},
        }, env)
        assert json.loads(res.stdout) == {"decision": "allow"}
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity notification",
        ], f"Unexpected command sequence: {cmds}"


def test_post_ask_error_vs_success():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "error": "user cancelled",
            "toolCall": {"id": "t1", "name": "ask_question"},
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["mark-notification-read --workspace ws:test-1 --surface surface:test-1"], cmds

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question"},
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
            "hooks enqueue antigravity prompt-submit",
        ], cmds


def test_concurrent_asks_correlate_by_tool_call_id():
    """A asks -> B asks -> A answers must preserve B's pending ask (no mark-read / no prompt-submit)."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("pre-ask", {
            "conversationId": "child-A",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "cwd": "/tmp",
            "toolCall": {"id": "tc-A", "name": "ask_question", "args": {"questions": [{"question": "Q A?"}]}},
        }, env)
        run_bridge("pre-ask", {
            "conversationId": "child-B",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "cwd": "/tmp",
            "toolCall": {"id": "tc-B", "name": "ask_question", "args": {"questions": [{"question": "Q B?"}]}},
        }, env)
        # Root doing a step or stopping must NOT clear child B's pending ask
        run_bridge("pre-invocation", {"conversationId": "root-1", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        run_bridge("stop", {
            "conversationId": "root-1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": False,
            "cwd": "/tmp",
        }, env)
        # Answering A while B is still open MUST NOT emit mark-notification-read or prompt-submit
        run_bridge("post-ask", {
            "conversationId": "child-A",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "cwd": "/tmp",
            "toolCall": {"id": "tc-A", "name": "ask_question"},
        }, env)
        cmds_mid = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds_mid == [
            "hooks enqueue antigravity notification",
            "hooks enqueue antigravity notification",
        ], f"Answering A clobbered B: {cmds_mid}"

        # Answering B clears the last pending ask -> NOW mark-read + prompt-submit fire
        run_bridge("post-ask", {
            "conversationId": "child-B",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "cwd": "/tmp",
            "toolCall": {"id": "tc-B", "name": "ask_question"},
        }, env)
        cmds_end = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds_end == [
            "hooks enqueue antigravity notification",
            "hooks enqueue antigravity notification",
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
            "hooks enqueue antigravity prompt-submit",
        ], f"Expected clean completion after B answered: {cmds_end}"


def test_pre_ask_then_stop_user_canceled_clears_unread():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("pre-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question"},
        }, env)
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "USER_CANCELED",
            "cwd": "/tmp",
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity notification",
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
            "hooks enqueue antigravity stop",
        ], cmds


def test_subagent_ignored_for_title_and_stop():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("pre-invocation", {
            "conversationId": "child-1",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "lastUserInput": "Subagent task should never overwrite parent title",
        }, env)
        run_bridge("stop", {
            "conversationId": "child-1",
            "parentConversationId": "root-1",
            "rootConversationId": "root-1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        }, env)
        assert read_calls(log_path) == [], "Subagent should not emit rename-tab, prompt-submit, or stop"


def test_stop_allowlist():
    settle_reasons = [
        "", "UNSPECIFIED", "USER_CANCELED", "ERROR",
        "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED",
        "TERMINAL_STEP_TYPE", "HALTED_STEP", "UNKNOWN_REASON",
    ]
    suppress_reasons = [
        "NO_TOOL_CALL", "EARLY_CONTINUE", "CHAINED", "INJECTED_RESPONSE",
        "TERMINAL_CUSTOM_HOOK",
    ]

    # Non-allowlisted reasons ALWAYS forward stop to cmux even if fullyIdle=False
    for reason in settle_reasons:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            env, log_path = make_env(td)
            run_bridge("stop", {"conversationId": "c1", "terminationReason": reason, "fullyIdle": False, "cwd": "/tmp"}, env)
            cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
            assert cmds == ["hooks enqueue antigravity stop"], f"Expected settle stop for {reason!r}, got {cmds}"

    # Error on TERMINAL_CUSTOM_HOOK settles to idle even with fullyIdle=False
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {"conversationId": "c1", "terminationReason": "TERMINAL_CUSTOM_HOOK", "fullyIdle": False, "error": "hook failed", "cwd": "/tmp"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity stop"], f"Expected settle stop on error, got {cmds}"

    # Omitted fullyIdle forwards stop even for NO_TOOL_CALL
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {"conversationId": "c1", "terminationReason": "NO_TOOL_CALL", "cwd": "/tmp"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity stop"], "Omitted fullyIdle should settle normally"

    # Explicit fullyIdle: False on allowlisted reasons is SUPPRESSED (zero cmux calls!)
    for reason in suppress_reasons:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            env, log_path = make_env(td, owner_pid=str(os.getpid()))
            run_bridge("stop", {"conversationId": "c1", "terminationReason": reason, "fullyIdle": False, "cwd": "/tmp"}, env)
            assert read_calls(log_path) == [], f"Expected full suppression for {reason!r}, got {read_calls(log_path)}"

    # fullyIdle: True always forwards stop even on NO_TOOL_CALL
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {"conversationId": "c1", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "cwd": "/tmp"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity stop"], cmds


def test_failed_rename_retries_and_invocation_num_skips_redundancy():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env_fail, log_path = make_env(td, fail_cmd="rename-tab")
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "lastUserInput": "Fix auth race condition",
        }, env_fail)
        renames = [c for c in read_calls(log_path) if "rename-tab" in c["args"]]
        assert len(renames) == 1

        # Next attempt succeeds because failure was NOT cached
        env_ok = env_fail.copy()
        env_ok["MOCK_FAIL_CMD"] = ""
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "lastUserInput": "Fix auth race condition",
        }, env_ok)
        renames = [c for c in read_calls(log_path) if "rename-tab" in c["args"]]
        assert len(renames) == 2

        # Inner tool-loop invocation (invocationNum: 2) does not re-call rename-tab
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "invocationNum": 2,
            "lastUserInput": "Fix auth race condition",
        }, env_ok)
        renames = [c for c in read_calls(log_path) if "rename-tab" in c["args"]]
        assert len(renames) == 2


def test_malformed_and_session_end_ownership():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("pre-ask", {}, env)
        run_bridge("post-ask", {}, env)
        assert read_calls(log_path) == []

        run_bridge("pre-invocation", {"conversationId": "conv-B", "lastUserInput": "Active session B"}, env)
        calls_before = len(read_calls(log_path))
        # Stale conv-A session-end must NOT clear conv-B's title or end conv-B
        run_bridge("session-end", {"conversationId": "conv-A"}, env)
        assert len(read_calls(log_path)) == calls_before

        # Owning conv-B session-end forwards session-end AND clears tab name
        run_bridge("session-end", {"conversationId": "conv-B"}, env)
        calls = read_calls(log_path)[calls_before:]
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert len(cmds) == 2, cmds
        assert cmds[0] == "hooks enqueue antigravity session-end", cmds
        assert "clear_name" in calls[1]["args"], calls


def test_pid_healer_fails_closed_without_verified_agy_pid():
    """Without a verified live `agy` ancestor PID, healer MUST NOT emit session-start (prevents python3-PID loop)."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td, owner_pid="none")
        env["CMUX_SURFACE_ID"] = "3D7B7F0A-E212-4A50-A298-A2579251A737"
        with open(env["AGY_CMUX_HOOK_SESSIONS_PATH"], "w", encoding="utf-8") as f:
            json.dump({"sessions": {"conv-dead": {"pid": 99999999, "agentLifecycle": "running"}}}, f)

        run_bridge("pre-invocation", {"conversationId": "conv-dead", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity prompt-submit"], f"Healer must fail closed (no session-start): {cmds}"


def test_dead_pid_resumed_session_heals_and_debounces():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        my_pid = os.getpid()
        other_live_pid = os.getppid() if os.getppid() > 1 and os.getppid() != my_pid else my_pid
        env, log_path = make_env(td, owner_pid=str(my_pid))
        env["CMUX_SURFACE_ID"] = "3D7B7F0A-E212-4A50-A298-A2579251A737"
        sessions_path = env["AGY_CMUX_HOOK_SESSIONS_PATH"]
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({
                "sessions": {
                    "conv-dead": {
                        "pid": 99999999,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-reused": {
                        "pid": other_live_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-alive": {
                        "pid": my_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-moved": {
                        "pid": my_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "11111111-1111-1111-1111-111111111111",
                    },
                    "conv-ended": {
                        "pid": my_pid,
                        "agentLifecycle": "ended",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                }
            }, f)

        # 1. Dead PID -> emits session-start + prompt-submit with CMUX_ANTIGRAVITY_PID=my_pid
        run_bridge("pre-invocation", {"conversationId": "conv-dead", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        calls = read_calls(log_path)
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds
        assert all(c["pid_env"] == str(my_pid) for c in calls), calls

        # Immediate repeat within 5s cooldown does NOT spam session-start again (only normal prompt-submit)
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({"sessions": {"conv-dead": {"pid": 88888888, "agentLifecycle": "running"}}}, f)
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-dead", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == ["hooks enqueue antigravity prompt-submit"], cmds

        # Restore sessions file for remaining cases
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({
                "sessions": {
                    "conv-reused": {
                        "pid": other_live_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-alive": {
                        "pid": my_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-moved": {
                        "pid": my_pid,
                        "agentLifecycle": "running",
                        "surfaceId": "11111111-1111-1111-1111-111111111111",
                    },
                    "conv-ended": {
                        "pid": my_pid,
                        "agentLifecycle": "ended",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                }
            }, f)

        # 2. Live matching owner PID + same surface + running -> NO session-start
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-alive", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == ["hooks enqueue antigravity prompt-submit"], cmds

        # 3. Live PID mismatch (e.g. OS PID reuse by another live process) -> heals!
        if other_live_pid != my_pid:
            base_n = len(read_calls(log_path))
            run_bridge("pre-invocation", {"conversationId": "conv-reused", "cwd": "/tmp", "lastUserInput": "/help"}, env)
            cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
            assert cmds == [
                "hooks enqueue antigravity session-start",
                "hooks enqueue antigravity prompt-submit",
            ], cmds

        # 4. Live PID + moved surface -> emits session-start + prompt-submit
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-moved", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # 5. Live PID + ended lifecycle -> emits session-start + prompt-submit
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-ended", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # 6. Subagent with dead PID -> ignored (0 calls)
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {
            "conversationId": "conv-dead",
            "parentConversationId": "root-1",
            "cwd": "/tmp",
            "lastUserInput": "/help",
        }, env)
        assert len(read_calls(log_path)) == base_n


def test_dead_pid_heal_retries_after_failure():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env_fail, log_path = make_env(td, fail_cmd="session-start", owner_pid=str(os.getpid()))
        sessions_path = env_fail["AGY_CMUX_HOOK_SESSIONS_PATH"]
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({"sessions": {"conv-retry": {"pid": 99999999, "agentLifecycle": "running"}}}, f)

        # First attempt fails session-start -> must NOT emit prompt-submit or latch cooldown
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_fail)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity session-start"], cmds

        # Failing prompt-submit also must NOT latch cooldown
        env_fail2 = env_fail.copy()
        env_fail2["MOCK_FAIL_CMD"] = "prompt-submit"
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_fail2)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # Third attempt succeeds -> emits session-start + prompt-submit and latches cooldown
        env_ok = env_fail.copy()
        env_ok["MOCK_FAIL_CMD"] = ""
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_ok)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # Immediate fourth attempt is debounced (no duplicate session-start; only prompt-submit)
        base_n = len(read_calls(log_path))
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_ok)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)[base_n:]]
        assert cmds == ["hooks enqueue antigravity prompt-submit"], cmds


def test_post_ask_and_stop_preserve_active_statusline_confirm():
    """Active statusline tool confirmation hands off cleanly on post-ask and suppresses Stop."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        my_pid = os.getpid()
        env, log_path = make_env(td, owner_pid=str(my_pid))
        cache_dir = env["AGY_CMUX_BRIDGE_CACHE_DIR"]
        os.makedirs(cache_dir, exist_ok=True)
        now = time.time()

        # Case 1: Unapplied confirmation waiting behind an open ask_question -> post-ask promotes it to cmux.
        with open(os.path.join(cache_dir, "statusline-obs-surface_test-1.json"), "w", encoding="utf-8") as f:
            json.dump({"pending": True, "convId": "c1", "ownerPid": my_pid, "obsTs": now}, f)

        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question"},
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity notification"], cmds
        assert not os.path.exists(os.path.join(cache_dir, "bridge-clobber-surface_test-1.json"))

        # Case 2: Already applied confirmation -> post-ask preserves Ruby with 0 extra cmux calls
        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t2", "name": "ask_question"},
        }, env)
        assert len(read_calls(log_path)) == 1

        # Case 3: Stop while applied confirmation is still open -> SUPPRESSED (0 extra calls, Ruby untouched!)
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": False,
            "cwd": "/tmp",
        }, env)
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "cwd": "/tmp",
        }, env)
        assert len(read_calls(log_path)) == 1
        assert not os.path.exists(os.path.join(cache_dir, "bridge-clobber-surface_test-1.json"))

        # Case 4: Dead-PID stale obs is REJECTED (new session proceeds normally)
        with open(os.path.join(cache_dir, "statusline-obs-surface_test-1.json"), "w", encoding="utf-8") as f:
            json.dump({"pending": True, "convId": "c1", "ownerPid": 99999999, "obsTs": now}, f)
        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t3", "name": "ask_question"},
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds[1:] == [
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
            "hooks enqueue antigravity prompt-submit",
        ], cmds


def test_stop_retry_and_delivery_failed_marker():
    """Critical cmux_stop retries transient failures and marks stopDeliveryFailed if all fail."""
    # Case 1: Transient failure on first attempt succeeds on retry -> no stopDeliveryFailed.
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        env["AGY_CMUX_RETRY_DELAY_SECS"] = "0"
        flag_file = os.path.join(td, "fail-once.flag")
        open(flag_file, "w").close()
        flaky_bin = os.path.join(td, "flaky-cmux")
        with open(flaky_bin, "w", encoding="utf-8") as f:
            f.write(f"""#!/bin/sh
cat >/dev/null 2>&1 || true
printf '%s\\t%s\\n' "${{CMUX_ANTIGRAVITY_PID:-}}" "$*" >> {log_path!r}
if [ -f {flag_file!r} ]; then
  rm -f {flag_file!r}
  echo "transient busy" >&2
  exit 1
fi
exit 0
""")
        os.chmod(flaky_bin, os.stat(flaky_bin).st_mode | stat.S_IXUSR)
        env["CMUX_BUNDLED_CLI_PATH"] = flaky_bin

        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "cwd": "/tmp",
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity stop",
            "hooks enqueue antigravity stop",
        ], cmds
        stop_file = os.path.join(env["AGY_CMUX_BRIDGE_CACHE_DIR"], "stop-surface_test-1.json")
        state = json.load(open(stop_file, "r", encoding="utf-8"))
        assert state["phase"] == "idle"
        assert not state.get("stopDeliveryFailed"), state

    # Case 2: All 3 attempts fail -> marks stopDeliveryFailed and logs rc=1 in trace;
    # next pre-invocation clears stopDeliveryFailed cleanly.
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td, fail_cmd="stop")
        env["AGY_CMUX_RETRY_DELAY_SECS"] = "0"
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "cwd": "/tmp",
        }, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity stop",
            "hooks enqueue antigravity stop",
            "hooks enqueue antigravity stop",
        ], cmds
        stop_file = os.path.join(env["AGY_CMUX_BRIDGE_CACHE_DIR"], "stop-surface_test-1.json")
        state = json.load(open(stop_file, "r", encoding="utf-8"))
        assert state.get("stopDeliveryFailed") is True, state
        trace_file = os.path.join(env["AGY_CMUX_BRIDGE_CACHE_DIR"], "trace.jsonl")
        rec = json.loads(open(trace_file, "r", encoding="utf-8").read().strip().splitlines()[-1])
        assert rec["actions"] == ["cmux_stop:err(rc=1)"], rec

        env_ok = env.copy()
        env_ok["MOCK_FAIL_CMD"] = ""
        run_bridge("pre-invocation", {"conversationId": "c1", "cwd": "/tmp", "lastUserInput": "/help"}, env_ok)
        state2 = json.load(open(stop_file, "r", encoding="utf-8"))
        assert state2["phase"] == "working"
        assert not state2.get("stopDeliveryFailed"), state2


def test_compact_payload_and_fallback_phantom_cleanup():
    """Bridge strips huge lastUserInput blobs, normalizes session_id, and clears stuck surface fallback ghosts."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, _ = make_env(td)
        env["AGY_CMUX_RETRY_DELAY_SECS"] = "0"
        capture_path = os.path.join(td, "capture.jsonl")
        cap_bin = os.path.join(td, "cap-cmux")
        with open(cap_bin, "w", encoding="utf-8") as f:
            f.write(f"""#!/usr/bin/env python3
import json, os, sys
raw = sys.stdin.read()
with open({capture_path!r}, "a", encoding="utf-8") as out:
    out.write(json.dumps({{"args": sys.argv[1:], "stdin": raw, "pid": os.environ.get("CMUX_ANTIGRAVITY_PID", "")}}) + "\\n")
""")
        os.chmod(cap_bin, os.stat(cap_bin).st_mode | stat.S_IXUSR)
        env["CMUX_BUNDLED_CLI_PATH"] = cap_bin

        huge_prompt = "X" * 32000
        run_bridge("pre-invocation", {
            "conversationId": "c-big",
            "cwd": "/tmp/proj",
            "invocationNum": 0,
            "lastUserInput": huge_prompt,
            "transcriptPath": "/tmp/t.jsonl",
        }, env)

        # Case 1: No stuck surface fallback -> Stop emits ONLY the real session stop (no huge blob).
        run_bridge("stop", {
            "conversationId": "c-big",
            "cwd": "/tmp/proj",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "lastUserInput": huge_prompt,
            "transcriptPath": "/tmp/t.jsonl",
        }, env)

        recs = [json.loads(l) for l in open(capture_path, "r", encoding="utf-8") if l.strip()]
        enq = [r for r in recs if "enqueue" in r["args"]]
        assert len(enq) == 2, enq
        for r in enq:
            assert len(r["stdin"]) < 1024, f"payload not compacted: {len(r['stdin'])} bytes"
            body = json.loads(r["stdin"])
            assert "lastUserInput" not in body, body
            assert body["session_id"] == "c-big", body
            assert body["conversationId"] == "c-big", body
            assert body["transcriptPath"] == "/tmp/t.jsonl", body

        # Case 2: Stuck surface-keyed phantom in hook-sessions.json -> Stop emits real stop + session-less cleanup stop.
        sessions_path = os.path.join(td, "hook-sessions.json")
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({
                "sessions": {
                    "surface:test-1": {
                        "sessionId": "surface:test-1",
                        "surfaceId": "surface:test-1",
                        "hookEventName": "UserPromptSubmit",
                        "agentLifecycle": "running",
                        "runtimeStatus": "running",
                    },
                },
            }, f)
        env["AGY_CMUX_HOOK_SESSIONS_PATH"] = sessions_path

        open(capture_path, "w", encoding="utf-8").close()
        run_bridge("stop", {
            "conversationId": "c-big",
            "cwd": "/tmp/proj",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        }, env)
        recs2 = [json.loads(l) for l in open(capture_path, "r", encoding="utf-8") if l.strip()]
        enq2 = [r for r in recs2 if "enqueue" in r["args"]]
        assert len(enq2) == 2, enq2
        body_real = json.loads(enq2[0]["stdin"])
        body_ghost = json.loads(enq2[1]["stdin"])
        assert body_real["session_id"] == "c-big", body_real
        assert "session_id" not in body_ghost and "conversationId" not in body_ghost, body_ghost
        assert body_ghost["hookEventName"] == "Stop", body_ghost


def test_shell_reclaim_dead_vs_live_agy():
    """shell-reclaim is a no-op while agy is alive, and ends session + clears locked title + unread once agy exits."""
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        live_pid = str(os.getpid())
        env, log_path = make_env(td, owner_pid=live_pid)

        # 1. Start and finish a turn (leaves phase="idle", unread=True, locked rename-tab, ownerPid=live_pid).
        run_bridge("pre-invocation", {
            "conversationId": "c-reclaim",
            "cwd": "/tmp/kanso",
            "invocationNum": 0,
            "lastUserInput": "i ran cap:sync again",
        }, env)
        run_bridge("stop", {
            "conversationId": "c-reclaim",
            "cwd": "/tmp/kanso",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        }, env)
        stop_file = os.path.join(env["AGY_CMUX_BRIDGE_CACHE_DIR"], "stop-surface_test-1.json")
        state_before = json.loads(open(stop_file, "r", encoding="utf-8").read())
        assert state_before["phase"] == "idle", state_before
        assert state_before["ownerPid"] == int(live_pid), state_before

        # Also plant a stale pending statusline confirmation with a dead PID.
        obs_file = os.path.join(env["AGY_CMUX_BRIDGE_CACHE_DIR"], "statusline-obs-surface_test-1.json")
        with open(obs_file, "w", encoding="utf-8") as f:
            json.dump({"pending": True, "convId": "c-reclaim", "ownerPid": 99999999, "obsTs": time.time()}, f)

        # 2. While owner agy is alive (e.g. Ctrl+Z suspended), shell-reclaim MUST be a pure no-op.
        open(log_path, "w").close()
        res_live = run_bridge("shell-reclaim", {}, env)
        assert res_live.stdout == "", repr(res_live.stdout)
        assert read_calls(log_path) == [], f"Reclaimed while live: {read_calls(log_path)}"
        assert json.loads(open(stop_file, "r", encoding="utf-8").read())["phase"] == "idle"

        # 3. Once agy exited without SessionEnd (no live owner PID), shell-reclaim ends session,
        #    clears locked rename-tab title, marks surface read, and clears stale confirm obs.
        env_dead = dict(env)
        env_dead["AGY_CMUX_OWNER_PID"] = "none"
        open(log_path, "w").close()
        res_dead = run_bridge("shell-reclaim", {}, env_dead)
        assert res_dead.stdout == "", repr(res_dead.stdout)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity session-end",
            "tab-action --action clear_name --surface surface:test-1 --workspace ws:test-1",
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
        ], cmds
        state_after = json.loads(open(stop_file, "r", encoding="utf-8").read())
        assert state_after["phase"] == "ended", state_after
        assert "ownerPid" not in state_after, state_after
        assert json.loads(open(obs_file, "r", encoding="utf-8").read())["pending"] is False

        # 4. Subsequent shell-reclaim calls are zero-call no-ops.
        open(log_path, "w").close()
        run_bridge("shell-reclaim", {}, env_dead)
        assert read_calls(log_path) == []


if __name__ == "__main__":
    for fn in [
        test_stop_suppressed_then_pre_ask,
        test_post_ask_error_vs_success,
        test_concurrent_asks_correlate_by_tool_call_id,
        test_pre_ask_then_stop_user_canceled_clears_unread,
        test_subagent_ignored_for_title_and_stop,
        test_stop_allowlist,
        test_failed_rename_retries_and_invocation_num_skips_redundancy,
        test_malformed_and_session_end_ownership,
        test_pid_healer_fails_closed_without_verified_agy_pid,
        test_dead_pid_resumed_session_heals_and_debounces,
        test_dead_pid_heal_retries_after_failure,
        test_post_ask_and_stop_preserve_active_statusline_confirm,
        test_stop_retry_and_delivery_failed_marker,
        test_compact_payload_and_fallback_phantom_cleanup,
        test_shell_reclaim_dead_vs_live_agy,
    ]:
        fn()
        print(f"PASS: {fn.__name__}")
    print("ALL BRIDGE TESTS PASSED")
