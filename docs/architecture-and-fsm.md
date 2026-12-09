# Antigravity → cmux Architecture, Surface FSM & Complexity Reduction

![Single-Writer Architecture & Surface FSM](../assets/architecture-fsm.svg)

---

## 1. Why the Old Architecture Kept Producing Ghost Badges & Misattributed `done` Rows

In the original setup, **two independent hook handlers** ran in parallel on every Antigravity (`agy`) lifecycle event:

1. **cmux's raw `"cmux"` hook** in `~/.gemini/config/hooks.json` forwarded `Stop` directly to `cmux hooks enqueue antigravity stop` — even when Antigravity was only yielding an intermediate turn (`"fullyIdle": false`) while background subagents were still running.
2. **`flight-strips-bridge`** ran in parallel, slept `350ms` in a detached `stop-reassert` worker, and tried to undo the damage by sending `prompt-submit` + `mark-notification-read`.

That created an **unfixable race** because `cmux` maintains **two separate unread stores**:
- `NotificationStore` (cleared by `cmux mark-notification-read`), and
- `unreadAgentAttentionIDsBySurface` (set by `agent.turn.completed` on `Stop`, **not** cleared by `mark-notification-read`).

So even after `stop-reassert` flipped the running pane back to amber `running`, cmux kept an orphaned `w.unread = 1` on the workspace. Then `flight-strips.js`'s `unreadHighlightAgent` fallback saw `w.unread > 0` with no `tab.hasUnread === true`, hunted for the most recently active `idle` agent in the workspace, and pinned blue `done · 14h` onto an unrelated pane that hadn't moved in hours.

```mermaid
sequenceDiagram
    participant AGY as agy (active pane)
    participant RAW as raw "cmux" hook (DELETED)
    participant OLD as old bridge (stop-reassert)
    participant CMUX as cmux unread stores
    participant UI as flight-strips.js (old)

    AGY->>RAW: Stop (fullyIdle: false, NO_TOOL_CALL)
    AGY->>OLD: Stop (fullyIdle: false, NO_TOOL_CALL)
    RAW->>CMUX: hooks enqueue stop (sets agent.turn.completed + w.unread=1)
    Note over OLD: sleeps 350ms...
    OLD->>CMUX: hooks enqueue prompt-submit (pane back to working)
    Note over CMUX: w.unread stays 1, all tab.hasUnread=false!
    CMUX->>UI: workspace(unread=1, pane1=working, pane3=idle 14h)
    UI-->>UI: unreadHighlightAgent hijacks pane3 → "done · 14h"
```

---

## 2. How the Single-Writer Architecture Works Now

Instead of letting a second writer mutate cmux and trying to patch over it 350ms later, we made **`agy-cmux-bridge.py` the sole writer** for Antigravity hooks:

- `export CMUX_ANTIGRAVITY_HOOKS_DISABLED=1` in `~/.zshrc` stops cmux's `agy` launcher wrapper from auto-reinjecting `"cmux"` into `~/.gemini/config/hooks.json` and silences any raw cmux hooks.
- `~/.gemini/config/hooks.json` routes all 8 Antigravity hooks (`SessionStart`, `PreInvocation`, `Notification`, `PreToolUse(ask_question)`, `PostToolUse(ask_question)`, `Stop`, `turn-completion`, `SessionEnd`) exclusively to `agy-cmux-bridge.py`.
- Inside `run_cmux()`, the bridge strips `CMUX_ANTIGRAVITY_HOOKS_DISABLED` from the child process environment so **only gated, validated events** pass through to cmux. (To disable the bridge itself, set `AGY_CMUX_BRIDGE_DISABLED=1`.)
- Every hook call acquires a per-surface `fcntl.flock` (`dispatch.lock`), loads `SurfaceState`, runs the pure zero-I/O `lib/bridge_fsm.step()`, persists the new state atomically, executes the exact returned `Action` tuple, and appends a 1-line JSONL record to `~/.cache/cmux-agy/trace.jsonl` (including `"rawOff": true/false` to flag any pre-install pane missing `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1`).
- **Defense-in-depth for pre-install panes, `cmux.app` GUI restarts & silent `Esc` cancels:** Because `cmux.app` does not inherit `~/.zshrc`, a restart or pre-install shell can occasionally re-inject `"cmux"` into `~/.gemini/config/hooks.json`. While all new shells ignore it via `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1`, `sidebars/agy-statusline.py` also self-heals `task_count > 0` whenever cmux's session store marks the conversation `Stop`/`idle` (and settles silently cancelled tasks back to `stop` after the grace window, while always yielding priority to Ruby Red confirmations and `ask_question`). Likewise, because `agy` does not emit a `Stop` hook when the user cancels a turn with `Esc`, `sidebars/agy-statusline.py` detects foreground `PreInvocation`/`PostAsk` working turns that drop back to `agent_state == "idle"` with `task_count == 0` (strictly excluding `StopSuppressed`/`SwarmWait`, active swarm/subagent workers, and open asks/confirmations) and settles cmux + `stop-<surface>.json` cleanly to `idle` after the grace window.

