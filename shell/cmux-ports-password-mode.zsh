# cmux zsh integration for agent launchers, TTYs and listening ports
#
# Why this exists:
# When cmux Socket Control Mode is set to "Password" (required for mobile relay
# and authenticated remote control), cmux's built-in zsh integration sends
# `report_tty` and `ports_kick` over raw `nc -U "$CMUX_SOCKET_PATH"` without
# authenticating, so cmux silently rejects every call. As a result, new panes
# keep `tty=nil` and `ports=[]`, and listening dev servers never turn purple
# (`:port`) in custom sidebars like Flight Strips.
#
# This hook uses cmux's bundled CLI (`cmux rpc`), which authenticates
# automatically via the cmux environment/keychain while keeping Password mode
# intact. Source this file from ~/.zshrc:
#
#   [[ -f ~/.config/cmux/packs/dark-trench/cmux-ports-password-mode.zsh ]] && \
#     source ~/.config/cmux/packs/dark-trench/cmux-ports-password-mode.zsh

# A login shell can put NVM's codex ahead of the per-surface launcher that
# cmux already supplied. Resolve just the interactive command to that launcher.
# PATH stays intact so its real executable lookup and other commands still work.
# Recheck at the prompt because "nvm use" and PATH assignments clear zsh's hash.
if [[ -o interactive && -n "${CMUX_WORKSPACE_ID:-}" && -n "${CMUX_SURFACE_ID:-}" ]]; then
  _cmux_dt_prefer_codex_launcher() {
    emulate -L zsh
    [[ "${CMUX_CODEX_HOOKS_DISABLED:-0}" != 1 && "${CMUX_SURFACE_ID:-}" != *[^a-zA-Z0-9_-]* ]] || return 0
    (( ${+aliases[codex]} || ${+functions[codex]} )) && return 0
    local dir="$HOME/.cmuxterm/cmux-cli-shims/$CMUX_SURFACE_ID"
    # Never add a directory or revive a shim that cmux left off PATH.
    (( ${path[(Ie)$dir]} )) || return 0
    [[ -f "$dir/codex" && -x "$dir/codex" && -O "$dir/codex" && ! -L "$dir/codex" ]] || return 0
    builtin hash codex="$dir/codex"
  }
  autoload -Uz add-zsh-hook
  add-zsh-hook precmd _cmux_dt_prefer_codex_launcher
  _cmux_dt_prefer_codex_launcher
fi

# Guard against double-registration if sourced more than once
(( ${+_CMUX_DT_PORTS_HOOK_LOADED} )) && return 0

