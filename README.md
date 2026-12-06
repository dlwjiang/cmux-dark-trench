# cmux-dark-trench

> Calm, high-clarity styling for dense multi-pane [cmux](https://cmux.com) workspaces — combining **Dark Trench + Wide Margins** pane separation with the **Flight Strips** Instrument Bay custom sidebar.

![cmux-dark-trench preview](assets/preview.svg)

---

## Why this exists

When running 4–6 split panes in cmux (multiple coding agents alongside live dev servers and logs), default edge-to-edge splits share the exact same background brightness, have minimal inner padding, and draw low-contrast hairlines — so adjacent surfaces bleed into one another and stacked tabs get forgotten.

**cmux-dark-trench** fixes that using **100% native `cmux.json` + Ghostty config** (no forks, keeps official `cmux.app` auto-updates) paired with a custom **Flight Strips** sidebar:

- **Dark Trench seams + Wide Margins** — pitch-dark `#0b0908` split cuts with generous `24px × 14px` balanced inner padding so adjacent columns never visually collide.
- **Pure Luminance Focus (zero loud borders)** — inactive splits dim smoothly (`0.72`) toward deep warm charcoal (`#0c0a08`), letting the active surface pop naturally without an orange or neon perimeter box.
- **Automatic Multi-Tab Beacon** — sets `tabBarVisibility: "multiple-tabs"` and hides tab `×` clutter, so single-tab panes stay clean and **any visible tab bar immediately signals 2+ stacked tabs**.
- **Flight Strips Sidebar** — turns cmux's left sidebar into an Instrument Bay of raised workspace cards with inline agents, serving-port shells, focus markers, and clear status semantics.

---

## Quick Install

```bash
git clone https://github.com/<your-username>/cmux-dark-trench.git
cd cmux-dark-trench
./install.sh
```

What `./install.sh` does (safely and non-destructively):
1. Creates timestamped `.bak` backups of `~/.config/cmux/cmux.json` and `~/.config/ghostty/config`.
2. Installs the native cmux config pack (`cmux.pack.json`) and Ghostty include (`ghostty-dark-trench.conf`) into `~/.config/cmux/packs/dark-trench/`.
3. Wires `"packs": ["./packs/dark-trench"]` into `~/.config/cmux/cmux.json` (preserving all your existing shortcuts, workspaces, and comments).
4. Adds a single `config-file = ?...` include line to `~/.config/ghostty/config` (preserving your font, theme, and scroll settings).
5. Installs `sidebars/flight-strips.js` and `sidebars/agy-title.py` into `~/.config/cmux/sidebars/`, selects `flight-strips`, and runs `cmux reload-config`.

**Options:**
```bash
./install.sh --no-sidebar   # Pane styling only (keep your current sidebar)
./install.sh --uninstall    # Cleanly remove pack reference, Ghostty include, and reload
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

`sidebars/flight-strips.js` renders every workspace as a numbered raised Instrument Bay card — header with workspace title, project root path, and git branch, followed by compact agent and shell rows (separated by a hairline), `4×4` status LEDs, a `2px` right-edge focus bar on the active surface, live listening-port detection (ignoring macOS ephemeral IPC ports `>= 49152`), and stale-hook cleanup.

### Status Color Semantics

| Color | Hex | Meaning |
| :--- | :--- | :--- |
| **Ruby Red** | `#E5484D` | Hard-blocked waiting for approval (`!` badge, `approve · <age>`) |
| **cmux Blue** | `#5E9EFF` | Unread / needs attention (blue count badge, `done · <age>`, synced with cmux) |
| **Amber Gold** | `#F5A524` | Agent actively working (`running · <age>`) |
| **Emerald Green** | `#34D399` | Agent ready / idle (`ready · <age>`) |
| **Amethyst** | `#A78BFA` | Shell actively listening on a server port (`:8765`, `:5174`, `< 49152`) |
| **Dim Grey** | `#FFFFFF24` | Quiet idle shell (`shell`) |

> **Tip:** To switch between Liquid Glass translucency and an opaque charcoal sidebar backdrop, edit `USE_GLASS_SURFACE` at the top of `~/.config/cmux/sidebars/flight-strips.js` and run `cmux sidebar reload flight-strips`.

### Optional: Real Session Titles for Antigravity CLI (`agy`)

`sidebars/agy-title.py` reads `agy`'s session-state JSON from stdin and outputs the active `conversation_title`, so both cmux's tab bar and the Flight Strips sidebar display real conversation titles instead of generic `Antigravity`.

To enable it, add the following block to `~/.gemini/antigravity-cli/settings.json`:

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
├── cmux.pack.json             # Native cmux config pack (loaded via "packs" in cmux.json)
├── ghostty-dark-trench.conf   # Standalone Ghostty padding & unfocused-split config
├── sidebars/
│   ├── flight-strips.js       # Instrument Bay custom sidebar
│   └── agy-title.py           # Optional Antigravity CLI window-title helper
├── assets/
│   └── preview.svg            # Visual overview
├── install.sh                 # Non-destructive installer & --uninstall script
└── LICENSE                    # MIT
```

## Customization

- **Tighter or wider margins:** edit `window-padding-x` / `window-padding-y` in `~/.config/cmux/packs/dark-trench/ghostty-dark-trench.conf` and run `cmux reload-config`.
- **Brighter background logs:** raise `unfocused-split-opacity` from `0.72` to `0.80–0.85` in `ghostty-dark-trench.conf`.
- **Warm-vs-cool temperature split:** set `unfocused-split-fill = #0c131a` so inactive panes shift slightly cooler slate while your warm active pane pops by color temperature as well as brightness.
- **Always show single-tab titles:** override `"app": { "tabBarVisibility": "always" }` in your `~/.config/cmux/cmux.json` (your personal `cmux.json` always wins over loaded packs).

---

## License

[MIT](LICENSE)
