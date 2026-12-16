#!/usr/bin/env python3
"""Single-writer Antigravity CLI -> cmux hook bridge for the flight-strips sidebar.

All Antigravity lifecycle hooks route exclusively through this bridge (with
CMUX_ANTIGRAVITY_HOOKS_DISABLED=1 silencing cmux's duplicate raw hooks):

  session-start   SessionStart        -> forwards root session-start to cmux
  pre-invocation  PreInvocation       -> heals stale PIDs, forwards prompt-submit
                                         (unless Ruby ask/confirm is open), updates tab title
  notification    Notification        -> forwards root notification to cmux
  pre-ask         PreToolUse(ask_*)   -> tracks open ask by toolCall.id, raises Ruby
                                         permission_prompt, returns {"decision":"allow"}
  post-ask        PostToolUse(ask_*)  -> removes matching ask; once clear (and no
                                         statusline confirm), clears unread & resumes working
  stop            Stop / turn-comp.   -> SUPPRESSES intermediate `fullyIdle:false` yields
                                         and open-ask/confirm stops; forwards genuine idle
                                         Stops to cmux once (zero sleep, zero race)
  session-end     SessionEnd          -> forwards active root session-end, clears tab title
  shell-reclaim   zsh precmd reclaim  -> ends dead agy sessions that exited without SessionEnd
                                         and clears locked rename-tab titles once owner PID dies

Transition logic lives in the pure, I/O-free FSM (`lib/bridge_fsm.py`) so every
reachable state transition can be exhaustively model-checked.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SCRIPT_DIR, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

from turn_identity import deliver  # noqa: E402
from bridge_fsm import (  # noqa: E402
    PENDING_ASK_TTL_SECS,
    Action,
    ExternalContext,
    SurfaceState,
    clean_prompt_title,
    displayed_swarm_count,
    effective_conv_id,
    is_subagent_payload,
    is_trivial_title,
    step,
)

AGY_PROCESS_NAMES = frozenset({
    "agy",
    "antigravity",
    "agy-cli",
    "antigravity-cli",
})

TRACE_MAX_BYTES = 256 * 1024


# ---------------------------------------------------------------------------
# Cache paths & atomic JSON I/O
# ---------------------------------------------------------------------------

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


def _cache_file(prefix: str, surface_id: str, suffix: str = ".json") -> str:
    cache_dir = get_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"{prefix}-{safe_surface_key(surface_id)}{suffix}")


def title_state_path(surface_id: str) -> str:
    return _cache_file("titles", surface_id)


def stop_state_path(surface_id: str) -> str:
    return _cache_file("stop", surface_id)


def heal_state_path(surface_id: str) -> str:
    return _cache_file("heal", surface_id)


def confirm_state_path(surface_id: str) -> str:
    return _cache_file("statusline-confirm", surface_id)


def confirm_obs_path(surface_id: str) -> str:
    return _cache_file("statusline-obs", surface_id)


def confirm_dispatch_lock_path(surface_id: str) -> str:
    return _cache_file("statusline-confirm", surface_id, ".dispatch.lock")


def bridge_clobber_path(surface_id: str) -> str:
    return _cache_file("bridge-clobber", surface_id)


def trace_log_path() -> str:
    cache_dir = get_cache_dir()
    return os.path.join(cache_dir, "trace.jsonl") if cache_dir else ""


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


def append_trace(record: dict) -> None:
    if os.environ.get("AGY_CMUX_BRIDGE_TRACE", "").strip() == "0":
        return
    path = trace_log_path()
    if not path:
        return
    try:
        if os.path.exists(path) and os.path.getsize(path) >= TRACE_MAX_BYTES:
            os.replace(path, path + ".1")
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
    except Exception:
        pass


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


# ---------------------------------------------------------------------------
# Process & cmux CLI helpers
# ---------------------------------------------------------------------------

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
    if rec.startswith("surface:") != cur.startswith("surface:"):
        return False
    return rec != cur


_OWNER_PID_CACHE: tuple[tuple[str, str], int | None] | None = None


def find_owning_agy_pid() -> int | None:
    """Resolve the live owning `agy` ancestor PID, or return None (fail-closed)."""
    global _OWNER_PID_CACHE
    env_key = (
        os.environ.get("AGY_CMUX_OWNER_PID", "").strip(),
        os.environ.get("CMUX_ANTIGRAVITY_PID", "").strip(),
    )
    if _OWNER_PID_CACHE is not None and _OWNER_PID_CACHE[0] == env_key:
        cached = _OWNER_PID_CACHE[1]
        if cached is None or is_pid_alive(cached):
            return cached

    def _finish(val: int | None) -> int | None:
        global _OWNER_PID_CACHE
        _OWNER_PID_CACHE = (env_key, val)
        return val

    explicit = env_key[0].lower()
    if explicit in ("0", "none"):
        return _finish(None)
    for raw in env_key:
        if raw.isdigit():
            pid = int(raw)
            if is_pid_alive(pid):
                return _finish(pid)

    cur_pid = os.getppid()
    seen: set[int] = set()
    for _ in range(10):
        if cur_pid <= 1 or cur_pid in seen:
            return _finish(None)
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
            return _finish(None)
        if proc.returncode != 0:
            return _finish(None)
        line = proc.stdout.strip()
        if not line:
            return _finish(None)
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            return _finish(None)
        ppid = int(parts[0])
        base = os.path.basename(parts[1].strip()).lower()
        if base in AGY_PROCESS_NAMES and is_pid_alive(cur_pid):
            return _finish(cur_pid)
        if ppid <= 1 or ppid == cur_pid:
            return _finish(None)
        cur_pid = ppid
    return _finish(None)


def owner_pid_env() -> dict[str, str] | None:
    pid = find_owning_agy_pid()
    return {"CMUX_ANTIGRAVITY_PID": str(pid)} if pid is not None else None


def is_agy_pid_alive(pid: object) -> bool:
    """Return True if `pid` is alive AND still refers to an agy/antigravity process."""
    if not is_pid_alive(pid):
        return False
    try:
        proc = subprocess.run(
            ["/bin/ps", "-o", "comm=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            timeout=0.4,
            check=False,
        )
    except Exception:
        # Fail closed when ps cannot run (e.g. restricted sandbox) so we never
        # falsely reclaim a live session.
        return True
    if proc.returncode != 0:
        # Distinguish "process just exited" from "ps failed under sandbox/permissions".
        return is_pid_alive(pid)
    base = os.path.basename(proc.stdout.strip()).lower()
    if not base:
        return False
    return base in AGY_PROCESS_NAMES


def check_owner_agy_alive(surface_id: str, raw_prev: dict, conv_id: str) -> bool:
    """Return True if a live agy process still owns this surface (fail-closed)."""
    explicit = os.environ.get("AGY_CMUX_OWNER_PID", "").strip().lower()
    if explicit in ("0", "none"):
        return False
    if find_owning_agy_pid() is not None:
        return True

    candidate_pids: list[object] = []
    if isinstance(raw_prev, dict):
        candidate_pids.append(raw_prev.get("ownerPid"))

    if conv_id:
        sessions_doc = read_json_file(hook_sessions_path())
        sessions = sessions_doc.get("sessions")
        if isinstance(sessions, dict):
            entry = sessions.get(conv_id)
            if isinstance(entry, dict):
                candidate_pids.append(entry.get("pid"))

    for path_fn in (confirm_obs_path, confirm_state_path):
        doc = read_json_file(path_fn(surface_id))
        if isinstance(doc, dict):
            candidate_pids.append(doc.get("ownerPid"))

    for cand in candidate_pids:
        if is_agy_pid_alive(cand):
            return True
    return False


def clear_stale_confirm_files(surface_id: str, now: float) -> None:
    """Clear pending statusline confirmation markers once the owning agy is dead."""
    obs_path = confirm_obs_path(surface_id)
    obs = read_json_file(obs_path)
    if obs.get("pending") is True and not is_agy_pid_alive(obs.get("ownerPid")):
        updated_obs = dict(obs)
        updated_obs.update({"pending": False, "obsTs": now})
        write_json_atomic(obs_path, updated_obs)

    conf_path = confirm_state_path(surface_id)
    conf = read_json_file(conf_path)
    if (conf.get("appliedPending") or conf.get("needMarkRead") or conf.get("needSettle")) and not is_agy_pid_alive(conf.get("ownerPid")):
        updated_conf = dict(conf)
        updated_conf.update({
            "appliedPending": False,
            "needMarkRead": False,
            "needSettle": False,
            "settleConvId": "",
            "ts": now,
        })
        write_json_atomic(conf_path, updated_conf)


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


_LAST_CMUX_ERR = ""


def _retry_delay_secs() -> float:
    raw = os.environ.get("AGY_CMUX_RETRY_DELAY_SECS", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.0 <= val <= 2.0:
                return val
        except ValueError:
            pass
    return 0.15


def run_cmux(
    args: list[str],
    stdin_obj: dict | None = None,
    extra_env: dict[str, str] | None = None,
    retries: int = 0,
) -> bool:
    global _LAST_CMUX_ERR
    _LAST_CMUX_ERR = "turn-cache"
    return deliver(
        args, stdin_obj, get_cache_dir(), safe_surface_key(os.environ.get("CMUX_SURFACE_ID", "")),
        read_json_file, write_json_atomic,
        lambda body: _send_cmux(args, body, extra_env, retries),
    )


def _send_cmux(args, stdin_obj, extra_env, retries) -> bool:
    global _LAST_CMUX_ERR
    _LAST_CMUX_ERR = ""
    cmux_bin = resolve_cmux_bin()
    sock = resolve_socket()
    if not cmux_bin:
        _LAST_CMUX_ERR = "no-bin"
        return False
    if not sock:
        _LAST_CMUX_ERR = "no-sock"
        return False
    env = os.environ.copy()
    # CMUX_ANTIGRAVITY_HOOKS_DISABLED=1 silences cmux's duplicate raw hooks;
    # strip it here so gated events forwarded by this single-writer bridge pass.
    env.pop("CMUX_ANTIGRAVITY_HOOKS_DISABLED", None)
    env["CMUXTERM_CLI_RESPONSE_TIMEOUT_SEC"] = "1.5"
    if extra_env:
        env.update(extra_env)
    stdin_text = json.dumps(stdin_obj) if stdin_obj is not None else None
    attempts = 1 + max(0, int(retries))
    delay = _retry_delay_secs()
    for attempt in range(attempts):
        try:
            proc = subprocess.run(
                [cmux_bin, "--socket", sock, *args],
                input=stdin_text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=2.5,
                env=env,
                check=False,
            )
            if proc.returncode == 0:
                _LAST_CMUX_ERR = ""
                return True
            err_msg = (proc.stderr or "").strip().splitlines()
            snippet = err_msg[0][:60] if err_msg else ""
            _LAST_CMUX_ERR = f"rc={proc.returncode}:{snippet}" if snippet else f"rc={proc.returncode}"
        except subprocess.TimeoutExpired:
            _LAST_CMUX_ERR = "timeout"
        except Exception as exc:
            _LAST_CMUX_ERR = type(exc).__name__
        if attempt + 1 < attempts and delay > 0:
            time.sleep(delay * (attempt + 1))
    return False


def mark_surface_read(workspace_id: str, surface_id: str) -> bool:
    if not (workspace_id and surface_id):
        return False
    return run_cmux([
        "mark-notification-read",
        "--workspace", workspace_id,
        "--surface", surface_id,
    ])


def record_bridge_clobber(surface_id: str, source: str, conv_id: str) -> None:
    path = bridge_clobber_path(surface_id)
    if path:
        write_json_atomic(path, {"ts": time.time(), "source": source, "convId": conv_id})


# ---------------------------------------------------------------------------
# Statusline confirmation & PID-heal predicates
# ---------------------------------------------------------------------------

def inspect_statusline_confirm(
    surface_id: str,
    now: float,
    current_conv_id: str = "",
) -> tuple[bool, bool]:
    """Return (has_active_confirm, already_applied)."""
    obs = read_json_file(confirm_obs_path(surface_id))
    if not obs or obs.get("pending") is not True:
        return False, False

    obs_ts = obs.get("obsTs")
    obs_ts_f = float(obs_ts) if isinstance(obs_ts, (int, float)) else 0.0
    if obs_ts_f > 0 and (now - obs_ts_f) > PENDING_ASK_TTL_SECS:
        return False, False

    obs_conv = str(obs.get("convId") or "").strip()
    if current_conv_id and obs_conv and obs_conv != current_conv_id:
        return False, False

    confirm = read_json_file(confirm_state_path(surface_id))
    obs_pid = obs.get("ownerPid")
    if obs_pid is None and isinstance(confirm, dict):
        obs_pid = confirm.get("ownerPid")
    if not is_pid_alive(obs_pid):
        return False, False

    cur_owner = find_owning_agy_pid()
    if cur_owner is not None and int(obs_pid) != cur_owner:
        return False, False

    applied = bool(confirm.get("appliedPending")) if isinstance(confirm, dict) else False
    return True, applied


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


def check_needs_pid_heal(conv_id: str, surface_id: str, now: float) -> bool:
    """Return True if a resumed conversation has a dead/stale PID or moved surface."""
    if not conv_id:
        return False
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

    heal_key = f"{conv_id}|{owner_pid}|{surface_id}"
    prev_heal = read_json_file(heal_state_path(surface_id))
    if (
        prev_heal.get("key") == heal_key
        and isinstance(prev_heal.get("ts"), (int, float))
        and (now - float(prev_heal["ts"])) < 5.0
    ):
        return False
    return True


def execute_heal_session(conv_id: str, cwd: str, surface_id: str, emit_prompt_submit: bool) -> bool:
    owner_pid = find_owning_agy_pid()
    if owner_pid is None:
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
    if emit_prompt_submit:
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
    heal_key = f"{conv_id}|{owner_pid}|{surface_id}"
    write_json_atomic(heal_state_path(surface_id), {"key": heal_key, "ts": time.time()})
    return True


# ---------------------------------------------------------------------------
# Tab title & swarm badge helpers
# ---------------------------------------------------------------------------

SWARM_PREFIX_RE = re.compile(r"^⚡\d+\s*·\s*")


def conversation_title(conv_id: str) -> str:
    """Read just the native topic, without waiting for agy's writer or creating a DB."""
    if not conv_id:
        return ""
    try:
        import sqlite3
    except ImportError:
        return ""
    try:
        db = Path.home() / ".gemini/antigravity-cli/conversation_summaries.db"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0)) as conn:
            row = conn.execute(
                "SELECT title FROM conversation_summaries WHERE conversation_id = ?", (conv_id,)
            ).fetchone()
    except (OSError, RuntimeError, sqlite3.Error):
        return ""
    if not row or not isinstance(row[0], str):
        return ""
    title = clean_prompt_title(re.sub(r"[\x00-\x1f\x7f]", " ", row[0]))
    return "" if title.casefold() in {"untitled", "new chat", "new conversation", "antigravity"} else title


