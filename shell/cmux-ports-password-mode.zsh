# cmux Password-mode TTY & listening-port bridge for zsh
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

if [[ -n "${CMUX_WORKSPACE_ID:-}" && -n "${CMUX_SURFACE_ID:-}" \
   && -x "${CMUX_BUNDLED_CLI_PATH:-}" \
   && "${CMUX_SOCKET_PATH:-}" == /* && -S "${CMUX_SOCKET_PATH:-}" ]]; then
  typeset -g _CMUX_DT_TTY_REPORTED=0
  typeset -g _CMUX_DT_CMD_RAN=0

  _cmux_dt_report_tty_and_kick() {
    setopt local_options no_bg_nice no_monitor
    local reason="$1"
    local cli="$CMUX_BUNDLED_CLI_PATH"
    if (( ! _CMUX_DT_TTY_REPORTED )); then
      local t="${TTY:-}"
      [[ -n "$t" && "$t" != "/dev/tty" ]] || t="$(tty 2>/dev/null || true)"
      t="${t##*/}"
      if [[ -n "$t" && "$t" != "tty" && "$t" != "not a tty" && "$t" != *\"* && "$t" != *\\* ]]; then
        _CMUX_DT_TTY_REPORTED=1
        {
          "$cli" rpc surface.report_tty "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"tty_name\":\"$t\"}" >/dev/null 2>&1 \
            && "$cli" rpc surface.ports_kick "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"reason\":\"$reason\"}" >/dev/null 2>&1
        } >/dev/null 2>&1 &!
      fi
      return 0
    fi
    {
      "$cli" rpc surface.ports_kick "{\"workspace_id\":\"$CMUX_WORKSPACE_ID\",\"surface_id\":\"$CMUX_SURFACE_ID\",\"reason\":\"$reason\"}" >/dev/null 2>&1
    } >/dev/null 2>&1 &!
  }

  _cmux_dt_tty_precmd() {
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
fi
