#!/usr/bin/env python3
"""Pure, deterministic Finite State Machine for the Antigravity -> cmux bridge.

Zero I/O, zero sleeps, zero subprocess calls. Every side effect is returned as
an explicit Action tuple so the entire transition space can be exhaustively
model-checked and property-tested.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

# Only suppress `Stop` when agy explicitly signals `"fullyIdle": false` AND
# terminated with a safe continuation reason (background tasks, subagents, or
# `/swarm` coordinator `SwarmWait` via `TERMINAL_CUSTOM_HOOK` still running)
# without an error. Omitted `fullyIdle`, `fullyIdle: true`, errors, terminal
# limits, USER_CANCELED, and UNSPECIFIED settle to idle.
STOP_CONTINUE_REASONS = frozenset({
    "NO_TOOL_CALL",
    "EARLY_CONTINUE",
    "CHAINED",
    "INJECTED_RESPONSE",
    "TERMINAL_CUSTOM_HOOK",
})

PENDING_ASK_TTL_SECS = 24 * 3600
MAX_PENDING_ASKS = 64
ACTIVE_WORKER_TTL_SECS = 4 * 3600
MAX_ACTIVE_WORKERS = 64
WORKER_HEARTBEAT_REFRESH_SECS = 60.0

TRIVIAL_PROMPTS = frozenset({
    "hi", "hey", "hello", "yo", "sup", "test", "testing", "ping",
    "ok", "okay", "yes", "no", "y", "n", "sure", "thanks", "thx",
    "continue", "go", "go ahead", "proceed", "retry", "again",
})

VALID_PHASES = frozenset({"none", "working", "blocked", "idle", "ended"})


def is_subagent_payload(payload: dict[str, Any]) -> bool:
    if str(payload.get("parentConversationId") or "").strip():
        return True
    root = str(payload.get("rootConversationId") or "").strip()
    conv = str(payload.get("conversationId") or payload.get("session_id") or "").strip()
    return bool(root and conv and root != conv)


def effective_conv_id(payload: dict[str, Any], prefer_root: bool = False) -> str:
    if prefer_root:
        root = str(payload.get("rootConversationId") or payload.get("parentConversationId") or "").strip()
        if root:
            return root
    return str(payload.get("conversationId") or payload.get("session_id") or "").strip()


def clean_prompt_title(raw: Any) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s or s.startswith("/"):
        return ""
    s = re.sub(r"^[>#*`\-–—:\s]+", "", s).strip()
    if len(s) > 56:
        s = s[:55].rstrip() + "…"
    return s


def is_trivial_title(title: str) -> bool:
    t = title.strip().lower().rstrip(".!?")
    return len(t) <= 4 or t in TRIVIAL_PROMPTS


def prune_pending_asks(raw: object, now: float) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    kept: list[tuple[float, str, dict[str, Any]]] = []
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


def remove_pending_asks_for_conv(
    pending: dict[str, dict[str, Any]],
    conv_id: str,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Remove only asks owned by `conv_id`, preserving sibling/child asks."""
    if not pending:
        return {}, False
    if not conv_id:
        return dict(pending), False
    remaining: dict[str, dict[str, Any]] = {}
    removed_any = False
    for key, info in pending.items():
        owner = str(info.get("convId") or "").strip()
        root = str(info.get("rootConvId") or "").strip()
        if owner == conv_id or (not owner and root == conv_id):
            removed_any = True
        else:
            remaining[key] = info
    return remaining, removed_any


def prune_active_workers(raw: object, now: float) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    kept: list[tuple[float, str]] = []
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        ts_f = float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0
        if ts_f > 0 and now > 0 and (now - ts_f) > ACTIVE_WORKER_TTL_SECS:
            continue
        kept.append((ts_f or now, key.strip()))
    kept.sort(key=lambda item: item[0])
    if len(kept) > MAX_ACTIVE_WORKERS:
        kept = kept[-MAX_ACTIVE_WORKERS:]
    return {k: ts for ts, k in kept}