def matches_cached_title(workspace_id: str, surface_id: str, previous: str) -> bool:
    """Only replace a cached label if the user hasn't renamed the tab since."""
    if not workspace_id or not surface_id:
        return False
    try:
        result = subprocess.run(
            [resolve_cmux_bin(), "--socket", resolve_socket(), "--json", "--id-format", "both",
             "list-panels", "--workspace", workspace_id],
            capture_output=True, timeout=1, check=True,
        )
        for panel in json.loads(result.stdout)["surfaces"]:
            if surface_id.lower() in (str(panel.get("id")).lower(), str(panel.get("ref")).lower()):
                return SWARM_PREFIX_RE.sub("", panel["title"]) == previous
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return False


def format_tab_title(base_title: str, swarm_count: int) -> str:
    clean = SWARM_PREFIX_RE.sub("", (base_title or "").strip()).strip()
    if swarm_count > 0:
        return f"⚡{swarm_count} · {clean or 'Antigravity'}"
    return clean


def sync_swarm_title(
    workspace_id: str,
    surface_id: str,
    conv_id: str,
    swarm_count: int,
) -> bool:
    key = conv_id or "__default__"
    state = read_json_file(title_state_path(surface_id))
    base_title = str(state.get(key) or "").strip()

    if swarm_count > 0:
        formatted = format_tab_title(base_title, swarm_count)
        args = ["rename-tab", "--surface", surface_id]
        if workspace_id:
            args.extend(["--workspace", workspace_id])
        args.extend(["--title", formatted])
        return run_cmux(args)

    if base_title:
        args = ["rename-tab", "--surface", surface_id]
        if workspace_id:
            args.extend(["--workspace", workspace_id])
        args.extend(["--title", format_tab_title(base_title, 0)])
        return run_cmux(args)

    args = ["tab-action", "--action", "clear_name", "--surface", surface_id]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    return run_cmux(args)