```mermaid
flowchart LR
    AGY["agy CLI (all 8 hooks)"] --> LOCK["flock(dispatch.lock)"]
    LOCK --> FSM["lib/bridge_fsm.step()<br/>Pure zero-I/O FSM"]
    FSM -->|suppressed| ZERO["0 cmux calls<br/>(fullyIdle:false / subagent / Ruby open)"]
    FSM -->|actions| EXEC["Action Executor<br/>(strips CMUX_ANTIGRAVITY_HOOKS_DISABLED)"]
    EXEC --> CMUX["cmux socket"]
    FSM --> TRACE["~/.cache/cmux-agy/trace.jsonl<br/>(auto-rotates at 256 KB)"]
    CMUX --> UI["flight-strips.js<br/>(attn iff tab.hasUnread && w.unread > 0)"]
```

```mermaid
sequenceDiagram
    participant AGY as agy (active pane)
    participant BR as agy-cmux-bridge + bridge_fsm
    participant CMUX as cmux
    participant UI as flight-strips.js

    AGY->>BR: Stop (fullyIdle: false, NO_TOOL_CALL)
    Note over BR: Guard C: intermediate yield → suppress!
    BR-->>BR: phase stays working, unread=false, actions=[]
    Note over CMUX: Never sees Stop! w.unread stays 0.
    CMUX->>UI: pane1=working, pane3=idle 14h, w.unread=0
    UI-->>UI: pane1="running · 1m", pane3="ready · 14h"

    AGY->>BR: Stop (fullyIdle: true, NO_TOOL_CALL)
    BR->>CMUX: hooks enqueue antigravity stop (once)
    CMUX->>UI: pane1=idle + tab.hasUnread=true, w.unread=1
    UI-->>UI: pane1="done · 4s", pane3="ready · 14h"
```

---

## 3. Formal 5-State Surface FSM (`sidebars/lib/bridge_fsm.py`)

Every surface is modeled by an immutable `SurfaceState(phase, conv_id, pending_asks, last_event, ts, unread, active_workers, swarm_active)` with exactly **5 phases**: `none`, `working`, `blocked`, `idle`, `ended`.

```mermaid
stateDiagram-v2
    [*] --> none

    none --> idle : SessionStart (unread=false)
    none --> working : PreInvocation (root)

    working --> working : Stop(fullyIdle=false + allowlist) [SUPPRESSED, 0 calls]
    working --> blocked : PreAsk / Notification(permission_prompt)
    working --> idle : Stop(genuine idle) [cmux_stop, unread=true]
    working --> ended : SessionEnd(active conv)

    blocked --> blocked : PreAsk (add toolCall.id)
    blocked --> blocked : PostAsk (other asks remain or confirm open)
    blocked --> blocked : PreInvocation / Stop while ask or confirm open [Ruby protected]
    blocked --> working : PostAsk(last ask ok, no confirm) [mark_read + prompt_submit]
    blocked --> idle : PostAsk(error) or Stop(own ask cleared, no child asks)

    idle --> working : PreInvocation [mark_read if unread + prompt_submit]
    idle --> blocked : PreAsk / Notification(permission_prompt)
    idle --> ended : SessionEnd(active conv) [cmux_session_end + clear_title]

    ended --> idle : SessionStart
    ended --> working : PreInvocation (new or healed session)
```

