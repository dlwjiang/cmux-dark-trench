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
PACK_REL="./packs/dark-trench"

INSTALL_SIDEBAR=true
UNINSTALL=false

for arg in "$@"; do
  case "$arg" in
    --no-sidebar) INSTALL_SIDEBAR=false ;;
    --uninstall)  UNINSTALL=true ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./install.sh [options]

Options:
  --no-sidebar   Install only the Dark Trench pane styling (skip flight-strips sidebar)
  --uninstall    Remove pack references, Ghostty include, and installed pack files
  -h, --help     Show this help message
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
echo "  Installed pack -> ${PACK_DIR}"

# 2. Copy custom sidebar files
if [[ "$INSTALL_SIDEBAR" == "true" ]]; then
  cp -p "${SCRIPT_DIR}/sidebars/flight-strips.js" "${SIDEBAR_DIR}/flight-strips.js"
  cp -p "${SCRIPT_DIR}/sidebars/agy-title.py" "${SIDEBAR_DIR}/agy-title.py"
  chmod +x "${SIDEBAR_DIR}/agy-title.py"
  echo "  Installed sidebar -> ${SIDEBAR_DIR}/flight-strips.js (+ agy-title.py)"
fi

# 3. Wire pack into ~/.config/cmux/cmux.json (JSONC-safe, preserving comments & user config)
if [[ -f "$CMUX_JSON" ]]; then
  cp -p "$CMUX_JSON" "${CMUX_JSON}.${TS}.bak"
  echo "  Backed up ${CMUX_JSON} -> ${CMUX_JSON}.${TS}.bak"
else
  cat > "$CMUX_JSON" <<'JSON'
{
  "$schema": "https://raw.githubusercontent.com/manaflow-ai/cmux/main/web/data/cmux.schema.json",
  "schemaVersion": 1
}
JSON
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
if [[ -f "$GHOSTTY_CONFIG" ]]; then
  cp -p "$GHOSTTY_CONFIG" "${GHOSTTY_CONFIG}.${TS}.bak"
  echo "  Backed up ${GHOSTTY_CONFIG} -> ${GHOSTTY_CONFIG}.${TS}.bak"
else
  touch "$GHOSTTY_CONFIG"
fi

INCLUDE_LINE="config-file = ?${GHOSTTY_INCLUDE}"
if grep -Fq "$GHOSTTY_INCLUDE" "$GHOSTTY_CONFIG"; then
  echo "  Ghostty config already includes dark-trench."
else
  printf '\n# cmux-dark-trench (pane padding & calm unfocused dimming)\n%s\n' "$INCLUDE_LINE" >> "$GHOSTTY_CONFIG"
  echo "  Added Ghostty include -> ${GHOSTTY_CONFIG}"
fi

# 5. Validate, select sidebar, and reload cmux live
if [[ -n "$CMUX_BIN" ]]; then
  if [[ "$INSTALL_SIDEBAR" == "true" ]]; then
    "$CMUX_BIN" sidebar validate flight-strips || true
    "$CMUX_BIN" sidebar select flight-strips || true
  fi
  "$CMUX_BIN" reload-config && echo "  Reloaded cmux live!" || echo "  Note: run 'cmux reload-config' once cmux is running."
else
  echo "  Note: cmux CLI not found in PATH; open cmux and run 'cmux reload-config'."
fi

echo ""
echo "Installed cmux-dark-trench!"
echo "Try switching active-border presets anytime:"
echo "  cmux config preset calm-luminance      # zero active border (default)"
echo "  cmux config preset calm-stone-border   # 1px neutral warm stone"
echo "  cmux config preset calm-sage-border    # 1px muted eucalyptus"