def update_tab_title(
    workspace_id: str,
    surface_id: str,
    conv_id: str,
    prompt: str,
    inv_num: object,
    swarm_count: int = 0,
    force_swarm_sync: bool = False,
    topic: str = "",
) -> bool:
    key = conv_id or "__default__"
    state = read_json_file(title_state_path(surface_id))
    prev_title = str(state.get(key) or "")
    title = topic or prompt
    inner_call = isinstance(inv_num, int) and inv_num > 0
    upgrade = topic or (is_trivial_title(prev_title) and not is_trivial_title(prompt))
    if not title or title == prev_title or (prev_title and (inner_call or not upgrade)):
        if force_swarm_sync:
            return sync_swarm_title(workspace_id, surface_id, conv_id, swarm_count)
        return True
    if prev_title and not matches_cached_title(workspace_id, surface_id, prev_title):
        return True

    args = ["rename-tab", "--surface", surface_id]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    args.extend(["--title", format_tab_title(title, swarm_count)])
    if run_cmux(args):
        state.pop(key, None)
        state[key] = title
        _save_title_state(surface_id, state)
        return True
    return False


def clear_tab_title(workspace_id: str, surface_id: str, conv_id: str) -> bool:
    if conv_id:
        titles = read_json_file(title_state_path(surface_id))
        if conv_id in titles:
            titles.pop(conv_id, None)
            _save_title_state(surface_id, titles)
    args = ["tab-action", "--action", "clear_name", "--surface", surface_id]
    if workspace_id:
        args.extend(["--workspace", workspace_id])
    return run_cmux(args)


