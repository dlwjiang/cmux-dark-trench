#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CMUX_DIR="${HOME}/.config/cmux"
PACK_DIR="${CMUX_DIR}/packs/dark-trench"
SIDEBAR_DIR="${CMUX_DIR}/sidebars"
CMUX_JSON="${CMUX_DIR}/cmux.json"
GHOSTTY_DIR="${HOME}/.config/ghostty"
GHOSTTY_CONFIG="${GHOSTTY_DIR}/config"
GHOSTTY_INCLUDE="${PACK_DIR}/ghostty-dark-trench.conf"
ZSH_PORTS_HOOK="${PACK_DIR}/cmux-ports-password-mode.zsh"
ZSHRC="${HOME}/.zshrc"
AGY_HOOKS_JSON="${HOME}/.gemini/config/hooks.json"
PACK_REL="./packs/dark-trench"

INSTALL_SIDEBAR=true
WITH_AGY_HOOKS=false
WITH_ZSH_PORTS=false
UNINSTALL=false

for arg in "$@"; do
  case "$arg" in
    --no-sidebar)    INSTALL_SIDEBAR=false ;;
    --with-agy-hooks) WITH_AGY_HOOKS=true ;;
    --with-zsh-ports) WITH_ZSH_PORTS=true ;;
    --uninstall)     UNINSTALL=true ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./install.sh [options]

Options:
  --no-sidebar      Install only the Dark Trench pane styling (keep your current sidebar)
  --with-agy-hooks  Fix Antigravity (agy) status badges & Ruby approve (~/.gemini/config/hooks.json + ~/.zshrc)
  --with-zsh-ports  Fix purple :port badges when cmux Socket Control Mode is Password (~/.zshrc)
  --uninstall       Remove pack references, Ghostty/zsh/hook wiring, and installed pack files
  -h, --help        Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

find_cmux_bin() {
  if command -v cmux >/dev/null 2>&1; then
    command -v cmux
  elif [[ -x "/Applications/cmux.app/Contents/Resources/bin/cmux" ]]; then
    echo "/Applications/cmux.app/Contents/Resources/bin/cmux"
  else
    echo ""
  fi
}

CMUX_BIN="$(find_cmux_bin)"
TS="$(date +%Y%m%d-%H%M%S)"

if [[ "$UNINSTALL" == "true" ]]; then
  echo "Uninstalling cmux-dark-trench..."

  if [[ -f "$CMUX_JSON" ]]; then
    cp -p "$CMUX_JSON" "${CMUX_JSON}.${TS}.bak"
    python3 - "$CMUX_JSON" "$PACK_REL" <<'PY'
import re, sys
from pathlib import Path

p = Path(sys.argv[1])
rel = sys.argv[2]
txt = p.read_text(encoding="utf-8")

# Remove single-entry packs line or entry inside packs array
txt = re.sub(r'[ \t]*"packs"\s*:\s*\[\s*"' + re.escape(rel) + r'"\s*\]\s*,?\n?', '', txt)
txt = re.sub(r'[ \t]*"' + re.escape(rel) + r'"\s*,?\n?', '', txt)
p.write_text(txt, encoding="utf-8")
PY
    echo "  Removed pack reference from ${CMUX_JSON} (backup: ${CMUX_JSON}.${TS}.bak)"
  fi

  if [[ -f "$GHOSTTY_CONFIG" ]]; then
    cp -p "$GHOSTTY_CONFIG" "${GHOSTTY_CONFIG}.${TS}.bak"
    python3 - "$GHOSTTY_CONFIG" "$GHOSTTY_INCLUDE" <<'PY'
import sys
from pathlib import Path

p = Path(sys.argv[1])
inc = sys.argv[2]
lines = p.read_text(encoding="utf-8").splitlines()
out = [l for l in lines if inc not in l and "# cmux-dark-trench" not in l]
p.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
PY
    echo "  Removed Ghostty include from ${GHOSTTY_CONFIG} (backup: ${GHOSTTY_CONFIG}.${TS}.bak)"
  fi

  if [[ -f "$ZSHRC" ]] && (grep -Fq "$ZSH_PORTS_HOOK" "$ZSHRC" || grep -Fq "# cmux-dark-trench (single-writer Antigravity bridge" "$ZSHRC"); then
    cp -p "$ZSHRC" "${ZSHRC}.${TS}.bak"
    python3 - "$ZSHRC" "$ZSH_PORTS_HOOK" <<'PY'
