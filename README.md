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
- **Antigravity CLI Bridge + Password-Mode Port Fix** — fixes four real `cmux` v0.65.x lifecycle & port-detection pitfalls without modifying `cmux.app`.

---

## Quick Install

```bash
git clone https://github.com/dlwjiang/cmux-dark-trench.git
cd cmux-dark-trench
./install.sh
```

For the full setup (including Antigravity CLI lifecycle hooks and the zsh Password-mode port-badge fix):

```bash
./install.sh --with-agy-hooks --with-zsh-ports
```

What `./install.sh` does (safely and non-destructively):
1. Creates timestamped `.bak` backups before touching any existing config file.
2. Installs the native cmux config pack (`cmux.pack.json`), Ghostty include (`ghostty-dark-trench.conf`), and zsh Password-mode port bridge (`cmux-ports-password-mode.zsh`) into `~/.config/cmux/packs/dark-trench/`.
3. Wires `"packs": ["./packs/dark-trench"]` into `~/.config/cmux/cmux.json` (preserving all your existing shortcuts, workspaces, and comments).
4. Adds a single `config-file = ?...` include line to `~/.config/ghostty/config` (preserving your font, theme, and scroll settings).
5. Installs `sidebars/flight-strips.js`, `sidebars/agy-cmux-bridge.py`, `sidebars/agy-title.py`, and `sidebars/agy-statusline.py` into `~/.config/cmux/sidebars/`, selects & reloads `flight-strips`, and runs `cmux reload-config`.

**Options:**
```bash
./install.sh --with-agy-hooks   # Also wire sidebars/agy-cmux-bridge.py into ~/.gemini/config/hooks.json
./install.sh --with-zsh-ports   # Also source cmux-ports-password-mode.zsh from ~/.zshrc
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

### Status Color Semantics

| Color | Hex | Meaning |
| :--- | :--- | :--- |
| **Ruby Red** | `#E5484D` | Hard-blocked waiting for approval or question (`!` badge, `approve · <age>`) |
| **cmux Blue** | `#5E9EFF` | Unread / needs attention (blue count badge to the right of title, `done · <age>`, synced with cmux) |
| **Amber Gold** | `#F5A524` | Agent actively working (`running · <age>`) |
| **Emerald Green** | `#34D399` | Agent ready / idle (`ready · <age>`) |
| **Amethyst** | `#A78BFA` | Shell actively listening on a server port (`:8765`, `:5174`, `< 49152`) |
| **Dim Grey** | `#FFFFFF24` | Quiet idle shell (`shell`) |

> **Tip:** To switch between Liquid Glass translucency and an opaque charcoal sidebar backdrop, edit `USE_GLASS_SURFACE` at the top of `~/.config/cmux/sidebars/flight-strips.js` and run `cmux sidebar reload flight-strips`.

---

## Known `cmux` Gotchas & Workarounds (Included)

While running Flight Strips daily on `cmux` v0.65.x with multiple Antigravity (`agy`) agents and local dev servers, we hit several subtle `cmux` / hook edge cases. Every one of these is fixed in this repo without touching `cmux.app`:

### 1. Socket Control Mode = `Password` breaks purple `:port` badges (`tty=nil`, `ports=[]`)
- **Symptom:** If you enable **Settings → Automation → Socket Control Mode = Password** (required for mobile phone relay), every new terminal shows grey `shell` instead of purple `:3000` / `:8765` even when a dev server is actively listening.
- **Root cause:** cmux's built-in zsh integration (`cmux-zsh-integration.zsh`) pipes `report_tty` and `ports_kick` to raw `/usr/bin/nc -U "$CMUX_SOCKET_PATH"` without authenticating. In Password mode, cmux returns `ERROR: Authentication required — send auth <password> first` and drops the message, so cmux never learns the pane's TTY (`tty=nil`) and skips port scanning (`ports=[]`).
- **Fix included:** [`shell/cmux-ports-password-mode.zsh`](shell/cmux-ports-password-mode.zsh) (wire via `./install.sh --with-zsh-ports`). It uses cmux's bundled CLI (`$CMUX_BUNDLED_CLI_PATH rpc surface.report_tty` + `surface.ports_kick`) in the background, which authenticates automatically while keeping Password mode enabled.

### 2. Resumed Antigravity sessions (`agy -c`) stuck on `ready` after a `cmux` restart
- **Symptom:** Brand-new `agy` conversations show amber `running` normally, but any conversation resumed with `agy -c` from before a `cmux` restart stays stuck on green `ready · 1h` even while actively running tools.
- **Root cause:** Resuming with `agy -c` skips Antigravity's `SessionStart` hook and fires `PreInvocation` (`prompt-submit`) directly. `~/.cmuxterm/antigravity-hook-sessions.json` still holds the conversation's dead pre-restart `pid`, and `cmux hooks enqueue antigravity prompt-submit` does not rotate a dead PID on an existing session — so `AgentChatSessionRegistry` forces `state=ended` on every hook.
- **Fix included:** [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) (`pre-invocation`) resolves the verified live owning `agy` ancestor PID (failing closed if none is found so it never binds to `python3`), checks `~/.cmuxterm/antigravity-hook-sessions.json` for a PID mismatch, `agentLifecycle == "ended"`, or moved `surfaceId`, and emits `session-start` + `prompt-submit` with `CMUX_ANTIGRAVITY_PID` set (debounced per `(conv_id, owner_pid, surface_id)`).