def _save_title_state(surface_id: str, state: dict) -> None:
    if len(state) > 60:
        keys = list(state.keys())[-40:]
        state = {k: state[k] for k in keys}
    write_json_atomic(title_state_path(surface_id), state)


# ---------------------------------------------------------------------------
# Action executor & single-writer dispatch
# ---------------------------------------------------------------------------

def _hook_session_is_working(rec: dict) -> bool:
    hook_ev = str(rec.get("hookEventName") or "").strip().lower()
    if hook_ev in ("stop", "sessionend", "notification", "sessionstart"):
        return False
    lifecycle = str(rec.get("agentLifecycle") or "").strip().lower()
    runtime = str(rec.get("runtimeStatus") or "").strip().lower()
    if lifecycle in ("idle", "ended", "needs_input") or runtime in ("idle", "ended", "needs_input"):
        return False
    return (
        runtime == "working"
        or lifecycle in ("running", "working")
        or hook_ev in ("preinvocation", "prompt-submit", "userpromptsubmit")
    )


def has_stuck_fallback_session(surface_id: str) -> bool:
    """Return True if cmux has a surface-keyed phantom fallback session stuck working."""
    if not surface_id:
        return False
    sessions_doc = read_json_file(hook_sessions_path())
    sessions = sessions_doc.get("sessions")
    if not isinstance(sessions, dict):
        return False
    rec = sessions.get(surface_id)
    if not isinstance(rec, dict):
        target = surface_id.strip().lower()
        for k, v in sessions.items():
            if isinstance(k, str) and k.strip().lower() == target and isinstance(v, dict):
                rec = v
                break
    if not isinstance(rec, dict):
        return False
    return _hook_session_is_working(rec)