import sys
from pathlib import Path

p = Path(sys.argv[1])
hook = sys.argv[2]
lines = p.read_text(encoding="utf-8").splitlines()
out = []
skip_next_disabled = False
for l in lines:
    if "# cmux-dark-trench (single-writer Antigravity bridge" in l:
        skip_next_disabled = True
        continue
    if skip_next_disabled and l.strip() == "export CMUX_ANTIGRAVITY_HOOKS_DISABLED=1":
        skip_next_disabled = False
        continue
    skip_next_disabled = False
    if hook in l or "# cmux-dark-trench (Password-mode" in l:
        continue
    out.append(l)
p.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
PY
    echo "  Removed cmux-dark-trench shell lines from ${ZSHRC} (backup: ${ZSHRC}.${TS}.bak)"
  fi

  if [[ -f "$AGY_HOOKS_JSON" ]]; then
    python3 - "$AGY_HOOKS_JSON" "${AGY_HOOKS_JSON}.${TS}.bak" <<'PY'
import json, shutil, sys
from pathlib import Path

p = Path(sys.argv[1])
bak = Path(sys.argv[2])
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)
if isinstance(data, dict) and "flight-strips-bridge" in data:
    shutil.copy2(p, bak)
    del data["flight-strips-bridge"]
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"  Removed flight-strips-bridge from {p} (backup: {bak})")
PY
  fi

  rm -rf "$PACK_DIR"
  echo "  Removed ${PACK_DIR}"

  if [[ -n "$CMUX_BIN" ]]; then
    if "$CMUX_BIN" reload-config >/dev/null 2>&1; then
      echo "  Reloaded cmux config"
    fi
  fi
  echo "Done. (Custom sidebar files in ${SIDEBAR_DIR} were left intact; remove manually if desired.)"
  exit 0
fi

echo "Installing cmux-dark-trench..."
mkdir -p "$PACK_DIR" "$SIDEBAR_DIR" "$GHOSTTY_DIR"

# 1. Copy pack files
cp -p "${SCRIPT_DIR}/cmux.pack.json" "${PACK_DIR}/cmux.pack.json"
cp -p "${SCRIPT_DIR}/ghostty-dark-trench.conf" "${GHOSTTY_INCLUDE}"
cp -p "${SCRIPT_DIR}/shell/cmux-ports-password-mode.zsh" "${ZSH_PORTS_HOOK}"
echo "  Installed pack -> ${PACK_DIR}"

# 2. Copy custom sidebar & Antigravity helper files
if [[ "$INSTALL_SIDEBAR" == "true" ]]; then
  mkdir -p "${SIDEBAR_DIR}/lib"
  cp -p "${SCRIPT_DIR}/sidebars/flight-strips.js" "${SIDEBAR_DIR}/flight-strips.js"
  cp -p "${SCRIPT_DIR}/sidebars/lib/bridge_fsm.py" "${SIDEBAR_DIR}/lib/bridge_fsm.py"
  cp -p "${SCRIPT_DIR}/sidebars/lib/turn_identity.py" "${SIDEBAR_DIR}/lib/turn_identity.py"
  cp -p "${SCRIPT_DIR}/sidebars/agy-cmux-bridge.py" "${SIDEBAR_DIR}/agy-cmux-bridge.py"
  cp -p "${SCRIPT_DIR}/sidebars/agy-title.py" "${SIDEBAR_DIR}/agy-title.py"
  cp -p "${SCRIPT_DIR}/sidebars/agy-statusline.py" "${SIDEBAR_DIR}/agy-statusline.py"
  chmod +x "${SIDEBAR_DIR}/agy-cmux-bridge.py" "${SIDEBAR_DIR}/agy-title.py" "${SIDEBAR_DIR}/agy-statusline.py"
  echo "  Installed sidebar -> ${SIDEBAR_DIR}/flight-strips.js (+ lib/bridge_fsm.py, agy-cmux-bridge.py, agy-title.py, agy-statusline.py)"
