# cmux-dark-trench

> Calm, high-clarity styling for dense multi-pane [cmux](https://cmux.com) workspaces — combining **Dark Trench + Wide Margins** pane separation, the **Flight Strips** Instrument Bay custom sidebar, an **Antigravity CLI (`agy`) lifecycle bridge**, and workarounds for real-world `cmux` edge cases.

![cmux-dark-trench preview](assets/preview.svg)

---

## Why this exists

When running 4–6 split panes in cmux (multiple coding agents alongside live dev servers and logs), default edge-to-edge splits share the exact same background brightness, have minimal inner padding, and draw low-contrast hairlines — so adjacent surfaces bleed into one another and stacked tabs get forgotten.

**cmux-dark-trench** fixes that using **100% native `cmux.json` + Ghostty config** (no forks, keeps official `cmux.app` auto-updates) paired with a hardened **Flight Strips** sidebar and companion hooks:

- **Dark Trench seams + Wide Margins** — pitch-dark `#0b0908` split cuts with generous `24px × 14px` balanced inner padding so adjacent columns never visually collide.
- **Pure Luminance Focus (zero loud borders)** — inactive splits dim smoothly (`0.72`) toward deep warm charcoal (`#0c0a08`), letting the active surface pop naturally without an orange or neon perimeter box.
- **Automatic Multi-Tab Beacon** — sets `tabBarVisibility: "multiple-tabs"` and hides tab `×` clutter, so single-tab panes stay clean and **any visible tab bar immediately signals 2+ stacked tabs**.
- **Flight Strips Sidebar** — turns cmux's left sidebar into an Instrument Bay of raised workspace cards with inline agents, serving-port shells, focus markers, right-of-title alert badges (never covering the `⌘1–9` workspace index), and deterministic state handling.
- **Antigravity CLI Bridge + Password-Mode Port Fix** — fixes five real `cmux` v0.65.x lifecycle & port-detection pitfalls without modifying `cmux.app`, backed by a single-writer pure FSM and exhaustive invariant tests ([Architecture & FSM Guide](docs/architecture-and-fsm.md)).

---

## Quick Install

> Styling works across agents. Flight Strips uses lifecycle events from cmux for agent badges. `--with-zsh-ports` also restores the Codex launcher in interactive zsh when a Node version manager shadows it. `--with-agy-hooks` adds Antigravity CLI (`agy`) lifecycle fixes.

```bash
git clone https://github.com/dlwjiang/cmux-dark-trench.git
cd cmux-dark-trench
./install.sh
```

Add optional bridges depending on your setup:

```bash
# If you use Relay, cmux Socket Password mode, or Codex with NVM in zsh:
./install.sh --with-zsh-ports

# If you also use Antigravity CLI (agy) — fixes status badges & Ruby Red approve:
./install.sh --with-agy-hooks --with-zsh-ports
```

What `./install.sh` does (safely and non-destructively):
1. Creates timestamped `.bak` backups before modifying any existing config file.
2. Installs the native cmux config pack (`cmux.pack.json`), Ghostty include (`ghostty-dark-trench.conf`), and zsh Password-mode port bridge (`cmux-ports-password-mode.zsh`) into `~/.config/cmux/packs/dark-trench/`.
3. Wires `"packs": ["./packs/dark-trench"]` into `~/.config/cmux/cmux.json` (preserving all your existing shortcuts, workspaces, and comments).
4. Adds a single `config-file = ?...` include line to `~/.config/ghostty/config` (preserving your font, theme, and scroll settings).
5. Installs `sidebars/flight-strips.js`, `sidebars/lib/bridge_fsm.py`, `sidebars/agy-cmux-bridge.py`, `sidebars/agy-title.py`, and `sidebars/agy-statusline.py` into `~/.config/cmux/sidebars/`, selects & reloads `flight-strips`, and runs `cmux reload-config`.

**Options:**
```bash
./install.sh --with-agy-hooks   # Fix Antigravity (agy) status badges & Ruby approve (~/.gemini/config/hooks.json + ~/.zshrc)
./install.sh --with-zsh-ports   # Fix Password-mode ports and Codex launcher shadowing in zsh (~/.zshrc)
./install.sh --no-sidebar       # Pane styling only (keep your current sidebar)
./install.sh --uninstall        # Cleanly remove pack reference, Ghostty/zsh/hook wiring, and reload
```

---

## Live Focus Presets

The pack registers three `settingPresets` in cmux so you can switch active-pane border styles on the fly without editing JSON:

| Preset | Command | Look |
| :--- | :--- | :--- |
| **Calm Luminance** *(default)* | `cmux config preset calm-luminance` | `#0b0908` dark trench dividers, no active border (`null`), pure dimming focus |
| **Calm Stone Border** | `cmux config preset calm-stone-border` | Subtle `1px` neutral warm-stone outline (`#7c7063`) around the active pane |
| **Calm Sage Border** | `cmux config preset calm-sage-border` | Subtle `1px` muted eucalyptus outline (`#5d7866`) around the active pane |

---

## Flight Strips Sidebar

`sidebars/flight-strips.js` renders every workspace as a numbered raised Instrument Bay card — header with `⌘1–9` index, workspace title, right-of-title alert badge, project root path, and git branch, followed by compact agent and shell rows (separated by a hairline), `5.5×5.5` status LEDs, direct-to-surface hover jump pills, a `2px` right-edge focus bar on the active surface, live listening-port detection (ignoring macOS ephemeral IPC ports `>= 49152`), and stale-hook / multi-agent tiebreaking cleanup. Right-click a card to rename, pin, mark read/unread, reorder, or close.

### Session labels

Flight Strips prefers a descriptive tab title from the CLI or a manual rename. If the tab only shows a project, command, or activity indicator, the row falls back to the agent's session title and then the last prompt. Codex rows keep the thread name and drop the spinner, approval indicator, and matching project suffix. If your Codex title is customized, include `thread-name` in `/title`.

With `--with-agy-hooks`, the bridge checks Antigravity's local `conversation_summaries.db` for the current conversation's title at the start and end of a turn. It reads only the title, opens the database read-only, and keeps the prompt fallback if the title is unavailable. A new topic replaces the previous bridge label in both the tab and sidebar if the tab still has that label. No extra model call is needed.

### Status Color Semantics

| Color | Hex | Meaning |
| :--- | :--- | :--- |
| **Ruby Red** | `#E5484D` | Hard-blocked waiting for approval or question (`!` badge, `approve · <age>`) |
| **cmux Blue** | `#5E9EFF` | Unread / needs attention (blue count badge to the right of title, `done · <age>`, synced with cmux) |
| **Solar Yellow** | `#FACC15` | Active `/swarm` coordinator with `N` live workers (`swarm×N · <age>`, sorted above single-agent `running`) |
| **Amber Gold** | `#F5A524` | Single agent actively working (`running · <age>`) |
| **Emerald Green** | `#34D399` | Agent ready / idle (`ready · <age>`) |
| **Amethyst** | `#A78BFA` | Shell actively listening on a server port (`:8765`, `:5174`, `< 49152`) |
| **Dim Grey** | `#FFFFFF24` | Quiet idle shell (`shell`) |

> **Tip:** To switch between Liquid Glass translucency and an opaque charcoal sidebar backdrop, edit `USE_GLASS_SURFACE` at the top of `~/.config/cmux/sidebars/flight-strips.js` and run `cmux sidebar reload flight-strips`.

---

## Architecture & Surface State Machine

All Antigravity lifecycle hooks route through a single gated writer ([`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py)) backed by a pure, zero-I/O 5-state FSM ([`sidebars/lib/bridge_fsm.py`](sidebars/lib/bridge_fsm.py)) and exhaustive invariant proofs (`I1`–`I7`):

![Single-Writer Architecture & Surface FSM](assets/architecture-fsm.svg)

See [`docs/architecture-and-fsm.md`](docs/architecture-and-fsm.md) for the full Mermaid sequence/state diagrams, reduction breakdown, and formal invariant definitions.

---

## Known `cmux` Gotchas & Workarounds (Included)

### Codex shows as a shell in zsh

NVM can put its own `codex` ahead of cmux's per-pane launcher. The terminal title still changes, but cmux misses the prompt and stop events. With `--with-zsh-ports`, the zsh integration uses the current pane's existing launcher for interactive `codex` commands. It preserves PATH, aliases, functions, and the `CMUX_CODEX_HOOKS_DISABLED=1` opt-out. Direct executable paths and scripts with their own PATH can still skip the launcher.

Open a new pane and run `whence -v codex`. The result should point to `cmux-cli-shims/<surface>/codex`. Start Codex or use `codex resume` to choose an existing conversation. Already running processes keep their launch settings. The bundled cmux 0.65.2 launcher can skip Codex's usual per-hook trust prompt for that invocation. Review enabled hooks before using it.

### 1. Socket Control Mode = `Password` breaks purple `:port` badges (`tty=nil`, `ports=[]`)
- **Symptom:** If you enable **Settings → Automation → Socket Control Mode = Password** (required for mobile remotes like [Relay](https://github.com/dlwjiang/cmuxRelay)), every new terminal shows grey `shell` instead of purple `:3000` / `:8765` even when a dev server is actively listening.
- **Root cause:** cmux's built-in zsh integration (`cmux-zsh-integration.zsh`) pipes `report_tty` and `ports_kick` to raw `/usr/bin/nc -U "$CMUX_SOCKET_PATH"` without authenticating. In Password mode, cmux returns `ERROR: Authentication required — send auth <password> first` and drops the message, so cmux never learns the pane's TTY (`tty=nil`) and skips port scanning (`ports=[]`).
- **Fix included:** [`shell/cmux-ports-password-mode.zsh`](shell/cmux-ports-password-mode.zsh) (wire via `./install.sh --with-zsh-ports`). It uses cmux's bundled CLI (`$CMUX_BUNDLED_CLI_PATH rpc surface.report_tty` + `surface.ports_kick`) in the background, which authenticates automatically while keeping Password mode enabled.

### 2. Resumed Antigravity sessions (`agy -c`) stuck on `ready` after a `cmux` restart
- **Symptom:** Brand-new `agy` conversations show amber `running` normally, but any conversation resumed with `agy -c` from before a `cmux` restart stays stuck on green `ready · 1h` even while actively running tools.
- **Root cause:** Resuming with `agy -c` skips Antigravity's `SessionStart` hook and fires `PreInvocation` (`prompt-submit`) directly. `~/.cmuxterm/antigravity-hook-sessions.json` still holds the conversation's dead pre-restart `pid`, and `cmux hooks enqueue antigravity prompt-submit` does not rotate a dead PID on an existing session — so `AgentChatSessionRegistry` forces `state=ended` on every hook.
- **Fix included:** [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) (`pre-invocation`) resolves the verified live owning `agy` ancestor PID (failing closed if none is found so it never binds to `python3`), checks `~/.cmuxterm/antigravity-hook-sessions.json` for a PID mismatch, `agentLifecycle == "ended"`, or moved `surfaceId`, and emits `session-start` + `prompt-submit` with `CMUX_ANTIGRAVITY_PID` set (debounced per `(conv_id, owner_pid, surface_id)`).

### 3. Background tasks, subagents, & `/swarm` coordinators flipping `running` → `ready` prematurely (`fullyIdle: false`)
- **Symptom:** When an Antigravity root agent launches background subagents, async commands, or a `/swarm` (`SwarmWait`) and yields its turn, cmux receives `Stop` and immediately flips the row from `running` to green `ready` (with a stray blue unread badge) while workers are still churning.
- **Root cause:** Antigravity's `Stop` hook fires on intermediate yields with `"fullyIdle": false` and continuation `terminationReason`s (`NO_TOOL_CALL`, `EARLY_CONTINUE`, `CHAINED`, `INJECTED_RESPONSE`, and `TERMINAL_CUSTOM_HOOK` for `SwarmWait`), which cmux's default raw hook treats as a finished turn. Additionally, because `cmux.app` is a macOS GUI app (and does not read `~/.zshrc`), restarts or pre-install panes without `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1` can re-inject cmux's duplicate `"cmux"` hook into `~/.gemini/config/hooks.json`.
- **Fix included:** Two-layer defense plus live swarm worker tracking:
  1. **Single-writer hook gating & swarm count sync** via [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) + [`sidebars/lib/bridge_fsm.py`](sidebars/lib/bridge_fsm.py) (with `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1` in `~/.zshrc` silencing cmux's duplicate raw hooks in all new shells). Intermediate `Stop` events with explicit `"fullyIdle": false`, no error, and a safe continuation allowlist (including `SwarmWait`'s `TERMINAL_CUSTOM_HOOK`) are **suppressed before cmux ever sees them**, while omitted `fullyIdle`, `fullyIdle: true`, errors, `USER_CANCELED`, and terminal limits forward `stop` cleanly. Scoped subagent worker counts sync cleanly to the tab title (`⚡N · <title>`), which [`sidebars/flight-strips.js`](sidebars/flight-strips.js) renders as a yellow `swarm×N · <age>` pill sorted above single-agent `running` rows.
  2. **Statusline background-task self-healing** via [`sidebars/agy-statusline.py`](sidebars/agy-statusline.py): whenever `agy` reports `task_count > 0` (and no Ruby confirmation or `ask_question` is open), a detached worker verifies cmux's session store and heals any duplicate/stale `Stop` back to working (`prompt-submit` + `mark-notification-read`) — even in already-running pre-install panes — then settles back to `stop` after the grace window if a task is silently cancelled (zero ghost `running`). Re-running `./install.sh --with-agy-hooks` also prunes any re-injected `"cmux"` block from `~/.gemini/config/hooks.json`.

### 4. Interactive questions (`ask_question`) and tool confirmations not triggering Ruby Red `approve`
- **Symptom:** When Antigravity asks you a multiple-choice question via `ask_question` or waits on a tool confirmation prompt, the sidebar stays amber `running` instead of turning Ruby Red `approve`.
- **Root cause:** Antigravity does not emit cmux's `Notification` hook for `ask_question` tool calls or interactive tool confirmations.
- **Fix included:** [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) bridges `PreToolUse` / `PostToolUse` (`matcher: "ask_question"`) to `permission_prompt` notifications, correlates concurrent questions by `toolCall.id` (so answering question A never clears an open question B), and coordinates under a shared `dispatch.lock` with [`sidebars/agy-statusline.py`](sidebars/agy-statusline.py)'s `tool_confirmation_pending` observer. Meanwhile [`sidebars/flight-strips.js`](sidebars/flight-strips.js) prevents a sibling subagent's `working` status from overwriting another session's live `needs_input`.

### 5. Ghost blue `[1]` badge and misattributed `done · 14h` on unrelated idle panes
- **Symptom:** A workspace shows a blue `[1]` badge and highlights an untouched hours-old idle pane as blue `done · 14h` while an active pane above it is still `running`; clicking the old pane clears it to `ready`, then it turns blue again minutes later.
- **Root cause:** Two compounding bugs: (a) running cmux's raw `Stop` hook in parallel with a bridge `stop-reassert` wrote `agent.turn.completed` into cmux's internal `unreadAgentAttentionIDsBySurface` (which `cmux mark-notification-read` does **not** clear), leaving an orphaned `w.unread = 1` with all `tab.hasUnread = false`; and (b) `flight-strips.js`'s old `unreadHighlightAgent` fallback tried to guess which idle row owned `w.unread > 0`, blaming the unrelated idle pane.
- **Fix included:** Single-writer gating prevents intermediate `Stop` yields from ever creating ghost `w.unread`, and [`sidebars/flight-strips.js`](sidebars/flight-strips.js) strictly requires `tab.hasUnread === true && w.unread > 0` for row-level `done` attention. See the [Architecture & Surface FSM Guide](docs/architecture-and-fsm.md) for the full visual breakdown, formal invariants (`I1`–`I7`), and `~/.cache/cmux-agy/trace.jsonl` transition log.

---

## Antigravity CLI (`agy`) Setup

### 1. Lifecycle Bridge & Tool-Confirmation Alerts (`agy-cmux-bridge.py`, `agy-statusline.py`)
Run `./install.sh --with-agy-hooks`, which:
1. Wires all 8 hooks from [`hooks/antigravity-hooks.snippet.json`](hooks/antigravity-hooks.snippet.json) into `~/.gemini/config/hooks.json` and removes any duplicate `"cmux"` block so `agy-cmux-bridge.py` is the single writer.
2. Exports `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1` in `~/.zshrc` so cmux's bundled `agy` wrapper will not re-inject duplicate hooks on future launches. (To temporarily disable the bridge itself, set `AGY_CMUX_BRIDGE_DISABLED=1`.)
3. Logs 1 JSONL line per state transition to `~/.cache/cmux-agy/trace.jsonl` (auto-rotates at 256 KB; set `AGY_CMUX_BRIDGE_TRACE=0` to disable).

Then complete two quick one-time steps:
1. **Restart existing panes** (or run `source ~/.zshrc`) so `CMUX_ANTIGRAVITY_HOOKS_DISABLED=1` is active before launching `agy`.
2. **Enable the statusline bridge** by running this once inside `agy`:
   ```text
   /statusline ~/.config/cmux/sidebars/agy-statusline.py
   ```
   This renders a TrueColor statusline (model chip, effort pips, mode pills, git branch, cwd, context bar, quota, cost), powers **Ruby Red `approve`** when `agy` pauses for an interactive tool confirmation, **and** self-heals active background tasks (`task_count > 0`) even in already-running pre-install panes. *(If you previously had a standalone `~/.gemini/antigravity-cli/statusline.py` copy, replace it with a symlink or run `/statusline` above so updates from `./install.sh` always apply.)*

### 2. Optional terminal titles without the bridge (`agy-title.py`)
`sidebars/agy-title.py` reads `agy`'s session-state JSON from stdin and outputs the active `conversation_title`. Add to `~/.gemini/antigravity-cli/settings.json`:
```json
"title": {
  "type": "command",
  "command": "~/.config/cmux/sidebars/agy-title.py"
}
```

---

## Package Contents

```text
cmux-dark-trench/
├── cmux.pack.json                       # Native cmux config pack (loaded via "packs" in cmux.json)
├── ghostty-dark-trench.conf             # Standalone Ghostty padding & unfocused-split config
├── sidebars/
│   ├── flight-strips.js                 # Instrument Bay custom sidebar
│   ├── lib/
│   │   └── bridge_fsm.py                # Pure, zero-I/O 5-state Surface FSM
│   ├── agy-cmux-bridge.py               # Single-writer Antigravity lifecycle bridge + trace log
│   ├── agy-title.py                     # Optional Antigravity CLI window-title helper
│   └── agy-statusline.py                # Optional Antigravity CLI statusline + confirmation & bg-task bridge
├── shell/
│   └── cmux-ports-password-mode.zsh     # Fixes TTY + :port badges when cmux Socket Control Mode = Password
├── hooks/
│   └── antigravity-hooks.snippet.json   # ~/.gemini/config/hooks.json single-writer snippet (8 hooks)
├── docs/
│   └── architecture-and-fsm.md          # Visual architecture, 5-state FSM, and invariant proofs (I1–I7)
├── tests/
│   ├── verify_sidebar.mjs               # Flight Strips state-machine regression suite
│   ├── test_flight_strips.mjs           # Exhaustive 576-config UI invariant suite (I6–I7)
│   ├── verify_bridge.py                 # agy-cmux-bridge.py regression suite
│   ├── test_bridge_fsm.py               # Exhaustive BFS model checker (I1–I5) + 5,000-step sim + CLI E2E
│   └── verify_statusline.py             # agy-statusline.py confirmation & bg-task self-heal regression suite
├── assets/
│   ├── preview.svg                      # Visual overview
│   └── architecture-fsm.svg             # Before/After architecture, 5-state FSM, and reduction diagram
├── install.sh                           # Non-destructive installer & --uninstall script
└── LICENSE                              # MIT
```

## Running Tests

```bash
node --check sidebars/flight-strips.js
python3 -m py_compile sidebars/lib/bridge_fsm.py sidebars/agy-cmux-bridge.py sidebars/agy-statusline.py
node tests/verify_sidebar.mjs
node tests/test_flight_strips.mjs
python3 tests/verify_bridge.py
python3 tests/test_bridge_fsm.py
python3 tests/verify_statusline.py
python3 tests/test_codex_launcher.py
zsh -n shell/cmux-ports-password-mode.zsh
bash -n install.sh
```

## Customization

- **Tighter or wider margins:** edit `window-padding-x` / `window-padding-y` in `~/.config/cmux/packs/dark-trench/ghostty-dark-trench.conf` and run `cmux reload-config`.
- **Brighter background logs:** raise `unfocused-split-opacity` from `0.72` to `0.80–0.85` in `ghostty-dark-trench.conf`.
- **Warm-vs-cool temperature split:** set `unfocused-split-fill = #0c131a` so inactive panes shift slightly cooler slate while your warm active pane pops by color temperature as well as brightness.
- **Always show single-tab titles:** override `"app": { "tabBarVisibility": "always" }` in your `~/.config/cmux/cmux.json` (your personal `cmux.json` always wins over loaded packs).

---

## License

[MIT](LICENSE)