_FORWARD_METADATA_KEYS = (
    "transcriptPath",
    "transcript_path",
    "modelName",
    "rootConversationId",
    "terminationReason",
    "fullyIdle",
    "notification_type",
    "notificationType",
    "message",
    "title",
    "subtitle",
)


def build_cmux_hook_payload(
    raw_payload: object,
    default_event_name: str,
    fallback_conv_id: str = "",
    fallback_cwd: str = "",
) -> dict:
    """Build a compact, normalized hook payload for `cmux hooks enqueue`.

    Strips large fields (e.g. multi-KB `lastUserInput` or tool payloads) that can
    slow down or choke socket delivery, while guaranteeing `session_id` and
    `conversationId` are populated so cmux never invents a `fallback-*` session.
    """
    src = raw_payload if isinstance(raw_payload, dict) else {}
    conv_id = effective_conv_id(src, prefer_root=False) or fallback_conv_id.strip()
    cwd = str(src.get("cwd") or fallback_cwd or "").strip()
    event_name = str(
        src.get("hookEventName") or src.get("hook_event_name") or default_event_name
    ).strip() or default_event_name

    out: dict = {
        "cwd": cwd,
        "hookEventName": event_name,
        "hook_event_name": event_name,
    }
    if conv_id:
        out["conversationId"] = conv_id
        out["conversation_id"] = conv_id
        out["session_id"] = conv_id

    for key in _FORWARD_METADATA_KEYS:
        val = src.get(key)
        if isinstance(val, (bool, int, float)):
            out[key] = val
        elif isinstance(val, str) and val.strip():
            # Cap any single metadata string (e.g. notification message) to 512 chars.
            out[key] = val[:512]
    return out