elif [[ "$WITH_AGY_HOOKS" == "true" ]]; then
  # Ensure the hook target, statusline confirmation bridge, and FSM library exist even with --no-sidebar.
  mkdir -p "${SIDEBAR_DIR}/lib"
  cp -p "${SCRIPT_DIR}/sidebars/lib/bridge_fsm.py" "${SIDEBAR_DIR}/lib/bridge_fsm.py"
  cp -p "${SCRIPT_DIR}/sidebars/lib/turn_identity.py" "${SIDEBAR_DIR}/lib/turn_identity.py"
  cp -p "${SCRIPT_DIR}/sidebars/agy-cmux-bridge.py" "${SIDEBAR_DIR}/agy-cmux-bridge.py"
  cp -p "${SCRIPT_DIR}/sidebars/agy-statusline.py" "${SIDEBAR_DIR}/agy-statusline.py"
  chmod +x "${SIDEBAR_DIR}/agy-cmux-bridge.py" "${SIDEBAR_DIR}/agy-statusline.py"
  echo "  Installed Antigravity bridge -> ${SIDEBAR_DIR}/agy-cmux-bridge.py (+ agy-statusline.py, lib/bridge_fsm.py)"
fi

# 3. Wire pack into ~/.config/cmux/cmux.json (JSONC-safe, preserving comments & user config)
if [[ ! -f "$CMUX_JSON" ]]; then
  cat > "$CMUX_JSON" <<'JSON'
{
  "$schema": "https://raw.githubusercontent.com/manaflow-ai/cmux/main/web/data/cmux.schema.json",
  "schemaVersion": 1
}
JSON
elif ! grep -Fq "\"${PACK_REL}\"" "$CMUX_JSON"; then
  cp -p "$CMUX_JSON" "${CMUX_JSON}.${TS}.bak"
  echo "  Backed up ${CMUX_JSON} -> ${CMUX_JSON}.${TS}.bak"
fi

python3 - "$CMUX_JSON" "$PACK_REL" <<'PY'
import json, re, sys
from pathlib import Path

p = Path(sys.argv[1])
rel = sys.argv[2]
txt = p.read_text(encoding="utf-8")

if f'"{rel}"' in txt:
    print("  cmux.json already references pack.")
    sys.exit(0)

# If a "packs": [ ... ] array already exists, append inside it
m = re.search(r'("packs"\s*:\s*\[)', txt)
if m:
    idx = m.end()
    rest = txt[idx:]
    if rest.lstrip().startswith("]"):
        updated = txt[:idx] + f'"{rel}"' + rest
    else:
        updated = txt[:idx] + f'\n    "{rel}",' + rest
else:
    # Insert right after "schemaVersion": 1, (or opening brace)
    m2 = re.search(r'"schemaVersion"\s*:\s*\d+\s*,?', txt)
    if m2:
        matched = m2.group(0)
        replacement = matched.rstrip(",") + f',\n  "packs": ["{rel}"],'
        # If there are no other keys after schemaVersion, avoid trailing comma
        tail = "\n".join(l for l in txt[m2.end():].splitlines() if not l.lstrip().startswith("//")).strip()
        if tail == "}":
            replacement = matched.rstrip(",") + f',\n  "packs": ["{rel}"]'
        updated = txt[:m2.start()] + replacement + txt[m2.end():]
    else:
        updated = re.sub(r'^\{\s*', '{\n  "packs": ["' + rel + '"],\n', txt, count=1)

# Validate JSONC after stripping full-line // comments
stripped = "\n".join(l for l in updated.splitlines() if not l.lstrip().startswith("//"))
json.loads(stripped)
p.write_text(updated, encoding="utf-8")
print(f"  Wired pack into {p}")
PY

