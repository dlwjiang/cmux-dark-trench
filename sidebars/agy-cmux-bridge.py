#!/usr/bin/env python3
"""Antigravity CLI -> cmux bridge hook for the flight-strips sidebar.

Subcommands:
  pre-ask        PreToolUse (matcher: ask_question)
                 Marks the active agy surface as `needs_input` in cmux so
                 flight-strips turns the row Ruby Red (`approve`), and returns
                 {"decision": "allow"} so ask_question proceeds normally.
  post-ask       PostToolUse (matcher: ask_question)
                 Marks the ask notification read and transitions the surface
                 back to `working` once answered (unless the tool errored).
  pre-invocation PreInvocation
                 Invalidates any pending stop-reassert worker, heals stale
                 resumed-session PIDs in cmux (`agy -c` after a cmux restart),
                 and sets a descriptive cmux tab title from the user's prompt
                 (root conversations only; subagents are ignored).
  stop           Stop
                 When a root agy conversation yields a turn while background
                 tasks/subagents are still running (`fullyIdle` is not True),
                 keeps the cmux surface in `working` (amber `running`) instead
                 of flipping prematurely to green `ready`.
  session-end    SessionEnd (forward-compatible if agy adds SessionEnd)
                 Invalidates pending stop-reassert workers and clears the
                 pinned tab title when the owning session exits.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

# Only keep working when agy yielded a normal/continuation stop while
# background tasks/subagents are still running (`fullyIdle` is False/omitted).
# Terminal limits (MAX_INVOCATIONS, MAX_FORCED_INVOCATIONS,
# MAX_TOKEN_BUDGET_EXCEEDED, HALTED_STEP, TERMINAL_STEP_TYPE), errors,
# USER_CANCELED, TERMINAL_CUSTOM_HOOK, and UNSPECIFIED do not reassert.
STOP_CONTINUE_REASONS = {
    "NO_TOOL_CALL",
    "EARLY_CONTINUE",
    "CHAINED",
    "INJECTED_RESPONSE",
}

TRIVIAL_PROMPTS = {
    "hi", "hey", "hello", "yo", "sup", "test", "testing", "ping",
    "ok", "okay", "yes", "no", "y", "n", "sure", "thanks", "thx",
    "continue", "go", "go ahead", "proceed", "retry", "again",
}


def get_cache_dir() -> str:
    override = os.environ.get("AGY_CMUX_BRIDGE_CACHE_DIR", "").strip()
    base = override or os.path.expanduser("~/.cache/cmux-agy")
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        return base
    except Exception:
        return ""


def safe_surface_key(surface_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", surface_id.strip())


def title_state_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"titles-{safe_surface_key(surface_id)}.json")


def stop_state_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"stop-{safe_surface_key(surface_id)}.json")


def heal_state_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"heal-{safe_surface_key(surface_id)}.json")


def hook_sessions_path() -> str:
    override = os.environ.get("AGY_CMUX_HOOK_SESSIONS_PATH", "").strip()
    return override or os.path.expanduser("~/.cmuxterm/antigravity-hook-sessions.json")


def is_pid_alive(pid: object) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def surfaces_mismatch(recorded_surface: str, current_surface: str) -> bool:
    rec = recorded_surface.strip().lower()
    cur = current_surface.strip().lower()
    if not rec or not cur:
        return False
    # Only compare when both IDs use the same scheme (UUID vs short `surface:` ref).
    if rec.startswith("surface:") != cur.startswith("surface:"):
        return False
    return rec != cur


def ensure_live_cmux_session(conv_id: str, cwd: str, surface_id: str) -> bool:
    """Re-bind a resumed conversation whose recorded cmux PID is dead or stale.

    When `agy -c` resumes a conversation across a cmux restart (or in a new
    pane), Antigravity skips `SessionStart` and emits `PreInvocation` directly.
    cmux's `prompt-submit` hook does not rotate an existing session's dead PID,
    causing AgentChatSessionRegistry to keep forcing `state=ended`. Emitting
    `session-start` followed by `prompt-submit` rotates the dead PID into
    `priorProcessGenerations` and restores live `working` tracking.
    """
    if not conv_id:
        return False

    sessions_doc = read_json_file(hook_sessions_path())
    sessions = sessions_doc.get("sessions")
    if not isinstance(sessions, dict):
        return False

    entry = sessions.get(conv_id)
    if not isinstance(entry, dict):
        return False

    recorded_pid = entry.get("pid")
    recorded_lifecycle = str(entry.get("agentLifecycle") or "").strip().lower()
    recorded_surface = str(entry.get("surfaceId") or "").strip()

    pid_dead = not is_pid_alive(recorded_pid)
    lifecycle_ended = recorded_lifecycle == "ended"
    surface_moved = surfaces_mismatch(recorded_surface, surface_id)
    if not (pid_dead or lifecycle_ended or surface_moved):
        return False

    heal_key = f"{conv_id}|{recorded_pid}|{recorded_surface}|{surface_id}"
    now = time.time()
    prev_heal = read_json_file(heal_state_path(surface_id))
    if (
        prev_heal.get("key") == heal_key
        and isinstance(prev_heal.get("ts"), (int, float))
        and (now - float(prev_heal["ts"])) < 5.0
    ):
        return False

    start_payload = {
        "conversationId": conv_id,
        "conversation_id": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "SessionStart",
        "hook_event_name": "SessionStart",
    }
    if not run_cmux(["hooks", "enqueue", "antigravity", "session-start"], stdin_obj=start_payload):
        return False

    resume_payload = {
        "conversationId": conv_id,
        "conversation_id": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "PreInvocation",
        "hook_event_name": "PreInvocation",
    }
    run_cmux(["hooks", "enqueue", "antigravity", "prompt-submit"], stdin_obj=resume_payload)

    write_json_atomic(heal_state_path(surface_id), {"key": heal_key, "ts": now})
    return True


def read_json_file(path: str) -> dict:
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json_atomic(path: str, data: dict) -> bool:
    if not path:
        return False
    parent = os.path.dirname(path)
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=parent)
        try:
            os.fchmod(fd, 0o600)
        except Exception:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp_path, path)
        return True
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
        return False


def resolve_cmux_bin() -> str:
    env_bin = os.environ.get("CMUX_BUNDLED_CLI_PATH", "").strip()
    if env_bin and os.access(env_bin, os.X_OK):
        return env_bin
    app_bin = "/Applications/cmux.app/Contents/Resources/bin/cmux"
    if os.access(app_bin, os.X_OK):
        return app_bin
    return shutil.which("cmux") or ""


def resolve_socket() -> str:
    sock = os.environ.get("CMUX_SOCKET_PATH", "").strip()
    if sock and os.path.exists(sock):
        return sock
    default_sock = os.path.expanduser("~/.local/state/cmux/cmux.sock")
    if os.path.exists(default_sock):
        return default_sock
    return ""


def run_cmux(args: list[str], stdin_obj: dict | None = None) -> bool:
    cmux_bin = resolve_cmux_bin()
    sock = resolve_socket()
    if not cmux_bin or not sock:
        return False
    env = os.environ.copy()
    env["CMUXTERM_CLI_RESPONSE_TIMEOUT_SEC"] = "0.5"
    stdin_text = json.dumps(stdin_obj) if stdin_obj is not None else None
    try:
        proc = subprocess.run(
            [cmux_bin, "--socket", sock, *args],
            input=stdin_text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.2,
            env=env,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def read_payload() -> dict:
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def is_subagent(payload: dict) -> bool:
    if str(payload.get("parentConversationId") or "").strip():
        return True
    root = str(payload.get("rootConversationId") or "").strip()
    conv = str(payload.get("conversationId") or payload.get("session_id") or "").strip()
    return bool(root and conv and root != conv)


def effective_conv_id(payload: dict, prefer_root: bool = False) -> str:
    if prefer_root:
        root = str(payload.get("rootConversationId") or "").strip()
        if root:
            return root
    return str(payload.get("conversationId") or payload.get("session_id") or "").strip()


def clean_prompt_title(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s or s.startswith("/"):
        return ""
    # Strip markdown code/quote noise at start
    s = re.sub(r"^[>#*`\-–—:\s]+", "", s).strip()
    if len(s) > 56:
        s = s[:55].rstrip() + "…"
    return s


def is_trivial(title: str) -> bool:
    t = title.strip().lower().rstrip(".!?")
    return len(t) <= 4 or t in TRIVIAL_PROMPTS


def load_title_state(surface_id: str) -> dict:
    return read_json_file(title_state_path(surface_id))


def save_title_state(surface_id: str, state: dict) -> None:
    if len(state) > 60:
        keys = list(state.keys())[-40:]
        state = {k: state[k] for k in keys}
    write_json_atomic(title_state_path(surface_id), state)


def load_stop_state(surface_id: str) -> dict:
    return read_json_file(stop_state_path(surface_id))


def save_stop_state(surface_id: str, entry: dict) -> None:
    if not surface_id:
        return
    write_json_atomic(stop_state_path(surface_id), entry)


def mark_surface_read(workspace_id: str, surface_id: str) -> bool:
    if not (workspace_id and surface_id):
        return False
    return run_cmux([
        "mark-notification-read",
        "--workspace", workspace_id,
        "--surface", surface_id,
    ])


def keep_working(conv_id: str, cwd: str, workspace_id: str, surface_id: str) -> bool:
    resume = {
        "conversationId": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "PreInvocation",
        "hook_event_name": "PreInvocation",
    }
    ok = run_cmux(["hooks", "enqueue", "antigravity", "prompt-submit"], stdin_obj=resume)
    if not ok:
        return False
    mark_surface_read(workspace_id, surface_id)
    return True


def handle_pre_ask(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    if not surface_id:
        return

    conv_id = effective_conv_id(payload, prefer_root=True)
    tool_call = payload.get("toolCall")
    if not conv_id and not isinstance(tool_call, dict):
        return

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    question = ""
    tool_call_id = ""
    if isinstance(tool_call, dict):
        tool_call_id = str(tool_call.get("id") or "").strip()
        args = tool_call.get("args")
        if isinstance(args, dict):
            questions = args.get("questions")
            if isinstance(questions, list) and questions and isinstance(questions[0], dict):
                question = str(questions[0].get("question") or "").strip()

    # Invalidate any in-flight stop-reassert worker before raising needs_input
    # so a delayed Stop worker cannot overwrite this question back to `working`.
    save_stop_state(surface_id, {
        "token": f"ask:{os.getpid()}:{time.time_ns()}",
        "event": "PreAsk",
        "convId": conv_id,
        "toolCallId": tool_call_id,
        "askPending": True,
        "ts": time.time(),
    })

    notif = {
        "conversationId": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "Notification",
        "hook_event_name": "Notification",
        "notification_type": "permission_prompt",
        "notificationType": "permission_prompt",
        "message": question or "Waiting for your answer",
    }
    run_cmux(["hooks", "enqueue", "antigravity", "notification"], stdin_obj=notif)


def handle_post_ask(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    conv_id = effective_conv_id(payload, prefer_root=True)
    tool_call = payload.get("toolCall")
    if not conv_id and not isinstance(tool_call, dict):
        return

    save_stop_state(surface_id, {
        "token": f"post-ask:{os.getpid()}:{time.time_ns()}",
        "event": "PostAsk",
        "convId": conv_id,
        "askPending": False,
        "ts": time.time(),
    })

    # Always clear the notification created by pre-ask so a stale Blue badge
    # never lingers after answering or cancelling ask_question.
    mark_surface_read(workspace_id, surface_id)

    # If ask_question failed/was cancelled (e.g. Esc), do not synthesize
    # prompt-submit (`working`).
    if payload.get("error"):
        return

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    resume = {
        "conversationId": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "PreInvocation",
        "hook_event_name": "PreInvocation",
    }
    run_cmux(["hooks", "enqueue", "antigravity", "prompt-submit"], stdin_obj=resume)


def handle_pre_invocation(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    # Never let subagents/workflows overwrite the parent pane's title or stop token.
    if is_subagent(payload):
        return

    conv_id = effective_conv_id(payload)
    save_stop_state(surface_id, {
        "token": f"pre:{os.getpid()}:{time.time_ns()}",
        "event": "PreInvocation",
        "convId": conv_id,
        "askPending": False,
        "ts": time.time(),
    })

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    ensure_live_cmux_session(conv_id, cwd, surface_id)

    prompt = clean_prompt_title(payload.get("lastUserInput") or "")
    if not prompt:
        return

    key = conv_id or "__default__"
    state = load_title_state(surface_id)
    prev = str(state.get(key) or "")

    # Skip redundant title checks on inner tool-loop model calls once a title is set.
    inv_num = payload.get("invocationNum")
    if prev and isinstance(inv_num, int) and inv_num > 0:
        return

    # Set on first prompt; upgrade if the first prompt was trivial (e.g. "hi") and
    # the new prompt is more descriptive; otherwise preserve the stable session title.
    should_set = (not prev) or (is_trivial(prev) and not is_trivial(prompt))
    if not should_set:
        # Refresh LRU insertion order for active long-lived sessions.
        if key in state:
            state[key] = state.pop(key)
            save_title_state(surface_id, state)
        return

    args = ["rename-tab", "--surface", surface_id]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    args.extend(["--title", prompt])
    if run_cmux(args):
        state.pop(key, None)
        state[key] = prompt
        save_title_state(surface_id, state)


def handle_stop(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    # Ignore subagent Stops so they never mutate the parent pane's lifecycle.
    if is_subagent(payload):
        return

    prev_entry = load_stop_state(surface_id)
    prev_ask_pending = bool(prev_entry.get("askPending"))

    conv_id = effective_conv_id(payload)
    termination_reason = str(payload.get("terminationReason") or "").strip()
    fully_idle = payload.get("fullyIdle") is True
    token = f"stop:{os.getpid()}:{time.time_ns()}"

    save_stop_state(surface_id, {
        "token": token,
        "event": "Stop",
        "convId": conv_id,
        "askPending": False,
        "fullyIdle": fully_idle,
        "terminationReason": termination_reason,
        "keys": sorted(str(k) for k in payload.keys()),
        "ts": time.time(),
    })

    # Only keep the surface `working` when agy yielded a normal/continuation
    # Stop with background tasks/subagents still active (`fullyIdle` not True).
    if termination_reason not in STOP_CONTINUE_REASONS or fully_idle:
        if prev_ask_pending:
            mark_surface_read(workspace_id, surface_id)
        return

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    keep_working(conv_id, cwd, workspace_id, surface_id)

    # Re-assert once after 0.35s in case cmux's own `Stop` hook drained after ours.
    try:
        subprocess.Popen(
            [
                sys.executable,
                os.path.abspath(__file__),
                "stop-reassert",
                surface_id,
                token,
                conv_id,
                cwd,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def handle_stop_reassert() -> None:
    if len(sys.argv) < 6:
        return
    if os.environ.get("CMUX_ANTIGRAVITY_HOOKS_DISABLED", "").strip() == "1":
        return
    surface_id, token, conv_id, cwd = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    time.sleep(0.35)
    entry = load_stop_state(surface_id)
    if not isinstance(entry, dict) or entry.get("token") != token:
        return
    keep_working(conv_id, cwd, workspace_id, surface_id)


def handle_session_end(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id or is_subagent(payload):
        return

    conv_id = effective_conv_id(payload)
    prev_entry = load_stop_state(surface_id)
    prev_conv = str(prev_entry.get("convId") or "").strip()

    # Do not let a delayed end from an older session clobber a newer owner.
    if conv_id and prev_conv and conv_id != prev_conv:
        return

    save_stop_state(surface_id, {
        "token": f"end:{os.getpid()}:{time.time_ns()}",
        "event": "SessionEnd",
        "convId": conv_id,
        "askPending": False,
        "ts": time.time(),
    })

    # Clear cached title for this conversation so resuming it later restores it cleanly.
    if conv_id:
        titles = load_title_state(surface_id)
        if conv_id in titles:
            titles.pop(conv_id, None)
            save_title_state(surface_id, titles)

    args = ["tab-action", "--action", "clear_name", "--surface", surface_id]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    run_cmux(args)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "stop-reassert":
        handle_stop_reassert()
        return

    payload = read_payload()

    in_cmux = bool(os.environ.get("CMUX_SURFACE_ID", "").strip())
    disabled = os.environ.get("CMUX_ANTIGRAVITY_HOOKS_DISABLED", "").strip() == "1"

    if in_cmux and not disabled:
        if mode == "pre-ask":
            handle_pre_ask(payload)
        elif mode == "post-ask":
            handle_post_ask(payload)
        elif mode == "pre-invocation":
            handle_pre_invocation(payload)
        elif mode == "stop":
            handle_stop(payload)
        elif mode == "session-end":
            handle_session_end(payload)

    if mode == "pre-ask":
        print(json.dumps({"decision": "allow"}))
    else:
        print("{}")


if __name__ == "__main__":
    main()