if [[ -n "${CMUX_WORKSPACE_ID:-}" && -n "${CMUX_SURFACE_ID:-}" \
   && -x "${CMUX_BUNDLED_CLI_PATH:-}" \
   && "${CMUX_SOCKET_PATH:-}" == /* && -S "${CMUX_SOCKET_PATH:-}" ]]; then
  typeset -g _CMUX_DT_PORTS_HOOK_LOADED=1
  typeset -g _CMUX_DT_TTY_REPORTED=0
  typeset -g _CMUX_DT_TTY_ATTEMPTS=0
  typeset -g _CMUX_DT_CMD_RAN=0
  # Marker file written ONLY after surface.report_tty exits 0 so a transient
  # startup failure retries cleanly instead of permanently disabling port scan.
  typeset -g _CMUX_DT_SAFE_SURF="${CMUX_SURFACE_ID//[^A-Za-z0-9._-]/_}"
  typeset -g _CMUX_DT_TTY_MARKER="${TMPDIR:-/tmp}/cmux-dt-tty-${UID}-$$-${_CMUX_DT_SAFE_SURF}"
  typeset -g _CMUX_DT_AGY_BRIDGE="${HOME}/.config/cmux/sidebars/agy-cmux-bridge.py"
  typeset -g _CMUX_DT_AGY_STOP_FILE="${AGY_CMUX_BRIDGE_CACHE_DIR:-${HOME}/.cache/cmux-agy}/stop-${_CMUX_DT_SAFE_SURF}.json"

  _cmux_dt_cleanup_marker() {
    [[ -n "${_CMUX_DT_TTY_MARKER:-}" ]] && rm -f "$_CMUX_DT_TTY_MARKER" 2>/dev/null || true
  }

  # Reclaim dead Antigravity sessions when zsh regains the interactive prompt
  # after an ungraceful agy exit (Ctrl+C / Ctrl+D / crash without SessionEnd).
  # Zero-fork fast path when no active stop-*.json exists or phase is already ended.
  _cmux_dt_reclaim_dead_agy() {
    [[ -x "$_CMUX_DT_AGY_BRIDGE" && -f "$_CMUX_DT_AGY_STOP_FILE" ]] || return 0
    local _state=""
    # json.dump writes no final newline. zsh returns 1 at EOF even with data.
    IFS= read -r _state < "$_CMUX_DT_AGY_STOP_FILE" 2>/dev/null || [[ -n "$_state" ]] || return 0
    [[ "$_state" == *'"phase": "ended"'* || "$_state" == *'"phase":"ended"'* ]] && return 0
    local _j
    for _j in "${(@v)jobtexts}"; do
      case "${_j## }" in
        agy|agy\ *|antigravity|antigravity\ *|*/agy|*/agy\ *|*/antigravity|*/antigravity\ *)
          return 0
          ;;
      esac
    done
    setopt local_options no_bg_nice no_monitor
    {
      "$_CMUX_DT_AGY_BRIDGE" shell-reclaim </dev/null >/dev/null 2>&1
    } >/dev/null 2>&1 &!
  }

  _cmux_dt_report_tty_and_kick() {
    setopt local_options no_bg_nice no_monitor
    local reason="$1"
    local cli="$CMUX_BUNDLED_CLI_PATH"
    local marker="$_CMUX_DT_TTY_MARKER"

    if (( ! _CMUX_DT_TTY_REPORTED )) && [[ -f "$marker" ]]; then
      _CMUX_DT_TTY_REPORTED=1
    fi

    if (( ! _CMUX_DT_TTY_REPORTED )) && (( _CMUX_DT_TTY_ATTEMPTS < 6 )); then
      local t="${TTY:-}"
      [[ -n "$t" && "$t" != "/dev/tty" ]] || t="$(tty 2>/dev/null || true)"
      t="${t##*/}"
      if [[ -n "$t" && "$t" != "tty" && "$t" != "not a tty" && "$t" != *\"* && "$t" != *\\* ]]; then
        (( _CMUX_DT_TTY_ATTEMPTS += 1 ))
        {
          if "$cli" rpc surface.report_tty "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"tty_name\":\"$t\"}" >/dev/null 2>&1; then
            : >| "$marker" 2>/dev/null || true
            "$cli" rpc surface.ports_kick "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"reason\":\"$reason\"}" >/dev/null 2>&1
          fi
        } >/dev/null 2>&1 &!
      fi
      return 0
    fi

    if (( _CMUX_DT_TTY_REPORTED )); then
      {
        "$cli" rpc surface.ports_kick "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"reason\":\"$reason\"}" >/dev/null 2>&1
      } >/dev/null 2>&1 &!
    fi
  }

  _cmux_dt_tty_precmd() {
    _cmux_dt_reclaim_dead_agy
    if (( ! _CMUX_DT_TTY_REPORTED )) && [[ -f "$_CMUX_DT_TTY_MARKER" ]]; then
      _CMUX_DT_TTY_REPORTED=1
    fi
    if (( ! _CMUX_DT_TTY_REPORTED )); then
      _cmux_dt_report_tty_and_kick command
    elif (( _CMUX_DT_CMD_RAN )); then
      _CMUX_DT_CMD_RAN=0
      _cmux_dt_report_tty_and_kick refresh
    fi
  }

  _cmux_dt_ports_preexec() {
    _CMUX_DT_CMD_RAN=1
    _cmux_dt_report_tty_and_kick command
  }

  autoload -Uz add-zsh-hook
  add-zsh-hook precmd _cmux_dt_tty_precmd
  add-zsh-hook preexec _cmux_dt_ports_preexec
  add-zsh-hook zshexit _cmux_dt_cleanup_marker
fi
