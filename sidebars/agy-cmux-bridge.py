#!/usr/bin/env python3
"""Antigravity CLI -> cmux bridge hook for the flight-strips sidebar.

Subcommands:
  pre-ask        PreToolUse (matcher: ask_question ONLY — never widen to
                 run_command or *, because PreToolUse returns an allow decision)
                 Marks the active agy surface as `needs_input` in cmux so
                 flight-strips turns the row Ruby Red (`approve`), tracks the
                 open question by `toolCall.id`, and returns
                 {"decision": "allow"} so ask_question proceeds normally.
  post-ask       PostToolUse (matcher: ask_question)
                 Removes only the matching `toolCall.id` from pending asks; once
                 no pending asks remain on the surface, clears unread and
                 transitions back to `working` (unless the tool errored).
  pre-invocation PreInvocation
                 Invalidates any pending stop-reassert worker, heals stale
                 resumed-session PIDs in cmux (`agy -c` after a cmux restart)
                 only when a live owning `agy` ancestor PID is verified, and
                 sets a descriptive cmux tab title from the user's prompt
                 (root conversations only; subagents are ignored).
  stop           Stop
                 When a root agy conversation yields a turn with explicit
                 `"fullyIdle": false` and a safe continuation terminationReason
                 (and no pending asks remain), keeps the cmux surface in
                 `working` (amber `running`) instead of flipping prematurely
                 to green `ready`.
  session-end    SessionEnd (forward-compatible if agy adds SessionEnd)
                 Invalidates pending stop-reassert workers and clears the
                 pinned tab title when the owning session exits.
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

# Only keep working when agy yielded a normal/continuation stop with explicit
# `"fullyIdle": false` (background tasks/subagents still running). Omitted
# `fullyIdle`, `fullyIdle: true`, terminal limits, errors, USER_CANCELED,
# TERMINAL_CUSTOM_HOOK, and UNSPECIFIED settle normally.
STOP_CONTINUE_REASONS = {
    "NO_TOOL_CALL",
    "EARLY_CONTINUE",
    "CHAINED",
    "INJECTED_RESPONSE",
}

AGY_PROCESS_NAMES = {
    "agy",
    "antigravity",
    "agy-cli",
    "antigravity-cli",
}

PENDING_ASK_TTL_SECS = 24 * 3600
MAX_PENDING_ASKS = 64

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


def confirm_state_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-confirm-{safe_surface_key(surface_id)}.json")


def confirm_obs_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-obs-{safe_surface_key(surface_id)}.json")


def confirm_dispatch_lock_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-confirm-{safe_surface_key(surface_id)}.dispatch.lock")


def acquire_dispatch_lock(surface_id: str):
    path = confirm_dispatch_lock_path(surface_id)
    if not path:
        return None
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        f = os.fdopen(fd, "r+", encoding="utf-8")
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        return f
    except Exception:
        return None


def release_dispatch_lock(f) -> None:
    if f is None:
        return
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        f.close()
    except Exception:
        pass


def bridge_clobber_path(surface_id: str) -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"bridge-clobber-{safe_surface_key(surface_id)}.json")


def record_bridge_clobber(surface_id: str, source: str, conv_id: str) -> None:
    path = bridge_clobber_path(surface_id)
    if not path:
        return
    write_json_atomic(path, {
        "ts": time.time(),
        "source": source,
        "convId": conv_id,
    })


def has_active_statusline_confirm(
    surface_id: str,
    now: float,
    current_conv_id: str = "",
) -> bool:
    """Return True if a live, matching-session statusline tool confirmation is open."""
    obs = read_json_file(confirm_obs_path(surface_id))
    if not obs or obs.get("pending") is not True:
        return False

    obs_ts = obs.get("obsTs")
    obs_ts_f = float(obs_ts) if isinstance(obs_ts, (int, float)) else 0.0
    if obs_ts_f > 0 and (now - obs_ts_f) > PENDING_ASK_TTL_SECS:
        return False

    obs_conv = str(obs.get("convId") or "").strip()
    if current_conv_id and obs_conv and obs_conv != current_conv_id:
        return False

    confirm = read_json_file(confirm_state_path(surface_id))
    obs_pid = obs.get("ownerPid")
    if obs_pid is None and isinstance(confirm, dict):
        obs_pid = confirm.get("ownerPid")
    if not is_pid_alive(obs_pid):
        return False

    cur_owner = find_owning_agy_pid()
    if cur_owner is not None and int(obs_pid) != cur_owner:
        return False

    return True


def promote_statusline_confirm(surface_id: str, cwd: str, fallback_conv_id: str = "") -> bool:
    """Ensure cmux reflects a live statusline confirmation (called under dispatch.lock)."""
    obs = read_json_file(confirm_obs_path(surface_id))
    if not obs or obs.get("pending") is not True:
        return False
    conv_id = str(obs.get("convId") or fallback_conv_id).strip()
    if not conv_id:
        return False
    confirm = read_json_file(confirm_state_path(surface_id))
    owner_pid = obs.get("ownerPid")
    if owner_pid is None and isinstance(confirm, dict):
        owner_pid = confirm.get("ownerPid")
    if not is_pid_alive(owner_pid):
        return False

    notif = {
        "conversationId": conv_id,
        "session_id": conv_id,
        "cwd": str(obs.get("cwd") or cwd or "").strip(),
        "hookEventName": "Notification",
        "hook_event_name": "Notification",
        "notification_type": "permission_prompt",
        "notificationType": "permission_prompt",
        "message": "Tool confirmation pending",
    }
    if not run_cmux(
        ["hooks", "enqueue", "antigravity", "notification"],
        stdin_obj=notif,
        extra_env={"CMUX_ANTIGRAVITY_PID": str(int(owner_pid))},
    ):
        return False

    now = time.time()
    updated = dict(confirm) if isinstance(confirm, dict) else {}
    updated.update({
        "appliedPending": True,
        "appliedConvId": conv_id,
        "appliedAt": now,
        "cwd": str(obs.get("cwd") or cwd or updated.get("cwd") or "").strip(),
        "ownerPid": int(owner_pid),
        "ownerConvId": conv_id,
        "needMarkRead": False,
        "needSettle": False,
        "settleConvId": "",
        "idleCheckScheduledFor": 0.0,
        "ts": now,
    })
    write_json_atomic(confirm_state_path(surface_id), updated)
    return True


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


def find_owning_agy_pid() -> int | None:
    """Resolve the live owning `agy` ancestor PID, or return None (fail-closed).

    cmux's `hooks enqueue antigravity` checks `CMUX_ANTIGRAVITY_PID` first; when
    unset, cmux only walks past `sh`/`zsh` — NOT `python3`. Calling
    `session-start` without setting `CMUX_ANTIGRAVITY_PID` binds the session to
    python3's ephemeral PID, causing an infinite rebind loop on the next hook.
    """
    for env_name in ("AGY_CMUX_OWNER_PID", "CMUX_ANTIGRAVITY_PID"):
        raw = os.environ.get(env_name, "").strip()
        if raw.isdigit():
            pid = int(raw)
            if is_pid_alive(pid):
                return pid

    cur_pid = os.getppid()
    seen: set[int] = set()
    for _ in range(10):
        if cur_pid <= 1 or cur_pid in seen:
            return None
        seen.add(cur_pid)
        try:
            proc = subprocess.run(
                ["/bin/ps", "-o", "ppid=,comm=", "-p", str(cur_pid)],
                capture_output=True,
                text=True,
                timeout=0.4,
                check=False,
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        line = proc.stdout.strip()
        if not line:
            return None
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            return None
        ppid = int(parts[0])
        base = os.path.basename(parts[1].strip()).lower()
        if base in AGY_PROCESS_NAMES and is_pid_alive(cur_pid):
            return cur_pid
        if ppid <= 1 or ppid == cur_pid:
            return None
        cur_pid = ppid
    return None


def ensure_live_cmux_session(conv_id: str, cwd: str, surface_id: str) -> bool:
    """Re-bind a resumed conversation whose recorded cmux PID is dead or stale.

    When `agy -c` resumes a conversation across a cmux restart (or in a new
    pane), Antigravity skips `SessionStart` and emits `PreInvocation` directly.
    cmux's `prompt-submit` hook does not rotate an existing session's dead PID,
    causing AgentChatSessionRegistry to keep forcing `state=ended`. Emitting
    `session-start` (with `CMUX_ANTIGRAVITY_PID` set to the verified live `agy`
    ancestor PID) followed by `prompt-submit` rotates the dead PID into
    `priorProcessGenerations` and restores live `working` tracking.
    """
    if not conv_id:
        return False

    # Fail closed: NEVER heal unless we have verified the live owning `agy` PID,
    # otherwise cmux would bind the session to python3's short-lived PID and loop.
    owner_pid = find_owning_agy_pid()
    if owner_pid is None:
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

    # Comparing against the verified live `owner_pid` catches dead PIDs,
    # python3-bound PIDs, AND OS PID reuse in one check.
    pid_stale = (
        isinstance(recorded_pid, bool)
        or not isinstance(recorded_pid, int)
        or recorded_pid != owner_pid
        or not is_pid_alive(recorded_pid)
    )
    lifecycle_ended = recorded_lifecycle == "ended"
    surface_moved = surfaces_mismatch(recorded_surface, surface_id)
    if not (pid_stale or lifecycle_ended or surface_moved):
        return False

    # Key cooldown on the stable owning `agy` PID (not the churning recorded PID)
    # so even if cmux delays flushing the session file, healing cannot spin.
    heal_key = f"{conv_id}|{owner_pid}|{surface_id}"
    now = time.time()
    prev_heal = read_json_file(heal_state_path(surface_id))
    if (
        prev_heal.get("key") == heal_key
        and isinstance(prev_heal.get("ts"), (int, float))
        and (now - float(prev_heal["ts"])) < 5.0
    ):
        return False

    pid_env = {"CMUX_ANTIGRAVITY_PID": str(owner_pid)}
    start_payload = {
        "conversationId": conv_id,
        "conversation_id": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "SessionStart",
        "hook_event_name": "SessionStart",
    }
    if not run_cmux(
        ["hooks", "enqueue", "antigravity", "session-start"],
        stdin_obj=start_payload,
        extra_env=pid_env,
    ):
        return False

    resume_payload = {
        "conversationId": conv_id,
        "conversation_id": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "PreInvocation",
        "hook_event_name": "PreInvocation",
    }
    if not run_cmux(
        ["hooks", "enqueue", "antigravity", "prompt-submit"],
        stdin_obj=resume_payload,
        extra_env=pid_env,
    ):
        return False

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


def run_cmux(
    args: list[str],
    stdin_obj: dict | None = None,
    extra_env: dict[str, str] | None = None,
) -> bool:
    cmux_bin = resolve_cmux_bin()
    sock = resolve_socket()
    if not cmux_bin or not sock:
        return False
    env = os.environ.copy()
    env["CMUXTERM_CLI_RESPONSE_TIMEOUT_SEC"] = "0.5"
    if extra_env:
        env.update(extra_env)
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


def owner_pid_env() -> dict[str, str] | None:
    pid = find_owning_agy_pid()
    return {"CMUX_ANTIGRAVITY_PID": str(pid)} if pid is not None else None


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


def prune_pending_asks(raw: object, now: float) -> dict[str, dict]:
    if not isinstance(raw, dict):
        return {}
    kept: list[tuple[float, str, dict]] = []
    for key, val in raw.items():
        if not isinstance(key, str) or not key or not isinstance(val, dict):
            continue
        ts = val.get("ts")
        ts_f = float(ts) if isinstance(ts, (int, float)) else 0.0
        if ts_f > 0 and (now - ts_f) > PENDING_ASK_TTL_SECS:
            continue
        kept.append((ts_f, key, {
            "convId": str(val.get("convId") or "").strip(),
            "rootConvId": str(val.get("rootConvId") or "").strip(),
            "ts": ts_f or now,
        }))
    kept.sort(key=lambda item: item[0])
    if len(kept) > MAX_PENDING_ASKS:
        kept = kept[-MAX_PENDING_ASKS:]
    return {k: v for _, k, v in kept}


def remove_pending_asks_for_conv(pending: dict[str, dict], conv_id: str) -> tuple[dict[str, dict], bool]:
    """Remove only asks owned by `conv_id`, preserving sibling/child asks."""
    if not pending:
        return {}, False
    if not conv_id:
        return dict(pending), False
    remaining: dict[str, dict] = {}
    removed_any = False
    for key, info in pending.items():
        owner = str(info.get("convId") or "").strip()
        root = str(info.get("rootConvId") or "").strip()
        if owner == conv_id or (not owner and root == conv_id):
            removed_any = True
        else:
            remaining[key] = info
    return remaining, removed_any


def mark_surface_read(workspace_id: str, surface_id: str) -> bool:
    if not (workspace_id and surface_id):
        return False
    return run_cmux([
        "mark-notification-read",
        "--workspace", workspace_id,
        "--surface", surface_id,
    ])


def keep_working(conv_id: str, cwd: str) -> bool:
    resume = {
        "conversationId": conv_id,
        "session_id": conv_id,
        "cwd": cwd,
        "hookEventName": "PreInvocation",
        "hook_event_name": "PreInvocation",
    }
    return run_cmux(
        ["hooks", "enqueue", "antigravity", "prompt-submit"],
        stdin_obj=resume,
        extra_env=owner_pid_env(),
    )


def handle_pre_ask(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    if not surface_id:
        return

    own_conv_id = effective_conv_id(payload, prefer_root=False)
    root_conv_id = effective_conv_id(payload, prefer_root=True)
    tool_call = payload.get("toolCall")
    if not root_conv_id and not isinstance(tool_call, dict):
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

    now = time.time()
    prev = load_stop_state(surface_id)
    pending = prune_pending_asks(prev.get("pendingAsks"), now)
    ask_key = tool_call_id or f"conv:{own_conv_id or root_conv_id}"
    pending[ask_key] = {
        "convId": own_conv_id,
        "rootConvId": root_conv_id,
        "ts": now,
    }

    # Invalidate any in-flight stop-reassert worker before raising needs_input
    # so a delayed Stop worker cannot overwrite this question back to `working`.
    save_stop_state(surface_id, {
        "token": f"ask:{os.getpid()}:{time.time_ns()}",
        "event": "PreAsk",
        "convId": root_conv_id,
        "toolCallId": tool_call_id,
        "pendingAsks": pending,
        "askPending": True,
        "ts": now,
    })

    notif = {
        "conversationId": root_conv_id,
        "session_id": root_conv_id,
        "cwd": cwd,
        "hookEventName": "Notification",
        "hook_event_name": "Notification",
        "notification_type": "permission_prompt",
        "notificationType": "permission_prompt",
        "message": question or "Waiting for your answer",
    }
    dl = acquire_dispatch_lock(surface_id)
    try:
        run_cmux(
            ["hooks", "enqueue", "antigravity", "notification"],
            stdin_obj=notif,
            extra_env=owner_pid_env(),
        )
    finally:
        release_dispatch_lock(dl)


def handle_post_ask(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    own_conv_id = effective_conv_id(payload, prefer_root=False)
    root_conv_id = effective_conv_id(payload, prefer_root=True)
    tool_call = payload.get("toolCall")
    if not root_conv_id and not isinstance(tool_call, dict):
        return

    tool_call_id = ""
    if isinstance(tool_call, dict):
        tool_call_id = str(tool_call.get("id") or "").strip()

    now = time.time()
    prev = load_stop_state(surface_id)
    pending = prune_pending_asks(prev.get("pendingAsks"), now)
    if tool_call_id:
        pending.pop(tool_call_id, None)
    else:
        pending, _ = remove_pending_asks_for_conv(pending, own_conv_id or root_conv_id)

    post_token = f"post-ask:{os.getpid()}:{time.time_ns()}"
    save_stop_state(surface_id, {
        "token": post_token,
        "event": "PostAsk",
        "convId": root_conv_id,
        "pendingAsks": pending,
        "askPending": bool(pending),
        "ts": now,
    })

    # If another correlated ask_question is still open on this surface (e.g.
    # sibling child B while child A was just answered), preserve Ruby attention.
    if pending:
        return

    # All tracked asks on this surface are resolved; serialize with the statusline
    # worker and re-validate ask ownership under dispatch.lock.
    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    dl = acquire_dispatch_lock(surface_id)
    try:
        latest_stop = load_stop_state(surface_id)
        if not isinstance(latest_stop, dict) or latest_stop.get("token") != post_token:
            return
        if prune_pending_asks(latest_stop.get("pendingAsks"), time.time()):
            return

        if has_active_statusline_confirm(surface_id, time.time(), current_conv_id=root_conv_id):
            confirm = read_json_file(confirm_state_path(surface_id))
            if not confirm.get("appliedPending"):
                promote_statusline_confirm(surface_id, cwd, fallback_conv_id=root_conv_id)
            return

        mark_surface_read(workspace_id, surface_id)

        # If ask_question failed/was cancelled (e.g. Esc), do not synthesize
        # prompt-submit (`working`).
        if payload.get("error"):
            return

        resume = {
            "conversationId": root_conv_id,
            "session_id": root_conv_id,
            "cwd": cwd,
            "hookEventName": "PreInvocation",
            "hook_event_name": "PreInvocation",
        }
        if run_cmux(
            ["hooks", "enqueue", "antigravity", "prompt-submit"],
            stdin_obj=resume,
            extra_env=owner_pid_env(),
        ):
            record_bridge_clobber(surface_id, "post-ask", root_conv_id)
    finally:
        release_dispatch_lock(dl)


def handle_pre_invocation(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    # Never let subagents/workflows overwrite the parent pane's title or stop token.
    if is_subagent(payload):
        return

    conv_id = effective_conv_id(payload)
    now = time.time()
    prev = load_stop_state(surface_id)
    pending = prune_pending_asks(prev.get("pendingAsks"), now)
    # Only clear asks belonging to the root itself; preserve open child asks.
    pending, _ = remove_pending_asks_for_conv(pending, conv_id)

    save_stop_state(surface_id, {
        "token": f"pre:{os.getpid()}:{time.time_ns()}",
        "event": "PreInvocation",
        "convId": conv_id,
        "pendingAsks": pending,
        "askPending": bool(pending),
        "ts": now,
    })

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    ensure_live_cmux_session(conv_id, cwd, surface_id)

    prompt = clean_prompt_title(payload.get("lastUserInput") or "")
    if not prompt:
        return

    key = conv_id or "__default__"
    state = load_title_state(surface_id)
    prev_title = str(state.get(key) or "")

    # Skip redundant title checks on inner tool-loop model calls once a title is set.
    inv_num = payload.get("invocationNum")
    if prev_title and isinstance(inv_num, int) and inv_num > 0:
        return

    # Set on first prompt; upgrade if the first prompt was trivial (e.g. "hi") and
    # the new prompt is more descriptive; otherwise preserve the stable session title.
    should_set = (not prev_title) or (is_trivial(prev_title) and not is_trivial(prompt))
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


def stop_reassert_delay_sec() -> float:
    raw = os.environ.get("AGY_CMUX_STOP_REASSERT_DELAY_SEC", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.0 <= val <= 5.0:
                return val
        except ValueError:
            pass
    return 0.35


def handle_stop(payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    # Ignore subagent Stops so they never mutate the parent pane's lifecycle.
    if is_subagent(payload):
        return

    now = time.time()
    prev_entry = load_stop_state(surface_id)
    prev_pending = prune_pending_asks(prev_entry.get("pendingAsks"), now)

    conv_id = effective_conv_id(payload)
    remaining_asks, had_own_ask = remove_pending_asks_for_conv(prev_pending, conv_id)
    if not prev_pending and bool(prev_entry.get("askPending")):
        had_own_ask = True

    termination_reason = str(payload.get("terminationReason") or "").strip()
    # Require explicit `"fullyIdle": false` — treat omitted or `true` as settled
    # so normal Stops never emit synthetic `prompt-submit`s.
    is_bg_active = payload.get("fullyIdle") is False
    token = f"stop:{os.getpid()}:{time.time_ns()}"

    save_stop_state(surface_id, {
        "token": token,
        "event": "Stop",
        "convId": conv_id,
        "pendingAsks": remaining_asks,
        "askPending": bool(remaining_asks),
        "fullyIdle": payload.get("fullyIdle"),
        "terminationReason": termination_reason,
        "keys": sorted(str(k) for k in payload.keys()),
        "ts": now,
    })

    # If a child subagent still has an open ask on this surface, never overwrite
    # it with `working` or clear the surface's unread state.
    if remaining_asks:
        return

    if termination_reason not in STOP_CONTINUE_REASONS or not is_bg_active:
        if had_own_ask:
            mark_surface_read(workspace_id, surface_id)
        return

    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    # Defer a single token-guarded re-assertion so:
    #  1) cmux's own parallel Stop hook drains first,
    #  2) an immediate PreInvocation or PreAsk cancels it with 0 synthetic submits,
    #  3) we only add +1 (never +2) prompt-submit when background work continues.
    child_env = os.environ.copy()
    pid_env = owner_pid_env()
    if pid_env:
        child_env.update(pid_env)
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
            env=child_env,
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
    delay = stop_reassert_delay_sec()
    if delay > 0:
        time.sleep(delay)
    dl = acquire_dispatch_lock(surface_id)
    try:
        entry = load_stop_state(surface_id)
        if not isinstance(entry, dict) or entry.get("token") != token:
            return
        if entry.get("pendingAsks") or entry.get("askPending"):
            return
        if has_active_statusline_confirm(surface_id, time.time(), current_conv_id=conv_id):
            # cmux's native Stop hook already moved the session to idle; reassert
            # the still-open tool confirmation so Ruby does not drop to Ready.
            promote_statusline_confirm(surface_id, cwd, fallback_conv_id=conv_id)
            return
        if keep_working(conv_id, cwd):
            record_bridge_clobber(surface_id, "stop-reassert", conv_id)
    finally:
        release_dispatch_lock(dl)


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

    now = time.time()
    prev_pending = prune_pending_asks(prev_entry.get("pendingAsks"), now)
    remaining_asks, _ = remove_pending_asks_for_conv(prev_pending, conv_id)

    save_stop_state(surface_id, {
        "token": f"end:{os.getpid()}:{time.time_ns()}",
        "event": "SessionEnd",
        "convId": conv_id,
        "pendingAsks": remaining_asks,
        "askPending": bool(remaining_asks),
        "ts": now,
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