def clear_stuck_fallback_session(surface_id: str, cwd: str, pid_env: dict[str, str] | None) -> bool:
    """Emit a session-less Stop to clear a stuck cmux surface-keyed fallback ghost."""
    if not has_stuck_fallback_session(surface_id):
        return False
    return run_cmux(
        ["hooks", "enqueue", "antigravity", "stop"],
        stdin_obj={
            "cwd": cwd,
            "hookEventName": "Stop",
            "hook_event_name": "Stop",
        },
        extra_env=pid_env,
        retries=1,
    )


def execute_action(action: Action, workspace_id: str, surface_id: str) -> bool:
    kind = action.kind
    data = action.data

    if kind == "cmux_session_start":
        compact = build_cmux_hook_payload(
            data.get("payload"),
            "SessionStart",
            fallback_conv_id=str(data.get("convId") or ""),
            fallback_cwd=str(data.get("cwd") or ""),
        )
        return run_cmux(
            ["hooks", "enqueue", "antigravity", "session-start"],
            stdin_obj=compact,
            extra_env=owner_pid_env(),
        )
    if kind == "cmux_prompt_submit":
        compact = build_cmux_hook_payload(
            data.get("payload"),
            "PreInvocation",
            fallback_conv_id=str(data.get("convId") or ""),
            fallback_cwd=str(data.get("cwd") or ""),
        )
        ok = run_cmux(
            ["hooks", "enqueue", "antigravity", "prompt-submit"],
            stdin_obj=compact,
            extra_env=owner_pid_env(),
        )
        if ok and data.get("recordClobber"):
            record_bridge_clobber(
                surface_id,
                str(data.get("clobberSource") or "bridge"),
                str(data.get("convId") or ""),
            )
        return ok
    if kind == "cmux_notification":
        compact = build_cmux_hook_payload(
            data.get("payload"),
            "Notification",
            fallback_conv_id=str(data.get("convId") or ""),
            fallback_cwd=str(data.get("cwd") or ""),
        )
        return run_cmux(
            ["hooks", "enqueue", "antigravity", "notification"],
            stdin_obj=compact,
            extra_env=owner_pid_env(),
            retries=2,
        )
    if kind == "cmux_stop":
        pid_env = owner_pid_env()
        compact = build_cmux_hook_payload(
            data.get("payload"),
            "Stop",
            fallback_conv_id=str(data.get("convId") or ""),
            fallback_cwd=str(data.get("cwd") or ""),
        )
        ok = run_cmux(
            ["hooks", "enqueue", "antigravity", "stop"],
            stdin_obj=compact,
            extra_env=pid_env,
            retries=2,
        )
        clear_stuck_fallback_session(surface_id, str(compact.get("cwd") or ""), pid_env)
        return ok
    if kind == "cmux_session_end":
        pid_env = owner_pid_env()
        compact = build_cmux_hook_payload(
            data.get("payload"),
            "SessionEnd",
            fallback_conv_id=str(data.get("convId") or ""),
            fallback_cwd=str(data.get("cwd") or ""),
        )
        ok = run_cmux(
            ["hooks", "enqueue", "antigravity", "session-end"],
            stdin_obj=compact,
            extra_env=pid_env,
            retries=2,
        )
        clear_stuck_fallback_session(surface_id, str(compact.get("cwd") or ""), pid_env)
        return ok
    if kind == "mark_surface_read":
        return mark_surface_read(workspace_id, surface_id)
    if kind == "promote_statusline_confirm":
        return promote_statusline_confirm(
            surface_id,
            str(data.get("cwd") or ""),
            fallback_conv_id=str(data.get("convId") or ""),
        )
    if kind == "heal_session":
        return execute_heal_session(
            str(data.get("convId") or ""),
            str(data.get("cwd") or ""),
            surface_id,
            emit_prompt_submit=bool(data.get("emitPromptSubmit", True)),
        )
    if kind == "update_tab_title":
        return update_tab_title(
            workspace_id,
            surface_id,
            str(data.get("convId") or ""),
            str(data.get("prompt") or ""),
            data.get("invNum"),
            swarm_count=int(data.get("swarmCount") or 0),
            force_swarm_sync=bool(data.get("forceSwarmSync")),
            topic=str(data.get("topic") or ""),
        )
    if kind == "sync_swarm_title":
        return sync_swarm_title(
            workspace_id,
            surface_id,
            str(data.get("convId") or ""),
            int(data.get("count") or 0),
        )
    if kind == "clear_tab_title":
        return clear_tab_title(workspace_id, surface_id, str(data.get("convId") or ""))
    return False