### 3. Background tasks / subagents flipping `running` → `ready` prematurely (`fullyIdle: false`)
- **Symptom:** When an Antigravity root agent launches a background subagent or async command and yields its turn, cmux receives `Stop` and immediately flips the row from amber `running` to green `ready` while work is still in flight.
- **Root cause:** Antigravity's `Stop` hook fires on intermediate yields with `"fullyIdle": false` (and continuation `terminationReason`s like `NO_TOOL_CALL`, `EARLY_CONTINUE`, `CHAINED`, `INJECTED_RESPONSE`), which cmux's default hook treats as a finished turn.
- **Fix included:** [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) (`stop`) requires explicit `"fullyIdle": false` plus a safe continuation allowlist (so omitted `fullyIdle`, `fullyIdle: true`, errors, `USER_CANCELED`, and terminal limits settle cleanly) and schedules a single token-guarded `stop-reassert` that cancels immediately if a new prompt or `ask_question` arrives. Subagent hooks are strictly ignored so child turns never clobber the parent pane.

### 4. Interactive questions (`ask_question`) not triggering Ruby Red `approve`
- **Symptom:** When Antigravity asks you a multiple-choice question via `ask_question`, the sidebar stays amber `running` instead of turning Ruby Red `approve`.
- **Root cause:** Antigravity does not emit cmux's `Notification` hook for `ask_question` tool calls.
- **Fix included:** [`sidebars/agy-cmux-bridge.py`](sidebars/agy-cmux-bridge.py) bridges `PreToolUse` / `PostToolUse` (`matcher: "ask_question"`) to `permission_prompt` notifications, correlates concurrent questions by `toolCall.id` (so answering question A never clears an open question B), and clears unread state cleanly once all tracked asks resolve or the turn is cancelled. Meanwhile [`sidebars/flight-strips.js`](sidebars/flight-strips.js) prevents a sibling subagent's `working` status from overwriting another session's live `needs_input`.
- **Note on native CLI approval prompts:** Antigravity's own interactive sandbox/permission approval dialogs do not currently emit a pre-prompt hook event, so Ruby Red `approve` currently covers `ask_question` and any agent that emits `Notification` / `needs_input` / `waiting_input` hooks (e.g. Claude Code / Codex / custom hooks).

---

## Optional Antigravity CLI Helpers

### Antigravity Lifecycle Bridge (`agy-cmux-bridge.py`)
Run `./install.sh --with-agy-hooks`, or merge [`hooks/antigravity-hooks.snippet.json`](hooks/antigravity-hooks.snippet.json) into `~/.gemini/config/hooks.json` (replacing `$HOME` with your absolute home path).

### Real Session Titles & Custom Statusline (`agy-title.py`, `agy-statusline.py`)
- `sidebars/agy-title.py` reads `agy`'s session-state JSON from stdin and outputs the active `conversation_title`.
- `sidebars/agy-statusline.py` renders a TrueColor statusline with model family chip, effort pips, mode pills, git branch, 4-segment cwd path, context bar, quota, and cost.

Add to `~/.gemini/antigravity-cli/settings.json`:
```json
"title": {
  "type": "command",
  "command": "~/.config/cmux/sidebars/agy-title.py"
}
```
And in `agy`, run `/statusline ~/.config/cmux/sidebars/agy-statusline.py`.

---

## Package Contents

```text
cmux-dark-trench/
├── cmux.pack.json                       # Native cmux config pack (loaded via "packs" in cmux.json)
├── ghostty-dark-trench.conf             # Standalone Ghostty padding & unfocused-split config
├── sidebars/
│   ├── flight-strips.js                 # Instrument Bay custom sidebar
│   ├── agy-cmux-bridge.py               # Antigravity lifecycle bridge (ask_question, fullyIdle, dead-PID heal, titles)
│   ├── agy-title.py                     # Optional Antigravity CLI window-title helper
│   └── agy-statusline.py                # Optional Antigravity CLI statusline
├── shell/
│   └── cmux-ports-password-mode.zsh     # Fixes TTY + :port badges when cmux Socket Control Mode = Password
├── hooks/
│   └── antigravity-hooks.snippet.json   # ~/.gemini/config/hooks.json snippet for agy-cmux-bridge.py
├── tests/
│   ├── verify_sidebar.mjs               # Flight Strips state-machine regression suite
│   └── verify_bridge.py                 # agy-cmux-bridge.py regression suite
├── assets/
│   └── preview.svg                      # Visual overview
├── install.sh                           # Non-destructive installer & --uninstall script
└── LICENSE                              # MIT
```

## Running Tests

```bash
node --check sidebars/flight-strips.js
node tests/verify_sidebar.mjs
python3 tests/verify_bridge.py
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
