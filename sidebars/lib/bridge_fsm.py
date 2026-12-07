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
# terminated with a safe continuation reason (background tasks / subagents
# still running). Omitted `fullyIdle`, `fullyIdle: true`, terminal limits,
# errors, USER_CANCELED, TERMINAL_CUSTOM_HOOK, and UNSPECIFIED settle to idle.
STOP_CONTINUE_REASONS = frozenset({
    "NO_TOOL_CALL",
    "EARLY_CONTINUE",
    "CHAINED",
    "INJECTED_RESPONSE",
})

PENDING_ASK_TTL_SECS = 24 * 3600
MAX_PENDING_ASKS = 64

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
        root = str(payload.get("rootConversationId") or "").strip()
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


@dataclass(frozen=True)
class SurfaceState:
    phase: str = "none"
    conv_id: str = ""
    pending_asks: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_event: str = ""
    ts: float = 0.0
    unread: bool = False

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
        )

    def to_dict(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "phase": self.phase,
            "event": self.last_event,
            "convId": self.conv_id,
            "pendingAsks": self.pending_asks,
            "askPending": bool(self.pending_asks),
            "unread": self.unread,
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
    """
    now = ext.now
    subagent = is_subagent_payload(payload)
    pending = prune_pending_asks(state.pending_asks, now)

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
            )
            return TransitionResult(state=next_state, actions=tuple(actions), note="ask-handed-to-confirm")

        # Tool errored / cancelled -> clear unread without synthesizing `working`.
        if payload.get("error"):
            next_state = SurfaceState(
                phase="idle",
                conv_id=root_conv or state.conv_id,
                pending_asks={},
                last_event="PostAsk",
                ts=now,
                unread=False,
            )
            return TransitionResult(
                state=next_state,
                actions=(Action("mark_surface_read"),),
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
    # All remaining lifecycle hooks are ROOT-ONLY. Subagents are strictly
    # isolated and must never mutate root phase, unread, title, or cmux.
    # ------------------------------------------------------------------
    if subagent:
        return TransitionResult(state=state, actions=(), note="ignored-subagent", persist=False)

    conv_id = effective_conv_id(payload)

    # ------------------------------------------------------------------
    # 3. SessionStart (root only)
    # ------------------------------------------------------------------
    if mode == "session-start":
        next_state = SurfaceState(
            phase="idle",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="SessionStart",
            ts=now,
            unread=False,
        )
        return TransitionResult(
            state=next_state,
            actions=(Action("cmux_session_start", {"payload": payload}),),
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

        # Keep Ruby intact when a child ask or statusline tool confirmation is open.
        if remaining_asks or ext.has_statusline_confirm:
            if ext.needs_pid_heal:
                actions.append(Action("heal_session", {"convId": conv_id, "cwd": ext.cwd, "emitPromptSubmit": False}))
            if ext.has_statusline_confirm and not ext.statusline_confirm_applied:
                actions.append(Action("promote_statusline_confirm", {"cwd": ext.cwd, "convId": conv_id}))
            if prompt:
                actions.append(Action("update_tab_title", {"convId": conv_id, "prompt": prompt, "invNum": inv_num}))
            next_state = SurfaceState(
                phase="blocked",
                conv_id=conv_id or state.conv_id,
                pending_asks=remaining_asks,
                last_event="PreInvocation",
                ts=now,
                unread=True if (remaining_asks or ext.has_statusline_confirm) else state.unread,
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
        if prompt:
            actions.append(Action("update_tab_title", {"convId": conv_id, "prompt": prompt, "invNum": inv_num}))

        next_state = SurfaceState(
            phase="working",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="PreInvocation",
            ts=now,
            unread=False,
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
            )
            return TransitionResult(
                state=next_state,
                actions=tuple(actions),
                note="stop-suppressed-statusline-confirm",
                state_extra=extra,
            )

        # Guard C: Intermediate turn yield (`fullyIdle: false` + continuation reason)
        # -> SUPPRESS completely. cmux never sees Stop, never flashes blue,
        # never writes agent.turn.completed, never orphans w.unread.
        if is_bg_active and termination_reason in STOP_CONTINUE_REASONS:
            actions = []
            if had_own_ask or state.unread:
                actions.append(Action("mark_surface_read"))
            next_state = SurfaceState(
                phase="working",
                conv_id=conv_id or state.conv_id,
                pending_asks={},
                last_event="StopSuppressed",
                ts=now,
                unread=False,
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
        actions.append(Action("cmux_stop", {"payload": payload}))
        next_state = SurfaceState(
            phase="idle",
            conv_id=conv_id or state.conv_id,
            pending_asks={},
            last_event="Stop",
            ts=now,
            unread=True,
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
        remaining_asks, _ = remove_pending_asks_for_conv(pending, conv_id)
        next_state = SurfaceState(
            phase="ended",
            conv_id=conv_id or state.conv_id,
            pending_asks=remaining_asks,
            last_event="SessionEnd",
            ts=now,
            unread=False,
        )
        return TransitionResult(
            state=next_state,
            actions=(
                Action("cmux_session_end", {"payload": payload}),
                Action("clear_tab_title", {"convId": conv_id}),
            ),
            note="session-ended",
        )

    return TransitionResult(state=state, actions=(), note=f"unknown-mode:{mode}", persist=False)