def dispatch_event(mode: str, payload: dict) -> None:
    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    if not surface_id:
        return

    now = time.time()
    cwd = str(payload.get("cwd") or os.getcwd()).strip()
    subagent = is_subagent_payload(payload)
    root_conv = effective_conv_id(payload, prefer_root=True)
    own_conv = effective_conv_id(payload, prefer_root=False)
    conv_for_checks = root_conv if mode in ("pre-ask", "post-ask") else own_conv

    dl = acquire_dispatch_lock(surface_id)
    if dl is None:
        return
    try:
        raw_prev = read_json_file(stop_state_path(surface_id))
        prev_state = SurfaceState.from_dict(raw_prev, now)

        has_confirm, confirm_applied = (
            inspect_statusline_confirm(surface_id, now, current_conv_id=conv_for_checks)
            if mode in ("pre-invocation", "post-ask", "stop")
            else (False, False)
        )
        needs_heal = (
            check_needs_pid_heal(conv_for_checks, surface_id, now)
            if (mode == "pre-invocation" and not subagent)
            else False
        )
        owner_alive = (
            check_owner_agy_alive(surface_id, raw_prev, prev_state.conv_id or conv_for_checks)
            if mode == "shell-reclaim"
            else False
        )

        # Inner tool invocations and child workers never need a topic lookup.
        lookup_title = not subagent and (
            (mode == "pre-invocation" and not payload.get("invocationNum"))
            or (mode == "stop" and own_conv == prev_state.conv_id)
        )
        ext = ExternalContext(
            now=now,
            cwd=cwd,
            has_statusline_confirm=has_confirm,
            statusline_confirm_applied=confirm_applied,
            needs_pid_heal=needs_heal,
            owner_agy_alive=owner_alive,
            conversation_title=conversation_title(own_conv) if lookup_title else "",
        )
        res = step(prev_state, mode, payload, ext)

        persisted_doc = res.state.to_dict(res.state_extra) if res.persist else None
        if persisted_doc is not None:
            if res.state.phase in ("working", "blocked", "idle"):
                cur_owner = find_owning_agy_pid()
                if cur_owner is not None:
                    persisted_doc["ownerPid"] = cur_owner
                elif (
                    isinstance(raw_prev.get("ownerPid"), int)
                    and not isinstance(raw_prev.get("ownerPid"), bool)
                    and (not prev_state.conv_id or prev_state.conv_id == res.state.conv_id)
                ):
                    persisted_doc["ownerPid"] = raw_prev["ownerPid"]
            elif res.state.phase == "ended":
                persisted_doc.pop("ownerPid", None)
            write_json_atomic(stop_state_path(surface_id), persisted_doc)

        if mode == "shell-reclaim" and res.note == "shell-reclaimed":
            clear_stale_confirm_files(surface_id, now)

        executed: list[str] = []
        stop_delivery_failed = False
        for act in res.actions:
            ok = execute_action(act, workspace_id, surface_id)
            if ok:
                executed.append(f"{act.kind}:ok")
            else:
                reason = _LAST_CMUX_ERR if act.kind.startswith("cmux_") or act.kind in ("mark_surface_read", "sync_swarm_title", "clear_tab_title") else ""
                executed.append(f"{act.kind}:err({reason})" if reason else f"{act.kind}:err")
                if act.kind == "cmux_stop":
                    stop_delivery_failed = True

        if stop_delivery_failed and persisted_doc is not None:
            persisted_doc["stopDeliveryFailed"] = True
            write_json_atomic(stop_state_path(surface_id), persisted_doc)

        trace_in: dict = {}
        if mode == "stop":
            trace_in["fullyIdle"] = payload.get("fullyIdle")
            trace_in["reason"] = payload.get("terminationReason")
        elif mode in ("pre-ask", "post-ask"):
            tc = payload.get("toolCall")
            if isinstance(tc, dict):
                trace_in["toolCallId"] = tc.get("id")
            if payload.get("error"):
                trace_in["error"] = True
        elif mode == "pre-invocation":
            trace_in["invNum"] = payload.get("invocationNum")

        append_trace({
            "ts": round(now, 3),
            "ws": workspace_id[:8],
            "surf": surface_id[:8],
            "mode": mode,
            "conv": (conv_for_checks or res.state.conv_id)[:8],
            "sub": subagent,
            "rawOff": os.environ.get("CMUX_ANTIGRAVITY_HOOKS_DISABLED", "").strip() == "1",
            "in": trace_in,
            "before": prev_state.phase,
            "after": res.state.phase,
            "unread": res.state.unread,
            "asks": len(res.state.pending_asks),
            "workers": len(res.state.active_workers),
            "swarm": displayed_swarm_count(res.state.active_workers, res.state.swarm_active),
            "confirm": has_confirm,
            "actions": executed,
            "note": res.note,
        })
    finally:
        release_dispatch_lock(dl)


def read_payload() -> dict:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "stop-reassert":
        # Legacy worker retired by single-writer gating; exit cleanly.
        return

    payload = read_payload()
    in_cmux = bool(os.environ.get("CMUX_SURFACE_ID", "").strip())
    disabled = os.environ.get("AGY_CMUX_BRIDGE_DISABLED", "").strip() == "1"

    if in_cmux and not disabled and mode in (
        "session-start",
        "pre-invocation",
        "notification",
        "pre-ask",
        "post-ask",
        "stop",
        "session-end",
        "shell-reclaim",
    ):
        dispatch_event(mode, payload)

    if mode == "shell-reclaim":
        return
    if mode == "pre-ask":
        print(json.dumps({"decision": "allow"}))
    else:
        print("{}")


if __name__ == "__main__":
    main()
