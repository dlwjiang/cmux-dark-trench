#!/usr/bin/env python3
"""Comprehensive regression tests for agy-cmux-bridge.py."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "sidebars", "agy-cmux-bridge.py"))


def make_env(tmpdir: str, fail_cmd: str = "") -> tuple[dict, str]:
    log_path = os.path.join(tmpdir, "cmux-calls.jsonl")
    mock_bin = os.path.join(tmpdir, "mock-cmux")
    sock_path = os.path.join(tmpdir, "mock.sock")
    open(sock_path, "w").close()

    with open(mock_bin, "w", encoding="utf-8") as f:
        f.write(f"""#!/bin/sh
cat >/dev/null 2>&1 || true
echo "$*" >> {log_path!r}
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
        "MOCK_FAIL_CMD": fail_cmd,
    })
    env.pop("CMUX_ANTIGRAVITY_HOOKS_DISABLED", None)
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
    with open(log_path, "r", encoding="utf-8") as f:
        return [{"args": line.strip().split()} for line in f if line.strip()]


def test_stop_reassert_cancelled_by_pre_ask():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {
            "conversationId": "c1",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": False,
            "cwd": "/tmp",
        }, env)
        time.sleep(0.08)
        res = run_bridge("pre-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question", "args": {"questions": [{"question": "Deploy?"}]}},
        }, env)
        assert json.loads(res.stdout) == {"decision": "allow"}
        time.sleep(0.45)
        calls = read_calls(log_path)
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert cmds == [
            "hooks enqueue antigravity prompt-submit",
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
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
        calls = read_calls(log_path)
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert cmds == ["mark-notification-read --workspace ws:test-1 --surface surface:test-1"], cmds

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("post-ask", {
            "conversationId": "c1",
            "cwd": "/tmp",
            "toolCall": {"id": "t1", "name": "ask_question"},
        }, env)
        calls = read_calls(log_path)
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert cmds == [
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
            "hooks enqueue antigravity prompt-submit",
        ], cmds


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
        calls = read_calls(log_path)
        cmds = [" ".join(c["args"][2:]) for c in calls]
        assert cmds == [
            "hooks enqueue antigravity notification",
            "mark-notification-read --workspace ws:test-1 --surface surface:test-1",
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
            "fullyIdle": False,
        }, env)
        time.sleep(0.05)
        assert read_calls(log_path) == [], "Subagent should not emit rename-tab or keep_working"


def test_stop_allowlist():
    skip_reasons = [
        "", "UNSPECIFIED", "USER_CANCELED", "ERROR", "TERMINAL_CUSTOM_HOOK",
        "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED",
        "TERMINAL_STEP_TYPE", "HALTED_STEP", "UNKNOWN_REASON",
    ]
    keep_reasons = ["NO_TOOL_CALL", "EARLY_CONTINUE", "CHAINED", "INJECTED_RESPONSE"]

    for reason in skip_reasons:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            env, log_path = make_env(td)
            run_bridge("stop", {"conversationId": "c1", "terminationReason": reason, "cwd": "/tmp"}, env)
            assert read_calls(log_path) == [], f"Expected skip for {reason!r}"

    for reason in keep_reasons:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            env, log_path = make_env(td)
            run_bridge("stop", {"conversationId": "c1", "terminationReason": reason, "cwd": "/tmp"}, env)
            calls = read_calls(log_path)
            assert len(calls) >= 2 and "prompt-submit" in calls[0]["args"], f"Expected keep_working for {reason!r}"

    # fullyIdle: True always skips even on NO_TOOL_CALL
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("stop", {"conversationId": "c1", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True, "cwd": "/tmp"}, env)
        assert read_calls(log_path) == []


def test_failed_rename_retries_and_invocation_num_skips_redundancy():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env_fail, log_path = make_env(td, fail_cmd="rename-tab")
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "lastUserInput": "Fix auth race condition",
        }, env_fail)
        assert len(read_calls(log_path)) == 1

        # Next attempt succeeds because failure was NOT cached
        env_ok = env_fail.copy()
        env_ok["MOCK_FAIL_CMD"] = ""
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "lastUserInput": "Fix auth race condition",
        }, env_ok)
        assert len(read_calls(log_path)) == 2

        # Inner tool-loop invocation (invocationNum: 2) does not re-call rename-tab
        run_bridge("pre-invocation", {
            "conversationId": "c1",
            "invocationNum": 2,
            "lastUserInput": "Fix auth race condition",
        }, env_ok)
        assert len(read_calls(log_path)) == 2