# 4. Wire Ghostty include into ~/.config/ghostty/config
if [[ ! -f "$GHOSTTY_CONFIG" ]]; then
  touch "$GHOSTTY_CONFIG"
fi

INCLUDE_LINE="config-file = ?${GHOSTTY_INCLUDE}"
if grep -Fq "$GHOSTTY_INCLUDE" "$GHOSTTY_CONFIG"; then
  echo "  Ghostty config already includes dark-trench."
else
  if [[ -s "$GHOSTTY_CONFIG" ]]; then
    cp -p "$GHOSTTY_CONFIG" "${GHOSTTY_CONFIG}.${TS}.bak"
    echo "  Backed up ${GHOSTTY_CONFIG} -> ${GHOSTTY_CONFIG}.${TS}.bak"
  fi
  printf '\n# cmux-dark-trench (pane padding & calm unfocused dimming)\n%s\n' "$INCLUDE_LINE" >> "$GHOSTTY_CONFIG"
  echo "  Added Ghostty include -> ${GHOSTTY_CONFIG}"
fi

# 5. Optional: wire Antigravity CLI bridge hooks into ~/.gemini/config/hooks.json
if [[ "$WITH_AGY_HOOKS" == "true" ]]; then
  mkdir -p "$(dirname "$AGY_HOOKS_JSON")"
  if [[ -f "$AGY_HOOKS_JSON" ]]; then
    cp -p "$AGY_HOOKS_JSON" "${AGY_HOOKS_JSON}.${TS}.bak"
    echo "  Backed up ${AGY_HOOKS_JSON} -> ${AGY_HOOKS_JSON}.${TS}.bak"
  fi
  python3 - "$AGY_HOOKS_JSON" "${SCRIPT_DIR}/hooks/antigravity-hooks.snippet.json" "${SIDEBAR_DIR}/agy-cmux-bridge.py" <<'PY'
import json, os, sys, tempfile
from pathlib import Path

hooks_path = Path(sys.argv[1])
snippet_path = Path(sys.argv[2])
bridge_path = sys.argv[3]

if not os.access(bridge_path, os.X_OK):
    raise SystemExit(f"Expected executable bridge script at {bridge_path}")

snippet_text = snippet_path.read_text(encoding="utf-8").replace(
    "$HOME/.config/cmux/sidebars/agy-cmux-bridge.py",
    bridge_path,
)
snippet = json.loads(snippet_text)

if hooks_path.exists():
    existing = json.loads(hooks_path.read_text(encoding="utf-8"))
    if not isinstance(existing, dict):
        raise SystemExit(f"Expected JSON object in {hooks_path}")
else:
    existing = {}