> [!IMPORTANT]
> **Subagent Isolation Rule:** Any payload with `parentConversationId` (or `rootConversationId != conversationId`) **never** mutates lifecycle fields (`phase`, `conv_id`, `pending_asks`, `unread`) and **never** emits lifecycle hooks (`cmux_session_start`, `cmux_prompt_submit`, `cmux_notification`, `cmux_stop`, `cmux_session_end`, `mark_surface_read`, `clear_tab_title`). When the root is inactive or belongs to a different `rootConversationId`, subagent non-ask hooks are a pure no-op (`persist=False`, `actions=()`). While the matching root is active, subagent `pre-invocation` / `stop` / `session-end` only track scoped `active_workers` and emit `sync_swarm_title` when the displayed swarm count changes. Only `pre-ask` / `post-ask` correlate child questions by `toolCall.id` so a blocked subagent still surfaces Ruby Red `approve`.

---

## 4. How We Reduced Complexity & Proved Correctness

Instead of stacking more timers and heuristics, we **subtracted** moving parts and **isolated** every rule into a pure function that can be checked exhaustively:

| Dimension | Before | After | Why It Shrinks the Bug Surface |
| :--- | :--- | :--- | :--- |
| **Writers to cmux** | 2 parallel (`cmux` raw + bridge) | **1 gated writer** (`agy-cmux-bridge.py`) | Eliminates write-write races and orphaned `unreadAgentAttentionIDs` |
| **Timing hacks** | Detached `stop-reassert` + `0.35s` sleep | **Deleted (0 sleeps, 0 detached workers)** | Deterministic synchronous execution under `dispatch.lock` |
| **Transition logic** | Spread across 1,065 LOC of mixed I/O | **Pure zero-I/O `step()` in `lib/bridge_fsm.py`** | Every state transition is a plain function `(State, Ev, Ext) → (State, Actions)` |
| **UI unread fallback** | `unreadHighlightAgent` heuristic | **Deleted** (`tab.hasUnread && w.unread > 0`) | Sidebar can never blame an unrelated idle pane for another pane's badge |
| **Verification** | Scenario spot-checks only | **Exhaustive BFS + 576-config UI proof** | Mathematically checks every reachable transition & UI combination in `<1s` |
| **Debugging** | Reconstructing scattered caches | **1-line rotating `trace.jsonl`** | Every hook records exact `before → after`, `note`, and `actions` |

### Formally Checked Invariants (`I1`–`I7`)

Checked on **every reachable state and transition** by `tests/test_bridge_fsm.py` and **every 2-surface workspace configuration (576 combos)** by `tests/test_flight_strips.mjs`:

1. **`I1` (No Ghost Stop):** `Stop(fullyIdle=false)` with a continuation reason (`NO_TOOL_CALL`, `EARLY_CONTINUE`, `CHAINED`, `INJECTED_RESPONSE`, `TERMINAL_CUSTOM_HOOK` for `SwarmWait`) and no error never emits `cmux_stop` and never flips `unread` from `false → true`.
2. **`I2` (Subagent Isolation):** Subagent non-ask hooks never mutate lifecycle fields (`phase`, `conv_id`, `pending_asks`, `unread`), never emit lifecycle actions, are strict no-ops when the root is inactive or mismatched, and only emit `sync_swarm_title` when an active root's displayed swarm worker count changes.
3. **`I3` (Ruby Protection):** While any correlated child ask or live statusline tool confirmation is open, `PreInvocation` and `Stop` never emit `cmux_stop`, `cmux_prompt_submit`, or `mark_surface_read`, and always preserve `phase == "blocked"`.
4. **`I4` (Clean Working Entry):** Entering `working` from any root or `post-ask` transition always leaves `unread == false`.
5. **`I5` (Stale End Isolation):** A `SessionEnd` for an older `conv_id` never modifies the active conversation or clears its tab title.
6. **`I6` (UI No False Blame):** No row in `flight-strips.js` ever renders `attn` (`done`) unless its own tab has `hasUnread === true` AND `w.unread > 0`, and never while `working` or `needs_input`.
7. **`I7` (UI Priority & Tier Order):** `needs_input` always renders `blocked`; `working` always renders `work` (with multi-worker swarms rendered in Yellow `#FACC15` as `swarm×N · <age>` and sorted above single-agent `running` rows); rows stay monotonically sorted by priority tier (`blocked < work < attn < idle < unknown < serving < shell`).