def test_malformed_and_session_end_ownership():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        run_bridge("pre-ask", {}, env)
        run_bridge("post-ask", {}, env)
        assert read_calls(log_path) == []

        run_bridge("pre-invocation", {"conversationId": "conv-B", "lastUserInput": "Active session B"}, env)
        calls_before = len(read_calls(log_path))
        # Stale conv-A session-end must NOT clear conv-B's title
        run_bridge("session-end", {"conversationId": "conv-A"}, env)
        assert len(read_calls(log_path)) == calls_before

        # Owning conv-B session-end DOES clear tab name and title cache
        run_bridge("session-end", {"conversationId": "conv-B"}, env)
        calls = read_calls(log_path)
        assert len(calls) == calls_before + 1
        assert "clear_name" in calls[-1]["args"]


def test_dead_pid_resumed_session_heals_and_debounces():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env, log_path = make_env(td)
        env["CMUX_SURFACE_ID"] = "3D7B7F0A-E212-4A50-A298-A2579251A737"
        sessions_path = env["AGY_CMUX_HOOK_SESSIONS_PATH"]
        # Use a guaranteed-dead PID (99999999)
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({
                "sessions": {
                    "conv-dead": {
                        "pid": 99999999,
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-alive": {
                        "pid": os.getpid(),
                        "agentLifecycle": "running",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                    "conv-moved": {
                        "pid": os.getpid(),
                        "agentLifecycle": "running",
                        "surfaceId": "11111111-1111-1111-1111-111111111111",
                    },
                    "conv-ended": {
                        "pid": os.getpid(),
                        "agentLifecycle": "ended",
                        "surfaceId": "3D7B7F0A-E212-4A50-A298-A2579251A737",
                    },
                }
            }, f)

        # 1. Dead PID -> emits session-start + prompt-submit (even with no prompt / slash command)
        run_bridge("pre-invocation", {"conversationId": "conv-dead", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # Immediate repeat within 5s cooldown does NOT spam session-start again
        run_bridge("pre-invocation", {"conversationId": "conv-dead", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        assert len(read_calls(log_path)) == 2

        # 2. Live PID + same surface + running -> NO session-start
        run_bridge("pre-invocation", {"conversationId": "conv-alive", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        assert len(read_calls(log_path)) == 2

        # 3. Live PID + moved surface -> emits session-start + prompt-submit
        run_bridge("pre-invocation", {"conversationId": "conv-moved", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds[2:] == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # 4. Live PID + ended lifecycle -> emits session-start + prompt-submit
        run_bridge("pre-invocation", {"conversationId": "conv-ended", "cwd": "/tmp", "lastUserInput": "/help"}, env)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds[4:] == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds

        # 5. Subagent with dead PID -> ignored
        run_bridge("pre-invocation", {
            "conversationId": "conv-dead",
            "parentConversationId": "root-1",
            "cwd": "/tmp",
            "lastUserInput": "/help",
        }, env)
        assert len(read_calls(log_path)) == 6


def test_dead_pid_heal_retries_after_failure():
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        env_fail, log_path = make_env(td, fail_cmd="session-start")
        sessions_path = env_fail["AGY_CMUX_HOOK_SESSIONS_PATH"]
        with open(sessions_path, "w", encoding="utf-8") as f:
            json.dump({"sessions": {"conv-retry": {"pid": 99999999, "agentLifecycle": "running"}}}, f)

        # First attempt fails session-start -> must NOT emit prompt-submit or latch cooldown
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_fail)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == ["hooks enqueue antigravity session-start"], cmds

        # Second attempt succeeds -> emits session-start + prompt-submit
        env_ok = env_fail.copy()
        env_ok["MOCK_FAIL_CMD"] = ""
        run_bridge("pre-invocation", {"conversationId": "conv-retry", "cwd": "/tmp", "lastUserInput": "/help"}, env_ok)
        cmds = [" ".join(c["args"][2:]) for c in read_calls(log_path)]
        assert cmds == [
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity session-start",
            "hooks enqueue antigravity prompt-submit",
        ], cmds


if __name__ == "__main__":
    for fn in [
        test_stop_reassert_cancelled_by_pre_ask,
        test_post_ask_error_vs_success,
        test_pre_ask_then_stop_user_canceled_clears_unread,
        test_subagent_ignored_for_title_and_stop,
        test_stop_allowlist,
        test_failed_rename_retries_and_invocation_num_skips_redundancy,
        test_malformed_and_session_end_ownership,
        test_dead_pid_resumed_session_heals_and_debounces,
        test_dead_pid_heal_retries_after_failure,
    ]:
        fn()
        print(f"PASS: {fn.__name__}")
    print("ALL BRIDGE TESTS PASSED")