existing.pop("cmux", None)
existing["flight-strips-bridge"] = snippet["flight-strips-bridge"]
fd, tmp_name = tempfile.mkstemp(prefix=".hooks-", suffix=".json", dir=str(hooks_path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(existing, indent=2) + "\n")
    os.replace(tmp_name, hooks_path)
except Exception:
    try:
        os.unlink(tmp_name)
    except Exception:
        pass
    raise
print(f"  Wired single-writer flight-strips-bridge hooks into {hooks_path} (removed duplicate 'cmux' entry if present)")
PY
  if [[ -f "$ZSHRC" ]]; then
    if grep -Fq "CMUX_ANTIGRAVITY_HOOKS_DISABLED=1" "$ZSHRC"; then
      echo "  ~/.zshrc already exports CMUX_ANTIGRAVITY_HOOKS_DISABLED=1."
    else
      cp -p "$ZSHRC" "${ZSHRC}.${TS}.bak"
      echo "  Backed up ${ZSHRC} -> ${ZSHRC}.${TS}.bak"
      printf '\n# cmux-dark-trench (single-writer Antigravity bridge — prevent cmux auto-reinjecting duplicate hooks)\nexport CMUX_ANTIGRAVITY_HOOKS_DISABLED=1\n' >> "$ZSHRC"
      echo "  Exported CMUX_ANTIGRAVITY_HOOKS_DISABLED=1 in ${ZSHRC}"
    fi
  else
    printf '# cmux-dark-trench (single-writer Antigravity bridge — prevent cmux auto-reinjecting duplicate hooks)\nexport CMUX_ANTIGRAVITY_HOOKS_DISABLED=1\n' > "$ZSHRC"
    echo "  Created ${ZSHRC} with CMUX_ANTIGRAVITY_HOOKS_DISABLED=1"
  fi
fi

# 6. Optional: wire Password-mode zsh port-detection bridge into ~/.zshrc
if [[ "$WITH_ZSH_PORTS" == "true" ]]; then
  if [[ ! -f "$ZSHRC" ]]; then
    touch "$ZSHRC"
  fi
  ZSH_SOURCE_LINE="[[ -f \"${ZSH_PORTS_HOOK}\" ]] && source \"${ZSH_PORTS_HOOK}\""
  if grep -Fq "$ZSH_PORTS_HOOK" "$ZSHRC"; then
    echo "  ~/.zshrc already sources cmux-ports-password-mode.zsh."
  else
    if [[ -s "$ZSHRC" ]]; then
      cp -p "$ZSHRC" "${ZSHRC}.${TS}.bak"
      echo "  Backed up ${ZSHRC} -> ${ZSHRC}.${TS}.bak"
    fi
    printf '\n# cmux-dark-trench (Password-mode TTY & listening-port badge bridge)\n%s\n' "$ZSH_SOURCE_LINE" >> "$ZSHRC"
    echo "  Added Password-mode port bridge -> ${ZSHRC}"
  fi
fi

# 7. Validate, select sidebar, and reload cmux live
if [[ -n "$CMUX_BIN" ]]; then
  if [[ "$INSTALL_SIDEBAR" == "true" ]]; then
    if ! "$CMUX_BIN" sidebar validate flight-strips; then
      echo "  Warning: 'cmux sidebar validate flight-strips' failed (is cmux running?)." >&2
    fi
    if ! "$CMUX_BIN" sidebar select flight-strips; then
      echo "  Note: run 'cmux sidebar select flight-strips' once cmux is running." >&2
    fi
    if ! "$CMUX_BIN" sidebar reload flight-strips; then
      echo "  Note: run 'cmux sidebar reload flight-strips' once cmux is running." >&2
    fi
  fi
  "$CMUX_BIN" reload-config && echo "  Reloaded cmux live!" || echo "  Note: run 'cmux reload-config' once cmux is running."
else
  echo "  Note: cmux CLI not found in PATH; open cmux and run 'cmux reload-config'."
fi

echo ""
echo "Installed cmux-dark-trench!"

if [[ "$WITH_AGY_HOOKS" == "true" || "$WITH_ZSH_PORTS" == "true" ]]; then
  echo ""
  echo "Next steps:"
  echo "  1. Open a new pane (or run 'source ~/.zshrc') so your updated ~/.zshrc takes effect."
  if [[ "$WITH_AGY_HOOKS" == "true" ]]; then
    echo "  2. In Antigravity CLI (agy), run this once to enable Ruby Red 'approve' & background-task self-healing"
    echo "     (works immediately in already-running agy panes without restarting them):"
    echo "       /statusline ~/.config/cmux/sidebars/agy-statusline.py"
    LEGACY_STATUSLINE="${HOME}/.gemini/antigravity-cli/statusline.py"
    if [[ -f "$LEGACY_STATUSLINE" && ! -L "$LEGACY_STATUSLINE" ]]; then
      echo ""
      echo "  Warning: Found a standalone ${LEGACY_STATUSLINE} copy."
      echo "  If agy points to that file, symlink it so it stays in sync with cmux-dark-trench:"
      echo "       ln -sf ~/.config/cmux/sidebars/agy-statusline.py ~/.gemini/antigravity-cli/statusline.py"
    fi
  fi
fi

echo ""
echo "Try switching active-border presets anytime:"
echo "  cmux config preset calm-luminance      # zero active border (default)"
echo "  cmux config preset calm-stone-border   # 1px neutral warm stone"
echo "  cmux config preset calm-sage-border    # 1px muted eucalyptus"