def displayed_swarm_count(active_workers: dict[str, float], swarm_active: bool) -> int:
    """Return the worker count badge to display (0 = normal single-agent running).

    Multi-worker fan-outs (>=2 active workers) always surface as a swarm; once
    a surface is in swarm mode (either >=2 concurrent workers or coordinator
    parked via `SwarmWait`), a single remaining worker (`1`) stays visible as
    the swarm winds down. A lone non-swarm subagent (e.g. a quick `research`
    lookup) returns 0 so it doesn't falsely rebrand the tab as a swarm.
    """
    n = len(active_workers)
    if n >= 2:
        return n
    if n == 1 and swarm_active:
        return 1
    return 0


@dataclass(frozen=True)
class SurfaceState:
    phase: str = "none"
    conv_id: str = ""
    pending_asks: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_event: str = ""
    ts: float = 0.0
    unread: bool = False
    active_workers: dict[str, float] = field(default_factory=dict)
    swarm_active: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, now: float) -> "SurfaceState":
        if not isinstance(raw, dict) or not raw:
            return cls()
        phase = str(raw.get("phase") or "").strip()
        if phase not in VALID_PHASES:
            ev = str(raw.get("event") or "").strip()
            if raw.get("askPending") or raw.get("pendingAsks"):
                phase = "blocked"
            elif ev == "PreInvocation":
                phase = "working"
            elif ev == "Stop":
                phase = "idle"
            elif ev == "SessionEnd":
                phase = "ended"
            else:
                phase = "none"
        pending = prune_pending_asks(raw.get("pendingAsks"), now)
        workers = prune_active_workers(raw.get("activeWorkers"), now)
        swarm_active = bool(raw.get("swarmActive"))
        if phase not in ("working", "blocked"):
            workers = {}
            swarm_active = False
        ts_raw = raw.get("ts")
        ts_val = float(ts_raw) if isinstance(ts_raw, (int, float)) else 0.0
        unread_val = bool(raw.get("unread"))
        return cls(
            phase=phase,
            conv_id=str(raw.get("convId") or "").strip(),
            pending_asks=pending,
            last_event=str(raw.get("event") or "").strip(),
            ts=ts_val,
            unread=unread_val,
            active_workers=workers,
            swarm_active=swarm_active,
        )

    def to_dict(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "phase": self.phase,
            "event": self.last_event,
            "convId": self.conv_id,
            "pendingAsks": self.pending_asks,
            "askPending": bool(self.pending_asks),
            "unread": self.unread,
            "activeWorkers": self.active_workers,
            "swarmActive": self.swarm_active,
            "swarmCount": displayed_swarm_count(self.active_workers, self.swarm_active),
            "ts": self.ts,
        }
        if extra:
            doc.update(extra)
        return doc


@dataclass(frozen=True)
class ExternalContext:
    now: float
    cwd: str = ""
    has_statusline_confirm: bool = False
    statusline_confirm_applied: bool = False
    needs_pid_heal: bool = False
    owner_agy_alive: bool = False
    conversation_title: str = ""


@dataclass(frozen=True)
class Action:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TransitionResult:
    state: SurfaceState
    actions: tuple[Action, ...]
    note: str = ""
    persist: bool = True
    state_extra: dict[str, Any] = field(default_factory=dict)


def step(
    state: SurfaceState,
    mode: str,
    payload: dict[str, Any],
    ext: ExternalContext,
) -> TransitionResult:
    """Compute the next SurfaceState and exact list of cmux Actions.

    Modes:
      - session-start
      - pre-invocation
      - notification
      - pre-ask
      - post-ask
      - stop
      - session-end
      - shell-reclaim
    """
    now = ext.now
    subagent = is_subagent_payload(payload)
    # Only a root start or invocation may take ownership of a reused surface.
    # A delayed callback must not revive an ended session or clear a newer gate.
    root = effective_conv_id(payload, prefer_root=True)
    if mode in ("stop", "notification", "pre-ask", "post-ask") and (
        not subagent or mode in ("pre-ask", "post-ask")
    ):
        if state.conv_id and root and root != state.conv_id:
            return TransitionResult(state=state, actions=(), note="stale-root", persist=False)
        if state.phase == "ended":
            return TransitionResult(state=state, actions=(), note="after-end", persist=False)
        if mode == "post-ask" and state.last_event == "Stop" and not state.pending_asks:
            return TransitionResult(state=state, actions=(), note="answer-after-stop", persist=False)

    pending = prune_pending_asks(state.pending_asks, now)
    if mode == "pre-invocation" and not subagent and root and state.conv_id and root != state.conv_id:
        pending = {}
    prev_displayed = displayed_swarm_count(state.active_workers, state.swarm_active)
    workers = prune_active_workers(state.active_workers, now) if state.phase in ("working", "blocked") else {}
    swarm_active = state.swarm_active if state.phase in ("working", "blocked") else False

    # ------------------------------------------------------------------
    # 1. PreAsk (allowed for both root and child subagents)
    # ------------------------------------------------------------------
    if mode == "pre-ask":
        own_conv = effective_conv_id(payload, prefer_root=False)
        root_conv = effective_conv_id(payload, prefer_root=True)
        tool_call = payload.get("toolCall")
        if not root_conv and not isinstance(tool_call, dict):
            return TransitionResult(state=state, actions=(), note="pre-ask-empty", persist=False)

        tool_call_id = ""
        question = ""
        if isinstance(tool_call, dict):
            tool_call_id = str(tool_call.get("id") or "").strip()
            args = tool_call.get("args")
            if isinstance(args, dict):
                questions = args.get("questions")
                if isinstance(questions, list) and questions and isinstance(questions[0], dict):
                    question = str(questions[0].get("question") or "").strip()

        new_pending = dict(pending)
        ask_key = tool_call_id or f"conv:{own_conv or root_conv}"
        new_pending[ask_key] = {
            "convId": own_conv,
            "rootConvId": root_conv,
            "ts": now,
        }
        new_pending = prune_pending_asks(new_pending, now)

        notif_payload = {
            "conversationId": root_conv,
            "session_id": root_conv,
            "cwd": ext.cwd,
            "hookEventName": "Notification",
            "hook_event_name": "Notification",
            "notification_type": "permission_prompt",
            "notificationType": "permission_prompt",
            "message": question or "Waiting for your answer",
        }
        next_state = SurfaceState(
            phase="blocked",
            conv_id=root_conv or state.conv_id,
            pending_asks=new_pending,
            last_event="PreAsk",
            ts=now,
            unread=True,
            active_workers=workers,
            swarm_active=swarm_active,
        )
        return TransitionResult(
            state=next_state,
            actions=(Action("cmux_notification", {"payload": notif_payload}),),
            note="ask-opened",
            state_extra={"toolCallId": tool_call_id},
        )

    # ------------------------------------------------------------------
    # 2. PostAsk (allowed for both root and child subagents)
    # ------------------------------------------------------------------
    if mode == "post-ask":
        own_conv = effective_conv_id(payload, prefer_root=False)
        root_conv = effective_conv_id(payload, prefer_root=True)
        tool_call = payload.get("toolCall")
        if not root_conv and not isinstance(tool_call, dict):
            return TransitionResult(state=state, actions=(), note="post-ask-empty", persist=False)

        tool_call_id = ""
        if isinstance(tool_call, dict):
            tool_call_id = str(tool_call.get("id") or "").strip()

        new_pending = dict(pending)
        if tool_call_id:
            ask = new_pending.get(tool_call_id)
            if ask and own_conv and ask.get("convId") and own_conv != ask["convId"]:
                return TransitionResult(state=state, actions=(), note="wrong-ask-owner", persist=False)
            new_pending.pop(tool_call_id, None)
        else:
            new_pending, _ = remove_pending_asks_for_conv(new_pending, own_conv or root_conv)

        # Another correlated ask is still open -> preserve Ruby attention.
        if new_pending:
            next_state = SurfaceState(
                phase="blocked",
                conv_id=root_conv or state.conv_id,
                pending_asks=new_pending,
                last_event="PostAsk",
                ts=now,
                unread=True,
                active_workers=workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(state=next_state, actions=(), note="ask-still-pending")

        # An active statusline tool confirmation owns Ruby -> keep blocked.
        if ext.has_statusline_confirm:
            actions: list[Action] = []
            if not ext.statusline_confirm_applied:
                actions.append(Action("promote_statusline_confirm", {
                    "cwd": ext.cwd,
                    "convId": root_conv or state.conv_id,
                }))
            next_state = SurfaceState(
                phase="blocked",
                conv_id=root_conv or state.conv_id,
                pending_asks={},
                last_event="PostAsk",
                ts=now,
                unread=True,
                active_workers=workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(state=next_state, actions=tuple(actions), note="ask-handed-to-confirm")

        # Tool errored / cancelled -> clear unread without synthesizing `working`.
        if payload.get("error"):
            err_actions: list[Action] = [Action("mark_surface_read")]
            if prev_displayed > 0:
                err_actions.append(Action("sync_swarm_title", {
                    "convId": root_conv or state.conv_id,
                    "count": 0,
                }))
            next_state = SurfaceState(
                phase="idle",
                conv_id=root_conv or state.conv_id,
                pending_asks={},
                last_event="PostAsk",
                ts=now,
                unread=False,
                active_workers={},
                swarm_active=False,
            )
            return TransitionResult(
                state=next_state,
                actions=tuple(err_actions),
                note="ask-cancelled",
            )

        resume_payload = {
            "conversationId": root_conv or state.conv_id,
            "session_id": root_conv or state.conv_id,
            "cwd": ext.cwd,
            "hookEventName": "PreInvocation",
            "hook_event_name": "PreInvocation",
        }
        next_state = SurfaceState(
            phase="working",
            conv_id=root_conv or state.conv_id,
            pending_asks={},
            last_event="PostAsk",
            ts=now,
            unread=False,
            active_workers=workers,
            swarm_active=swarm_active,
        )
        return TransitionResult(
            state=next_state,
            actions=(
                Action("mark_surface_read"),
                Action("cmux_prompt_submit", {
                    "payload": resume_payload,
                    "recordClobber": True,
                    "clobberSource": "post-ask",
                    "convId": root_conv or state.conv_id,
                }),
            ),
            note="ask-resolved-resume",
        )

    # ------------------------------------------------------------------
    # Subagent non-ask hooks: NEVER mutate root phase, conv_id, pending_asks,
    # or unread, and NEVER emit cmux lifecycle hooks. Only track active worker
    # count for the live root conversation while root is working/blocked.
    # ------------------------------------------------------------------
    if subagent:
        if state.phase not in ("working", "blocked"):
            return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

        own_conv = effective_conv_id(payload, prefer_root=False)
        root_conv = effective_conv_id(payload, prefer_root=True)
        if not own_conv or (state.conv_id and own_conv == state.conv_id):
            return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)
        if state.conv_id and root_conv and root_conv != state.conv_id:
            return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

        target_root = state.conv_id or root_conv

        if mode == "pre-invocation":
            prev_ts = workers.get(own_conv)
            if prev_ts is not None and (now - prev_ts) < WORKER_HEARTBEAT_REFRESH_SECS:
                next_displayed = displayed_swarm_count(workers, swarm_active)
                if next_displayed == prev_displayed:
                    return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

            new_workers = dict(workers)
            new_workers[own_conv] = now
            new_workers = prune_active_workers(new_workers, now)
            new_swarm_active = swarm_active or (len(new_workers) >= 2)
            next_displayed = displayed_swarm_count(new_workers, new_swarm_active)
            sub_actions: tuple[Action, ...] = (
                (Action("sync_swarm_title", {"convId": target_root, "count": next_displayed}),)
                if next_displayed != prev_displayed
                else ()
            )
            next_state = SurfaceState(
                phase=state.phase,
                conv_id=state.conv_id,
                pending_asks=pending,
                last_event=state.last_event,
                ts=state.ts,
                unread=state.unread,
                active_workers=new_workers,
                swarm_active=new_swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=sub_actions,
                note="subagent-worker-active" if prev_ts is None else "subagent-worker-heartbeat",
                persist=True,
            )

        if mode == "stop":
            sub_reason = str(payload.get("terminationReason") or "").strip()
            sub_bg_active = payload.get("fullyIdle") is False and not bool(payload.get("error"))
            if sub_bg_active and sub_reason in STOP_CONTINUE_REASONS:
                # Worker yielded mid-turn for its own background command -> still running.
                prev_ts = workers.get(own_conv)
                if prev_ts is not None and (now - prev_ts) < WORKER_HEARTBEAT_REFRESH_SECS:
                    return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)
                if prev_ts is None:
                    return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)
                new_workers = dict(workers)
                new_workers[own_conv] = now
                next_state = SurfaceState(
                    phase=state.phase,
                    conv_id=state.conv_id,
                    pending_asks=pending,
                    last_event=state.last_event,
                    ts=state.ts,
                    unread=state.unread,
                    active_workers=new_workers,
                    swarm_active=swarm_active,
                )
                return TransitionResult(
                    state=next_state,
                    actions=(),
                    note="subagent-worker-yield",
                    persist=True,
                )

            if own_conv not in workers:
                return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

            new_workers = dict(workers)
            new_workers.pop(own_conv, None)
            next_displayed = displayed_swarm_count(new_workers, swarm_active)
            sub_actions = (
                (Action("sync_swarm_title", {"convId": target_root, "count": next_displayed}),)
                if next_displayed != prev_displayed
                else ()
            )
            next_state = SurfaceState(
                phase=state.phase,
                conv_id=state.conv_id,
                pending_asks=pending,
                last_event=state.last_event,
                ts=state.ts,
                unread=state.unread,
                active_workers=new_workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=sub_actions,
                note="subagent-worker-done",
                persist=True,
            )

        if mode == "session-end":
            if own_conv not in workers:
                return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)
            new_workers = dict(workers)
            new_workers.pop(own_conv, None)
            next_displayed = displayed_swarm_count(new_workers, swarm_active)
            sub_actions = (
                (Action("sync_swarm_title", {"convId": target_root, "count": next_displayed}),)
                if next_displayed != prev_displayed
                else ()
            )
            next_state = SurfaceState(
                phase=state.phase,
                conv_id=state.conv_id,
                pending_asks=pending,
                last_event=state.last_event,
                ts=state.ts,
                unread=state.unread,
                active_workers=new_workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=sub_actions,
                note="subagent-worker-ended",
                persist=True,
            )

        return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

    conv_id = effective_conv_id(payload)

    # ------------------------------------------------------------------
    # 3. SessionStart (root only)
    # ------------------------------------------------------------------
    if mode == "session-start":
        start_actions: list[Action] = []
        if prev_displayed > 0:
            start_actions.append(Action("sync_swarm_title", {"convId": state.conv_id or conv_id, "count": 0}))
        start_actions.append(Action("cmux_session_start", {"payload": payload}))
        next_state = SurfaceState(
            phase="idle",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="SessionStart",
            ts=now,
            unread=False,
            active_workers={},
            swarm_active=False,
        )
        return TransitionResult(
            state=next_state,
            actions=tuple(start_actions),
            note="session-started",
        )

    # ------------------------------------------------------------------
    # 4. PreInvocation (root only)
    # ------------------------------------------------------------------
    if mode == "pre-invocation":
        remaining_asks, _ = remove_pending_asks_for_conv(pending, conv_id)
        actions = []
        prompt = clean_prompt_title(payload.get("lastUserInput") or "")
        inv_num = payload.get("invocationNum")

        same_active_conv = (
            state.phase in ("working", "blocked")
            and (not conv_id or not state.conv_id or conv_id == state.conv_id)
        )
        next_workers = workers if same_active_conv else {}
        next_swarm_active = swarm_active if same_active_conv else False
        next_displayed = displayed_swarm_count(next_workers, next_swarm_active)

        title_action = None
        if prompt or ext.conversation_title:
            title_action = Action("update_tab_title", {
                "convId": conv_id,
                "prompt": prompt,
                "topic": ext.conversation_title,
                "invNum": inv_num,
                "swarmCount": next_displayed,
                "forceSwarmSync": next_displayed != prev_displayed,
            })
        elif next_displayed != prev_displayed:
            title_action = Action("sync_swarm_title", {"convId": conv_id or state.conv_id, "count": next_displayed})

        # Keep Ruby intact when a child ask or statusline tool confirmation is open.
        if remaining_asks or ext.has_statusline_confirm:
            if ext.needs_pid_heal:
                actions.append(Action("heal_session", {"convId": conv_id, "cwd": ext.cwd, "emitPromptSubmit": False}))
            if ext.has_statusline_confirm and not ext.statusline_confirm_applied:
                actions.append(Action("promote_statusline_confirm", {"cwd": ext.cwd, "convId": conv_id}))
            if title_action:
                actions.append(title_action)
            next_state = SurfaceState(
                phase="blocked",
                conv_id=conv_id or state.conv_id,
                pending_asks=remaining_asks,
                last_event="PreInvocation",
                ts=now,
                unread=True if (remaining_asks or ext.has_statusline_confirm) else state.unread,
                active_workers=next_workers,
                swarm_active=next_swarm_active,
            )
            return TransitionResult(state=next_state, actions=tuple(actions), note="pre-invocation-preserved-blocked")

        if state.unread:
            actions.append(Action("mark_surface_read"))
        if ext.needs_pid_heal:
            actions.append(Action("heal_session", {"convId": conv_id, "cwd": ext.cwd, "emitPromptSubmit": True}))
        else:
            actions.append(Action("cmux_prompt_submit", {
                "payload": payload,
                "recordClobber": False,
                "convId": conv_id,
            }))
        if title_action:
            actions.append(title_action)

        next_state = SurfaceState(
            phase="working",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="PreInvocation",
            ts=now,
            unread=False,
            active_workers=next_workers,
            swarm_active=next_swarm_active,
        )
        return TransitionResult(state=next_state, actions=tuple(actions), note="pre-invocation-working")

    # ------------------------------------------------------------------
    # 5. Notification (root only)
    # ------------------------------------------------------------------
    if mode == "notification":
        next_phase = state.phase
        notif_type = str(payload.get("notificationType") or payload.get("notification_type") or "").strip().lower()
        if notif_type in ("permission_prompt", "elicitation_dialog"):
            next_phase = "blocked"
        next_state = SurfaceState(
            phase=next_phase,
            conv_id=conv_id or state.conv_id,
            pending_asks=pending,
            last_event="Notification",
            ts=now,
            unread=True,
            active_workers=workers if next_phase in ("working", "blocked") else {},
            swarm_active=swarm_active if next_phase in ("working", "blocked") else False,
        )
        return TransitionResult(
            state=next_state,
            actions=(Action("cmux_notification", {"payload": payload}),),
            note="notification-forwarded",
        )

    # ------------------------------------------------------------------
    # 6. Stop / turn-completion (root only, SINGLE-WRITER GATED!)
    # ------------------------------------------------------------------
    if mode == "stop":
        remaining_asks, had_own_ask = remove_pending_asks_for_conv(pending, conv_id)
        termination_reason = str(payload.get("terminationReason") or "").strip()
        is_bg_active = payload.get("fullyIdle") is False
        has_error = bool(payload.get("error"))
        extra = {
            "fullyIdle": payload.get("fullyIdle"),
            "terminationReason": termination_reason,
            "keys": sorted(str(k) for k in payload.keys()),
        }

        # Guard A: Child subagent ask still open -> NEVER stop cmux.
        if remaining_asks:
            next_state = SurfaceState(
                phase="blocked",
                conv_id=conv_id or state.conv_id,
                pending_asks=remaining_asks,
                last_event="StopSuppressed",
                ts=now,
                unread=True,
                active_workers=workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=(),
                note="stop-suppressed-child-ask",
                state_extra=extra,
            )

        # Guard B: Live statusline tool confirmation open -> NEVER stop cmux.
        if ext.has_statusline_confirm:
            actions = []
            if not ext.statusline_confirm_applied:
                actions.append(Action("promote_statusline_confirm", {"cwd": ext.cwd, "convId": conv_id}))
            next_state = SurfaceState(
                phase="blocked",
                conv_id=conv_id or state.conv_id,
                pending_asks={},
                last_event="StopSuppressed",
                ts=now,
                unread=True,
                active_workers=workers,
                swarm_active=swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=tuple(actions),
                note="stop-suppressed-statusline-confirm",
                state_extra=extra,
            )

        # Guard C: Intermediate turn yield (`fullyIdle: false` + safe continuation
        # reason such as NO_TOOL_CALL or `/swarm` SwarmWait TERMINAL_CUSTOM_HOOK,
        # with no error) -> SUPPRESS completely. cmux never sees Stop, never
        # flashes blue, never writes agent.turn.completed, never orphans w.unread.
        if is_bg_active and not has_error and termination_reason in STOP_CONTINUE_REASONS:
            actions = []
            if had_own_ask or state.unread:
                actions.append(Action("mark_surface_read"))
            next_swarm_active = (
                swarm_active
                or (termination_reason == "TERMINAL_CUSTOM_HOOK")
                or (len(workers) >= 2)
            )
            next_displayed = displayed_swarm_count(workers, next_swarm_active)
            if next_displayed != prev_displayed:
                actions.append(Action("sync_swarm_title", {"convId": conv_id or state.conv_id, "count": next_displayed}))
            next_state = SurfaceState(
                phase="working",
                conv_id=conv_id or state.conv_id,
                pending_asks={},
                last_event="StopSuppressed",
                ts=now,
                unread=False,
                active_workers=workers,
                swarm_active=next_swarm_active,
            )
            return TransitionResult(
                state=next_state,
                actions=tuple(actions),
                note="stop-suppressed-fully-idle-false",
                state_extra=extra,
            )

        # Genuine idle turn completion -> forward Stop to cmux once.
        actions = []
        if had_own_ask:
            actions.append(Action("mark_surface_read"))
        if prev_displayed > 0 and not ext.conversation_title:
            actions.append(Action("sync_swarm_title", {"convId": conv_id or state.conv_id, "count": 0}))
        actions.append(Action("cmux_stop", {"payload": payload}))
        # The native title may only become available during the first turn.
        if ext.conversation_title:
            actions.append(Action("update_tab_title", {
                "convId": conv_id,
                "topic": ext.conversation_title,
                "forceSwarmSync": prev_displayed > 0,
            }))
        next_state = SurfaceState(
            phase="idle",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="Stop",
            ts=now,
            unread=True,
            active_workers={},
            swarm_active=False,
        )
        return TransitionResult(
            state=next_state,
            actions=tuple(actions),
            note="stop-forwarded-idle",
            state_extra=extra,
        )

    # ------------------------------------------------------------------
    # 7. SessionEnd (root only, guarded against stale session overwrite)
    # ------------------------------------------------------------------
    if mode == "session-end":
        if conv_id and state.conv_id and conv_id != state.conv_id:
            return TransitionResult(
                state=state,
                actions=(),
                note="session-end-ignored-stale-conv",
                persist=False,
            )
        end_conv = conv_id or state.conv_id
        remaining_asks, _ = remove_pending_asks_for_conv(pending, end_conv)
        end_actions: list[Action] = [
            Action("cmux_session_end", {"payload": payload, "convId": end_conv, "cwd": ext.cwd}),
            Action("clear_tab_title", {"convId": end_conv}),
        ]
        if state.unread or state.phase == "blocked":
            end_actions.append(Action("mark_surface_read"))
        next_state = SurfaceState(
            phase="ended",
            conv_id=end_conv,
            pending_asks=remaining_asks,
            last_event="SessionEnd",
            ts=now,
            unread=False,
            active_workers={},
            swarm_active=False,
        )
        return TransitionResult(
            state=next_state,
            actions=tuple(end_actions),
            note="session-ended",
        )

    # ------------------------------------------------------------------
    # 8. ShellReclaim (interactive zsh precmd regained the PTY after an
    #    ungraceful agy exit without SessionEnd, e.g. Ctrl+C / Ctrl+D / crash)
    # ------------------------------------------------------------------
    if mode == "shell-reclaim":
        if ext.owner_agy_alive:
            return TransitionResult(
                state=state,
                actions=(),
                note="shell-reclaim-owner-alive",
                persist=False,
            )
        if state.phase in ("none", "ended"):
            return TransitionResult(
                state=state,
                actions=(),
                note="shell-reclaim-noop",
                persist=False,
            )
        reclaim_conv = state.conv_id or conv_id
        reclaim_payload = {
            "conversationId": reclaim_conv,
            "conversation_id": reclaim_conv,
            "session_id": reclaim_conv,
            "cwd": ext.cwd,
            "hookEventName": "SessionEnd",
            "hook_event_name": "SessionEnd",
        }
        reclaim_actions: list[Action] = [
            Action("cmux_session_end", {"payload": reclaim_payload, "convId": reclaim_conv, "cwd": ext.cwd}),
            Action("clear_tab_title", {"convId": reclaim_conv}),
        ]
        if state.unread or state.phase == "blocked":
            reclaim_actions.append(Action("mark_surface_read"))
        next_state = SurfaceState(
            phase="ended",
            conv_id=reclaim_conv,
            pending_asks={},
            last_event="SessionEnd",
            ts=now,
            unread=False,
            active_workers={},
            swarm_active=False,
        )
        return TransitionResult(
            state=next_state,
            actions=tuple(reclaim_actions),
            note="shell-reclaimed",
        )

    return TransitionResult(state=state, actions=(), note=f"unknown-mode:{mode}", persist=False)
