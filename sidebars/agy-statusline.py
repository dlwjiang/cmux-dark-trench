#!/usr/bin/env python3
"""Design-forward statusLine & terminal title renderer for Antigravity CLI (agy).

Usage:
  statusline.py [--style chip|editorial|minimal] [--light]
                [--no-path] [--max-path-segments 4] [--no-hint]
                [--no-cost] [--no-quota] [--no-branch] [--no-sandbox]
                [--show-artifacts] [--no-cmux-confirm]
  statusline.py --title
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time

# --- ANSI TrueColor helpers -------------------------------------------------

RESET = "\033[0m"
BOLD = "\033[1m"


def fg(r: int, g: int, b: int) -> str:
    return f"\033[38;2;{r};{g};{b}m"


def bg(r: int, g: int, b: int) -> str:
    return f"\033[48;2;{r};{g};{b}m"


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def vis_len(s: str) -> int:
    return len(ANSI_RE.sub("", s))


def get_term_width(payload: dict) -> int | None:
    for key in ("terminal_width", "width", "columns"):
        val = payload.get(key)
        if isinstance(val, int) and val >= 20:
            return val
    try:
        with open("/dev/tty", "rb") as tty:
            res = fcntl.ioctl(tty.fileno(), termios.TIOCGWINSZ, b"\x00" * 8)
            _, cols, _, _ = struct.unpack("HHHH", res)
            if cols >= 20:
                return cols
    except OSError:
        pass
    env_cols = os.environ.get("COLUMNS", "")
    if env_cols.isdigit() and int(env_cols) >= 20:
        return int(env_cols)
    return None


# --- Fast pure-Python Git branch lookup (<0.3ms, no subprocess) -------------


def read_git_branch(start_dir: str | None) -> str:
    if not start_dir:
        return ""
    cur = os.path.abspath(start_dir)
    for _ in range(12):
        dot_git = os.path.join(cur, ".git")
        git_dir = None
        if os.path.isdir(dot_git):
            git_dir = dot_git
        elif os.path.isfile(dot_git):
            try:
                with open(dot_git, "r", encoding="utf-8", errors="ignore") as f:
                    line = f.readline().strip()
                if line.startswith("gitdir:"):
                    rel = line[7:].strip()
                    git_dir = rel if os.path.isabs(rel) else os.path.normpath(os.path.join(cur, rel))
            except OSError:
                return ""
        if git_dir:
            head_path = os.path.join(git_dir, "HEAD")
            try:
                with open(head_path, "r", encoding="utf-8", errors="ignore") as f:
                    head = f.readline().strip()
                if head.startswith("ref: refs/heads/"):
                    return head[len("ref: refs/heads/") :]
                if head.startswith("ref: "):
                    return head.rsplit("/", 1)[-1]
                if len(head) >= 7:
                    return head[:7]
            except OSError:
                return ""
            return ""
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return ""


# --- Directory path formatting (capped to max segments) ---------------------


def format_cwd(payload: dict, max_segments: int = 4) -> str:
    ws = payload.get("workspace")
    cur_dir = (ws.get("current_dir") if isinstance(ws, dict) else None) or payload.get("cwd")
    if not cur_dir or not isinstance(cur_dir, str):
        return ""

    path = cur_dir.strip()
    if not path:
        return ""
    if path == "/":
        return "/"
    path = path.rstrip("/")
    if not path:
        return "/"

    max_seg = max(1, max_segments)
    home = os.path.expanduser("~").rstrip("/")

    if home and path == home:
        return "~"
    if home and path.startswith(home + "/"):
        rel = path[len(home) + 1 :]
        parts = ["~"] + [p for p in rel.split("/") if p]
        if len(parts) <= max_seg:
            return "/".join(parts)
        return "…/" + "/".join(parts[-max_seg:])

    parts = [p for p in path.split("/") if p]
    if not parts:
        return "/"
    if len(parts) <= max_seg:
        return ("/" if path.startswith("/") else "") + "/".join(parts)
    return "…/" + "/".join(parts[-max_seg:])


# --- Model, effort & family normalization -----------------------------------

EFFORT_ALIASES = {
    "low": ("low", 1),
    "medium": ("med", 2),
    "med": ("med", 2),
    "high": ("high", 3),
    "xhigh": ("xhigh", 4),
    "extra high": ("xhigh", 4),
    "max": ("max", 4),
}


def parse_model(model_obj: dict | None) -> tuple[str, str, int, str, bool]:
    """Return (short_name, effort_label, effort_level_0_to_4, family, is_fast)."""
    if not isinstance(model_obj, dict):
        return ("No model", "", 0, "idle", False)

    raw_name = (model_obj.get("display_name") or model_obj.get("id") or "").strip()
    raw_effort = (model_obj.get("effort") or "").strip().lower()

    if not raw_name:
        return ("No model", "", 0, "idle", False)

    # Extract trailing parenthetical effort, e.g. "Gemini 4 Neon (High)"
    m = re.search(r"\s*\(([^)]+)\)\s*$", raw_name)
    if m:
        paren = m.group(1).strip().lower()
        if paren in EFFORT_ALIASES:
            if not raw_effort:
                raw_effort = paren
            raw_name = raw_name[: m.start()].strip()

    effort_label, effort_level = EFFORT_ALIASES.get(raw_effort, (raw_effort, 0))

    # Strip repetitive vendor/version prefixes
    short = raw_name
    short = re.sub(r"^Gemini\s+[\d.]+\s+", "", short, flags=re.IGNORECASE)
    short = re.sub(r"^Claude\s+[\d.]+\s+", "", short, flags=re.IGNORECASE)
    short = re.sub(r"^Claude\s+", "", short, flags=re.IGNORECASE)
    short = short.strip() or raw_name

    lower = f"{raw_name} {model_obj.get('id', '')}".lower()
    is_fast = bool(re.search(r"\b(flash|lite|mini|haiku|nano)\b", lower))

    if re.search(r"\bneon\b", lower):
        family = "neon"
    elif re.search(r"\bargon\b", lower):
        family = "argon"
    elif re.search(r"\b(carbon|pro|ultra|astra)\b", lower):
        family = "carbon"
    elif re.search(r"\b(hydrogen|flash|lite)\b", lower):
        family = "hydrogen"
    elif re.search(r"\b(claude|opus|sonnet|haiku)\b", lower):
        family = "claude"
    elif re.search(r"\b(gpt|codex|sol|o1|o3|o4)\b", lower):
        family = "gpt"
    else:
        family = "default"

    return (short, effort_label, effort_level, family, is_fast)


# --- Theme palettes (refined muted TrueColor) -------------------------------


def get_theme(light: bool) -> dict:
    if light:
        return {
            "text": fg(26, 30, 38),
            "muted": fg(104, 112, 124),
            "faint": fg(160, 168, 180),
            "rule": fg(216, 222, 230),
            "families": {
                "neon":     (fg(194, 74, 84),   bg(249, 235, 237)),
                "argon":    (fg(104, 86, 198),  bg(239, 237, 250)),
                "carbon":   (fg(182, 114, 24),  bg(250, 241, 226)),
                "hydrogen": (fg(42, 134, 130),  bg(231, 245, 244)),
                "claude":   (fg(184, 96, 66),   bg(249, 238, 233)),
                "gpt":      (fg(46, 138, 90),   bg(232, 245, 238)),
                "default":  (fg(76, 102, 184),  bg(235, 239, 248)),
                "idle":     (fg(120, 128, 140), bg(238, 240, 244)),
            },
            "modes": {
                "plan":         (fg(62, 114, 196), bg(233, 241, 252)),
                "accept-edits": (fg(42, 136, 88),  bg(231, 245, 237)),
                "auto":         (fg(196, 72, 80),  bg(250, 234, 236)),
            },
            "chips": {
                "task":     (fg(40, 132, 136), bg(231, 244, 245)),
                "artifact": (fg(114, 88, 196), bg(240, 237, 250)),
                "sandbox":  (fg(66, 126, 94),  bg(234, 244, 238)),
            },
            "ok":   fg(62, 138, 124),
            "warn": fg(188, 118, 28),
            "crit": fg(198, 66, 74),
            "track": fg(208, 214, 222),
        }
    return {
        "text": fg(238, 241, 246),
        "muted": fg(134, 143, 158),
        "faint": fg(84, 92, 106),
        "rule": fg(46, 51, 62),
        "families": {
            "neon":     (fg(232, 128, 136), bg(48, 33, 38)),
            "argon":    (fg(162, 148, 246), bg(37, 35, 53)),
            "carbon":   (fg(232, 172, 92),  bg(49, 40, 29)),
            "hydrogen": (fg(110, 198, 194), bg(29, 44, 46)),
            "claude":   (fg(224, 144, 114), bg(47, 36, 32)),
            "gpt":      (fg(116, 198, 152), bg(29, 44, 37)),
            "default":  (fg(139, 162, 240), bg(34, 39, 51)),
            "idle":     (fg(114, 122, 136), bg(34, 38, 46)),
        },
        "modes": {
            "plan":         (fg(128, 180, 242), bg(29, 40, 55)),
            "accept-edits": (fg(116, 198, 152), bg(28, 44, 37)),
            "auto":         (fg(238, 132, 136), bg(53, 32, 36)),
        },
        "chips": {
            "task":     (fg(112, 198, 200), bg(28, 44, 47)),
            "artifact": (fg(174, 154, 242), bg(39, 35, 53)),
            "sandbox":  (fg(122, 176, 146), bg(30, 41, 36)),
        },
        "ok":   fg(114, 180, 168),
        "warn": fg(228, 168, 86),
        "crit": fg(232, 114, 122),
        "track": fg(60, 66, 78),
    }


# --- Widget builders --------------------------------------------------------


def state_dot(agent_state: str, is_fast: bool, family: str, accent: str, theme: dict) -> str:
    st = (agent_state or "").strip().lower()
    if st in ACTIVE_AGENT_STATES:
        return f"{BOLD}{accent}◈{RESET}"
    if st in BLOCKED_AGENT_STATES:
        return f"{BOLD}{theme['warn']}◉{RESET}"
    if is_fast or family == "idle":
        return f"{accent}○"
    return f"{accent}●"


def effort_pips(level: int, accent: str, theme: dict) -> str:
    if level <= 0:
        return ""
    pip_col = theme["warn"] if level >= 4 else accent
    filled = "▪" * min(level, 4)
    empty = "▫" * max(0, 4 - level)
    return f"{pip_col}{filled}{theme['faint']}{empty}"


def make_chip(text: str, fg_col: str, bg_col: str) -> str:
    return f"{bg_col} {fg_col}{text} {RESET}"


def build_context_widget(payload: dict, theme: dict, bar_width: int = 8) -> str:
    ctx = payload.get("context_window")
    if not isinstance(ctx, dict) or ctx.get("used_percentage") is None:
        return ""
    try:
        pct = max(0, min(100, int(round(float(ctx["used_percentage"])))))
    except (ValueError, TypeError):
        return ""

    if pct >= 80:
        bar_col = theme["crit"]
    elif pct >= 55:
        bar_col = theme["warn"]
    else:
        bar_col = theme["ok"]

    filled = int(round((pct / 100.0) * bar_width))
    if pct > 0 and filled == 0:
        filled = 1
    empty = bar_width - filled
    bar = f"{bar_col}{'━' * filled}{theme['track']}{'─' * empty}{RESET}"
    pct_col = bar_col if pct >= 55 else theme["muted"]
    out = f"{bar} {pct_col}{pct}%{RESET}"

    if payload.get("exceeds_200k_tokens"):
        out += f" {theme['warn']}200k+{RESET}"
    return out


def format_duration_short(seconds: int | float | None) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    secs = int(seconds)
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days >= 1:
        return f"{days}d{hours}h" if hours else f"{days}d"
    if hours >= 1:
        return f"{hours}h{mins}m" if mins and hours < 6 else f"{hours}h"
    return f"{max(1, mins)}m"


def build_quota_widget(payload: dict, theme: dict) -> str:
    quota = payload.get("quota")
    if not isinstance(quota, dict) or not quota:
        return ""

    lowest_frac = None
    lowest_reset = None
    for bucket in quota.values():
        if not isinstance(bucket, dict):
            continue
        frac = bucket.get("remaining_fraction")
        if isinstance(frac, (int, float)):
            if lowest_frac is None or frac < lowest_frac:
                lowest_frac = float(frac)
                lowest_reset = bucket.get("reset_in_seconds")

    if lowest_frac is None:
        return ""

    pct = max(0, min(100, int(round(lowest_frac * 100))))
    if pct <= 15:
        col, glyph = theme["crit"], "◔"
    elif pct <= 35:
        col, glyph = theme["warn"], "◑"
    elif pct <= 70:
        col, glyph = theme["muted"], "◕"
    else:
        col, glyph = theme["ok"], "●"

    label = f"{col}{glyph} {pct}%{RESET}"
    if pct <= 35:
        dur = format_duration_short(lowest_reset)
        if dur:
            label += f"{theme['faint']}·{dur}{RESET}"
    return label


def build_cost_widget(payload: dict, theme: dict) -> str:
    cost = payload.get("cost")
    if not isinstance(cost, dict):
        return ""
    total = cost.get("total_usd")
    if not isinstance(total, (int, float)) or total <= 0:
        return ""
    col = theme["warn"] if total >= 2.0 else theme["muted"]
    prefix = "~" if cost.get("estimated") else ""
    if total < 0.01:
        return f"{col}{prefix}${total:.3f}{RESET}"
    return f"{col}{prefix}${total:.2f}{RESET}"


def build_branch_widget(payload: dict, theme: dict) -> str:
    branch = ""
    dirty = False
    vcs = payload.get("vcs")
    if isinstance(vcs, dict):
        branch = str(vcs.get("branch") or "")
        dirty = bool(vcs.get("dirty"))

    if not branch:
        ws = payload.get("workspace")
        cur_dir = (ws.get("current_dir") if isinstance(ws, dict) else None) or payload.get("cwd")
        branch = read_git_branch(cur_dir)

    if not branch:
        return ""
    if len(branch) > 22:
        branch = branch[:21] + "…"
    star = f"{theme['warn']}*{RESET}" if dirty else ""
    return f"{theme['muted']}{branch}{star}{RESET}"


def build_left_chips(
    payload: dict,
    theme: dict,
    style: str,
    show_path: bool,
    show_sandbox: bool,
    show_artifacts: bool = False,
    max_path_segments: int = 4,
) -> list[tuple[int, str]]:
    """Return ordered list of (priority, rendered_chunk); priority 0 is always kept."""
    name, effort_label, effort_level, family, is_fast = parse_model(payload.get("model"))
    accent, surf = theme["families"].get(family, theme["families"]["default"])
    dot = state_dot(payload.get("agent_state", ""), is_fast, family, accent, theme)
    pips = effort_pips(effort_level, accent, theme)

    chunks: list[tuple[int, str]] = []

    # 0. Model primary identity
    if style == "chip":
        inner = f"{dot}{surf} {BOLD}{theme['text']}{name}{RESET}{surf}"
        if pips:
            inner += f"  {pips}"
        elif effort_label:
            inner += f" {theme['muted']}· {effort_label}"
        chunks.append((0, f"{surf} {inner} {RESET}"))
    elif style == "editorial":
        item = f"{dot} {BOLD}{theme['text']}{name}{RESET}"
        if effort_label:
            item += f" {theme['faint']}·{RESET} {theme['muted']}{effort_label}{RESET}"
        chunks.append((0, item))
    else:  # minimal
        item = f"{dot} {BOLD}{theme['text']}{name}{RESET}"
        if pips:
            item += f"  {pips}{RESET}"
        elif effort_label:
            item += f" {theme['muted']}· {effort_label}{RESET}"
        chunks.append((0, item))

    # 1. Cycle mode chip (plan / accept-edits / auto)
    mode = (payload.get("cycle_mode") or "").strip().lower()
    if mode in theme["modes"]:
        m_fg, m_bg = theme["modes"][mode]
        if style == "chip":
            chunks.append((1, make_chip(mode, m_fg, m_bg)))
        else:
            chunks.append((1, f"{m_fg}{mode}{RESET}"))

    # 2. Progressive-disclosure task count chip
    tasks = payload.get("task_count")
    if isinstance(tasks, int) and tasks > 0:
        t_label = f"{tasks} task" if tasks == 1 else f"{tasks} tasks"
        t_fg, t_bg = theme["chips"]["task"]
        if style == "chip":
            chunks.append((2, make_chip(t_label, t_fg, t_bg)))
        else:
            chunks.append((2, f"{t_fg}{t_label}{RESET}"))

    # 3. Progressive-disclosure artifact count chip (off by default; agy can emit stale counts across /clear)
    if show_artifacts:
        artifacts = payload.get("artifact_count")
        if isinstance(artifacts, int) and artifacts > 0:
            a_label = f"{artifacts} artifact" if artifacts == 1 else f"{artifacts} artifacts"
            a_fg, a_bg = theme["chips"]["artifact"]
            if style == "chip":
                chunks.append((3, make_chip(a_label, a_fg, a_bg)))
            else:
                chunks.append((3, f"{a_fg}{a_label}{RESET}"))

    # 4. Sandbox status (compact subtle chip when enabled)
    if show_sandbox:
        sb = payload.get("sandbox")
        if isinstance(sb, dict) and sb.get("enabled") is True:
            s_fg, s_bg = theme["chips"]["sandbox"]
            if style == "chip":
                chunks.append((4, make_chip("sandbox", s_fg, s_bg)))
            else:
                chunks.append((4, f"{s_fg}sandbox{RESET}"))

    # 5. Current working directory path (replaces /model hint; capped at max_path_segments)
    if show_path:
        cwd_str = format_cwd(payload, max_segments=max_path_segments)
        if cwd_str:
            chunks.append((5, f"{theme['muted']}{cwd_str}{RESET}"))

    return chunks


def compose_line(
    left_chunks: list[tuple[int, str]],
    right_items: list[tuple[int, str]],
    width: int | None,
    theme: dict,
) -> str:
    sep_l = " "
    sep_r = f" {theme['faint']}·{RESET} "

    active_left = [c for c in left_chunks if c[1]]
    active_right = [r for r in right_items if r[1]]

    if width is None:
        left_s = sep_l.join(c[1] for c in active_left)
        right_s = sep_r.join(r[1] for r in active_right)
        return f"{left_s}    {right_s}" if right_s else left_s

    usable = max(width - 2, 36)

    def render_pair(l_list, r_list):
        ls = sep_l.join(x[1] for x in l_list)
        rs = sep_r.join(x[1] for x in r_list)
        return ls, rs

    # Gracefully shed lowest-priority items until everything fits on one crisp line
    while True:
        left_s, right_s = render_pair(active_left, active_right)
        needed = vis_len(left_s) + (2 + vis_len(right_s) if right_s else 0)
        if needed <= usable:
            break

        # Drop lowest-priority (highest priority number) item across both sides,
        # never dropping priority 0 (model chip).
        droppable = []
        for idx, (prio, _) in enumerate(active_left):
            if prio > 0:
                droppable.append((prio, "L", idx))
        for idx, (prio, _) in enumerate(active_right):
            if prio > 0:
                droppable.append((prio, "R", idx))

        if not droppable:
            break
        droppable.sort(key=lambda t: t[0], reverse=True)
        _, side, idx = droppable[0]
        if side == "L":
            active_left.pop(idx)
        else:
            active_right.pop(idx)

    left_s, right_s = render_pair(active_left, active_right)
    if not right_s:
        return left_s
    gap = usable - vis_len(left_s) - vis_len(right_s)
    if gap >= 2:
        return f"{left_s}{' ' * gap}{right_s}"
    return f"{left_s}  {right_s}"


def render_status(payload: dict, args: argparse.Namespace) -> str:
    theme = get_theme(args.light)
    width = get_term_width(payload)
    bar_w = 5 if (width is not None and width < 85) else 8

    right_items: list[tuple[int, str]] = []
    if not args.no_branch:
        b = build_branch_widget(payload, theme)
        if b:
            right_items.append((2, b))

    ctx = build_context_widget(payload, theme, bar_width=bar_w)
    if ctx:
        right_items.append((1, ctx))

    if not args.no_quota:
        q = build_quota_widget(payload, theme)
        if q:
            right_items.append((3, q))

    if not args.no_cost:
        c = build_cost_widget(payload, theme)
        if c:
            right_items.append((4, c))

    show_path = not (args.no_path or args.no_hint)
    max_segs = max(1, args.max_path_segments)

    # On narrower panes, progressively shorten path segments (e.g. 4 -> 3 -> 2 -> 1)
    # before compose_line sheds the path completely.
    chosen_left: list[tuple[int, str]] | None = None
    if show_path and width is not None:
        usable = max(width - 2, 36)
        sep_r = f" {theme['faint']}·{RESET} "
        right_s = sep_r.join(r[1] for r in right_items if r[1])
        right_w = (2 + vis_len(right_s)) if right_s else 0
        for seg in range(max_segs, 0, -1):
            cand = build_left_chips(
                payload,
                theme,
                style=args.style,
                show_path=True,
                show_sandbox=not args.no_sandbox,
                show_artifacts=args.show_artifacts,
                max_path_segments=seg,
            )
            left_s = " ".join(c[1] for c in cand if c[1])
            chosen_left = cand
            if vis_len(left_s) + right_w <= usable:
                break

    if chosen_left is None:
        chosen_left = build_left_chips(
            payload,
            theme,
            style=args.style,
            show_path=show_path,
            show_sandbox=not args.no_sandbox,
            show_artifacts=args.show_artifacts,
            max_path_segments=max_segs,
        )

    line = compose_line(chosen_left, right_items, width, theme)

    if args.style == "editorial":
        _, _, effort_level, family, _ = parse_model(payload.get("model"))
        rule_w = max((width - 2) if width else 64, 30)
        rule_col = theme["warn"] if (family == "carbon" or effort_level >= 4) else theme["rule"]
        return f"{rule_col}{'─' * rule_w}{RESET}\n{line}"

    return line


def render_title(payload: dict) -> str:
    name, effort_label, effort_level, family, _ = parse_model(payload.get("model"))
    st = (payload.get("agent_state") or "").strip().lower()
    active = _is_active_work(st, _extract_task_count(payload))

    glyph = "◈" if active else ("◆" if (family == "carbon" or effort_level >= 4) else "●")
    tag = f"{name} ({effort_label})" if effort_label else name

    mode = (payload.get("cycle_mode") or "").strip().lower()
    if mode == "auto":
        tag += " · auto"
    elif mode == "plan":
        tag += " · plan"

    ws = payload.get("workspace")
    cur_dir = (ws.get("current_dir") if isinstance(ws, dict) else None) or payload.get("cwd")
    project = os.path.basename(str(cur_dir).rstrip("/")) if cur_dir else ""

    conv_title = (payload.get("conversation_title") or "").strip()
    if conv_title and len(conv_title) <= 28:
        suffix = f"{project} — {conv_title}" if project else conv_title
    else:
        suffix = project

    if suffix:
        return f"{glyph} {tag} · {suffix}"
    return f"{glyph} {tag}"


# --- cmux tool-confirmation Ruby bridge (wait-free render, serialized worker) -

ACTIVE_AGENT_STATES = {
    "thinking",
    "running",
    "tool_call",
    "tool_use",
    "calling_tools",
    "working",
    "streaming",
    "generating",
}

BLOCKED_AGENT_STATES = {
    "waiting",
    "permission",
    "blocked",
    "approval",
}

IDLE_AGENT_STATES = {
    "idle",
    "ready",
    "stopped",
    "canceled",
    "cancelled",
}

ACTIVE_WORKER_TTL_SECS = 4 * 3600
CANCEL_ELIGIBLE_WORKING_EVENTS = {"PreInvocation", "PostAsk"}


def _extract_task_count(payload: dict) -> int:
    for key in ("task_count", "taskCount"):
        val = payload.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return 0


def _is_active_work(agent_state: str, task_count: int = 0) -> bool:
    return (agent_state in ACTIVE_AGENT_STATES) or (task_count > 0)


def _is_confirmation_pending(payload: dict, agent_state: str) -> bool:
    if payload.get("tool_confirmation_pending") is True:
        return True
    if payload.get("toolConfirmationPending") is True:
        return True
    return agent_state in BLOCKED_AGENT_STATES

AGY_PROCESS_NAMES = {
    "agy",
    "antigravity",
    "agy-cli",
    "antigravity-cli",
}

PENDING_ASK_TTL_SECS = 24 * 3600
DEFAULT_IDLE_SETTLE_GRACE_SECS = 3.0
RETRY_DISPATCH_BACKOFF_SECS = 1.5
BG_RECHECK_DELAY_SECS = 0.6


def _as_float(val: object, default: float = 0.0) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return default


def _idle_settle_grace_secs() -> float:
    raw = os.environ.get("AGY_STATUSLINE_IDLE_SETTLE_SECS", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.0 <= val <= 30.0:
                return val
        except ValueError:
            pass
    return DEFAULT_IDLE_SETTLE_GRACE_SECS


def _bg_check_interval_secs() -> float:
    raw = os.environ.get("AGY_STATUSLINE_BG_CHECK_SECS", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.0 <= val <= 300.0:
                return val
        except ValueError:
            pass
    # Older panes started before CMUX_ANTIGRAVITY_HOOKS_DISABLED=1 was exported
    # may still have cmux's duplicate Stop hook fire; poll slightly faster there.
    if os.environ.get("CMUX_ANTIGRAVITY_HOOKS_DISABLED", "").strip() == "1":
        return 10.0
    return 3.0


def _idle_heal_grace_secs() -> float:
    raw = os.environ.get("AGY_STATUSLINE_IDLE_HEAL_GRACE_SECS", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.0 <= val <= 300.0:
                return val
        except ValueError:
            pass
    return 2.0


def _cmux_hook_sessions_path() -> str:
    override = os.environ.get("AGY_CMUX_HOOK_SESSIONS_PATH", "").strip()
    if override:
        return override
    return os.path.expanduser("~/.cmuxterm/antigravity-hook-sessions.json")


def _cmux_session_is_stopped(conv_id: str) -> bool:
    """Return True if cmux's Antigravity hook session store marks conv_id stopped/idle."""
    if not conv_id:
        return False
    data = _read_json_file(_cmux_hook_sessions_path())
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return False
    rec = sessions.get(conv_id)
    if not isinstance(rec, dict):
        return False
    hook_ev = str(rec.get("hookEventName") or "").strip().lower()
    if hook_ev in ("stop", "sessionend"):
        return True
    if hook_ev == "notification":
        # Never clobber an active cmux Notification (Ruby needs_input).
        return False
    lifecycle = str(rec.get("agentLifecycle") or "").strip().lower()
    runtime = str(rec.get("runtimeStatus") or "").strip().lower()
    return lifecycle == "idle" or runtime == "idle"


def _cmux_session_is_working(conv_id: str) -> bool:
    """Return True if cmux's Antigravity hook session store still marks conv_id working."""
    if not conv_id:
        return False
    data = _read_json_file(_cmux_hook_sessions_path())
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return False
    rec = sessions.get(conv_id)
    if not isinstance(rec, dict):
        target = conv_id.strip().lower()
        for k, v in sessions.items():
            if isinstance(k, str) and k.strip().lower() == target and isinstance(v, dict):
                rec = v
                break
    if not isinstance(rec, dict):
        return False
    hook_ev = str(rec.get("hookEventName") or "").strip().lower()
    if hook_ev in ("stop", "sessionend", "notification", "sessionstart"):
        return False
    lifecycle = str(rec.get("agentLifecycle") or "").strip().lower()
    runtime = str(rec.get("runtimeStatus") or "").strip().lower()
    if lifecycle in ("idle", "ended", "needs_input") or runtime in ("idle", "ended", "needs_input"):
        return False
    return (
        runtime == "working"
        or lifecycle in ("running", "working")
        or hook_ev in ("preinvocation", "prompt-submit", "userpromptsubmit")
    )


def _cmux_cache_dir() -> str:
    override = os.environ.get("AGY_CMUX_BRIDGE_CACHE_DIR", "").strip()
    base = override or os.path.expanduser("~/.cache/cmux-agy")
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        return base
    except Exception:
        return ""


def _safe_surface_key(surface_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", surface_id.strip())


def _confirm_state_path(surface_id: str) -> str:
    cache_dir = _cmux_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-confirm-{_safe_surface_key(surface_id)}.json")


def _confirm_obs_path(surface_id: str) -> str:
    cache_dir = _cmux_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-obs-{_safe_surface_key(surface_id)}.json")


def _confirm_lock_path(surface_id: str, suffix: str = "dispatch.lock") -> str:
    cache_dir = _cmux_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"statusline-confirm-{_safe_surface_key(surface_id)}.{suffix}")


def _stop_state_path(surface_id: str) -> str:
    cache_dir = _cmux_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"stop-{_safe_surface_key(surface_id)}.json")


def _bridge_clobber_path(surface_id: str) -> str:
    cache_dir = _cmux_cache_dir()
    if not cache_dir or not surface_id:
        return ""
    return os.path.join(cache_dir, f"bridge-clobber-{_safe_surface_key(surface_id)}.json")


def _read_json_file(path: str) -> dict:
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json_atomic(path: str, data: dict) -> bool:
    if not path:
        return False
    parent = os.path.dirname(path)
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=parent)
        try:
            os.fchmod(fd, 0o600)
        except Exception:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp_path, path)
        return True
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
        return False


def _is_pid_alive(pid: object) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _find_owning_agy_pid_via_ps() -> int | None:
    """Resolve the live owning `agy` ancestor PID in a single `ps` call."""
    try:
        proc = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,comm="],
            capture_output=True,
            text=True,
            timeout=0.25,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None

    table: dict[int, tuple[int, str]] = {}
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        table[int(parts[0])] = (int(parts[1]), parts[2].strip())

    cur_pid = os.getppid()
    seen: set[int] = set()
    for _ in range(12):
        if cur_pid <= 1 or cur_pid in seen:
            return None
        seen.add(cur_pid)
        entry = table.get(cur_pid)
        if entry is None:
            return None
        ppid, comm = entry
        base = os.path.basename(comm).lower()
        if base in AGY_PROCESS_NAMES and _is_pid_alive(cur_pid):
            return cur_pid
        if ppid <= 1 or ppid == cur_pid:
            return None
        cur_pid = ppid
    return None


def _resolve_owner_pid(conv_id: str, obs: dict, state: dict) -> int | None:
    """Resolve verified live owning `agy` PID without repeated `ps` calls."""
    explicit = os.environ.get("AGY_CMUX_OWNER_PID", "").strip().lower()
    if explicit in ("0", "none"):
        return None
    for env_name in ("AGY_CMUX_OWNER_PID", "CMUX_ANTIGRAVITY_PID"):
        raw = os.environ.get(env_name, "").strip()
        if raw.isdigit():
            pid = int(raw)
            if _is_pid_alive(pid):
                return pid

    for src in (obs, state):
        if not isinstance(src, dict):
            continue
        cached_pid = src.get("ownerPid")
        cached_conv = str(src.get("ownerConvId") or "").strip()
        if conv_id and cached_conv and cached_conv != conv_id:
            continue
        if _is_pid_alive(cached_pid):
            return int(cached_pid)

    return _find_owning_agy_pid_via_ps()


def _verified_worker_owner_pid(
    obs: dict,
    state: dict,
    expected_conv: str = "",
    strict_conv: bool = False,
) -> int | None:
    """Strictly fail-closed PID check for worker `hooks enqueue` calls.

    Never falls back to unverified env or python3's own PID. When `strict_conv`
    is True (e.g. retiring an abandoned conversation across a switch), only
    accept a live PID recorded for that exact conversation so we never attribute
    an old session's stop event to a brand-new `agy` process.
    """
    candidates: list[object] = []
    for src in (state, obs):
        if not isinstance(src, dict):
            continue
        cached_pid = src.get("ownerPid")
        cached_conv = str(src.get("ownerConvId") or "").strip()
        if expected_conv and cached_conv and cached_conv != expected_conv:
            continue
        if strict_conv and expected_conv and cached_conv != expected_conv:
            continue
        candidates.append(cached_pid)

    if not strict_conv:
        for env_name in ("AGY_CMUX_OWNER_PID", "CMUX_ANTIGRAVITY_PID"):
            raw = os.environ.get(env_name, "").strip()
            if raw.isdigit():
                candidates.append(int(raw))

    for pid in candidates:
        if _is_pid_alive(pid):
            return int(pid)
    return None


def _resolve_cmux_bin() -> str:
    env_bin = os.environ.get("CMUX_BUNDLED_CLI_PATH", "").strip()
    if env_bin and os.access(env_bin, os.X_OK):
        return env_bin
    app_bin = "/Applications/cmux.app/Contents/Resources/bin/cmux"
    if os.access(app_bin, os.X_OK):
        return app_bin
    return shutil.which("cmux") or ""


def _resolve_socket() -> str:
    sock = os.environ.get("CMUX_SOCKET_PATH", "").strip()
    if sock and os.path.exists(sock):
        return sock
    default_sock = os.path.expanduser("~/.local/state/cmux/cmux.sock")
    if os.path.exists(default_sock):
        return default_sock
    return ""


def _run_cmux(
    args: list[str],
    stdin_obj: dict | None = None,
    extra_env: dict[str, str] | None = None,
) -> bool:
    # Import only in the worker. A standalone statusline can still render.
    try:
        from lib.turn_identity import deliver
    except ModuleNotFoundError:
        return _send_cmux(args, stdin_obj, extra_env)
    return deliver(
        args, stdin_obj, _cmux_cache_dir(), _safe_surface_key(os.environ.get("CMUX_SURFACE_ID", "")),
        _read_json_file, _write_json_atomic,
        lambda body: _send_cmux(args, body, extra_env),
    )


def _send_cmux(args, stdin_obj, extra_env) -> bool:
    cmux_bin = _resolve_cmux_bin()
    sock = _resolve_socket()
    if not cmux_bin or not sock:
        return False
    env = os.environ.copy()
    env.pop("CMUX_ANTIGRAVITY_HOOKS_DISABLED", None)
    env["CMUXTERM_CLI_RESPONSE_TIMEOUT_SEC"] = "1.5"
    if extra_env:
        env.update(extra_env)
    stdin_text = json.dumps(stdin_obj) if stdin_obj is not None else None
    try:
        proc = subprocess.run(
            [cmux_bin, "--socket", sock, *args],
            input=stdin_text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            env=env,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _has_active_pending_asks_doc(stop_state: dict, now: float) -> bool:
    raw = stop_state.get("pendingAsks")
    if isinstance(raw, dict):
        for key, val in raw.items():
            if not isinstance(key, str) or not key or not isinstance(val, dict):
                continue
            ts_f = _as_float(val.get("ts"))
            if ts_f > 0 and (now - ts_f) > PENDING_ASK_TTL_SECS:
                continue
            return True
        return False
    if bool(stop_state.get("askPending")):
        ts_f = _as_float(stop_state.get("ts"))
        if ts_f <= 0 or (now - ts_f) <= PENDING_ASK_TTL_SECS:
            return True
    return False


def _has_active_pending_asks(surface_id: str, now: float) -> bool:
    """Return True if agy-cmux-bridge.py tracks an open ask_question on this surface."""
    return _has_active_pending_asks_doc(_read_json_file(_stop_state_path(surface_id)), now)


def _has_active_workers_doc(stop_state: dict, now: float) -> bool:
    """Return True if agy-cmux-bridge.py tracks active swarm or subagent workers."""
    if bool(stop_state.get("swarmActive")):
        return True
    raw = stop_state.get("activeWorkers")
    if isinstance(raw, dict):
        for key, val in raw.items():
            if not isinstance(key, str) or not key.strip():
                continue
            ts_f = _as_float(val)
            if ts_f > 0 and (now - ts_f) > ACTIVE_WORKER_TTL_SECS:
                continue
            return True
    return False


def _silent_cancel_candidate(
    surface_id: str,
    conv_id: str,
    agent_state: str,
    task_count: int,
    is_pending: bool,
    now: float,
) -> tuple[bool, float]:
    """Return (eligible, stop_ts) if agy is idle while bridge is still stuck working.

    Antigravity CLI (`agy`) does not emit a `Stop` hook when the user presses
    `Esc` to cancel an in-flight turn, leaving `stop-<surface>.json` at
    `phase == "working"` (`event in ("PreInvocation", "PostAsk")`) and cmux
    stuck on Amber `running`. Strictly excludes `StopSuppressed` / `SwarmWait`,
    active swarm/subagent workers, background tasks, and open Ruby gates.
    """
    if is_pending or task_count > 0 or not conv_id:
        return False, 0.0
    if agent_state not in IDLE_AGENT_STATES:
        return False, 0.0
    stop_path = _stop_state_path(surface_id)
    if not stop_path or not os.path.exists(stop_path):
        return False, 0.0
    stop_state = _read_json_file(stop_path)
    if str(stop_state.get("phase") or "").strip().lower() != "working":
        return False, 0.0
    rec_conv = str(stop_state.get("convId") or "").strip()
    if rec_conv != conv_id:
        return False, 0.0
    ev = str(stop_state.get("event") or "").strip()
    if ev not in CANCEL_ELIGIBLE_WORKING_EVENTS:
        return False, 0.0
    if _has_active_pending_asks_doc(stop_state, now):
        return False, 0.0
    if _has_active_workers_doc(stop_state, now):
        return False, 0.0
    return True, _as_float(stop_state.get("ts"))


def _mark_stop_state_settled(
    surface_id: str,
    conv_id: str,
    owner_pid: int | None,
    reason: str,
    now: float,
) -> None:
    """Update stuck working `stop-<surface>.json` to `idle` under dispatch.lock."""
    stop_path = _stop_state_path(surface_id)
    if not stop_path or not os.path.exists(stop_path):
        return
    cur_stop = _read_json_file(stop_path)
    if (
        not cur_stop
        or str(cur_stop.get("phase") or "").strip().lower() != "working"
        or str(cur_stop.get("convId") or "").strip() != conv_id
        or str(cur_stop.get("event") or "").strip() not in CANCEL_ELIGIBLE_WORKING_EVENTS
        or _has_active_pending_asks_doc(cur_stop, now)
        or _has_active_workers_doc(cur_stop, now)
    ):
        return
    settled_stop = {
        "phase": "idle",
        "event": "Stop",
        "convId": conv_id,
        "pendingAsks": {},
        "askPending": False,
        "unread": False,
        "activeWorkers": {},
        "swarmActive": False,
        "swarmCount": 0,
        "ts": now,
        "terminationReason": reason,
    }
    if owner_pid is not None:
        settled_stop["ownerPid"] = owner_pid
    _write_json_atomic(stop_path, settled_stop)


def _dropped_stop_heal_needed(
    surface_id: str,
    conv_id: str,
    agent_state: str,
    task_count: int,
    is_pending: bool,
    state: dict,
    now: float,
) -> tuple[bool, float]:
    """Return (needed, stop_ts) if bridge recorded `idle` but cmux missed the `stop`."""
    if is_pending or task_count > 0 or not conv_id:
        return False, 0.0
    if not agent_state or agent_state in ACTIVE_AGENT_STATES or agent_state in BLOCKED_AGENT_STATES:
        return False, 0.0
    stop_path = _stop_state_path(surface_id)
    if not stop_path or not os.path.exists(stop_path):
        return False, 0.0
    stop_state = _read_json_file(stop_path)
    if str(stop_state.get("phase") or "").strip().lower() != "idle":
        return False, 0.0
    rec_conv = str(stop_state.get("convId") or "").strip()
    if rec_conv != conv_id:
        return False, 0.0
    if _has_active_pending_asks(surface_id, now):
        return False, 0.0

    stop_ts = _as_float(stop_state.get("ts"))
    delivery_failed = bool(stop_state.get("stopDeliveryFailed"))
    if delivery_failed:
        return True, stop_ts

    if stop_ts > 0 and _as_float(state.get("lastIdleHealStopTs")) == stop_ts:
        return False, 0.0
    if stop_ts > 0 and (now - stop_ts) >= _idle_heal_grace_secs():
        if _cmux_session_is_working(conv_id):
            return True, stop_ts
        if surface_id and surface_id.strip().lower() != conv_id.strip().lower() and _cmux_session_is_working(surface_id):
            return True, stop_ts
    return False, 0.0


def _had_stop_or_end_since(surface_id: str, conv_id: str, since_ts: float) -> bool:
    """Return True if agy-cmux-bridge recorded Stop or SessionEnd after since_ts."""
    if since_ts <= 0:
        return False
    stop_state = _read_json_file(_stop_state_path(surface_id))
    ev = str(stop_state.get("event") or "").strip()
    if ev not in ("Stop", "SessionEnd"):
        return False
    rec_conv = str(stop_state.get("convId") or "").strip()
    if conv_id and rec_conv and rec_conv != conv_id:
        return False
    return _as_float(stop_state.get("ts")) > since_ts


def _bridge_clobber_ts(surface_id: str) -> float:
    """Return latest timestamp when bridge emitted a cmux prompt-submit."""
    clobber = _read_json_file(_bridge_clobber_path(surface_id))
    stop_state = _read_json_file(_stop_state_path(surface_id))
    return max(
        _as_float(clobber.get("ts")),
        _as_float(stop_state.get("cmuxPromptSubmitTs")),
        _as_float(stop_state.get("reassertTs")),
    )


def _bridge_clobbered_since(surface_id: str, applied_at: float) -> bool:
    """Return True if bridge emitted a cmux prompt-submit after our Ruby raise."""
    if applied_at <= 0:
        return False
    return _bridge_clobber_ts(surface_id) > applied_at


def _had_bridge_transition_since(surface_id: str, conv_id: str, since_ts: float) -> bool:
    """Return True if cmux already received a lifecycle transition after since_ts."""
    if since_ts <= 0:
        return False
    stop_state = _read_json_file(_stop_state_path(surface_id))
    rec_conv = str(stop_state.get("convId") or "").strip()
    same_conv = not (conv_id and rec_conv and rec_conv != conv_id)
    if same_conv:
        ev = str(stop_state.get("event") or "").strip()
        if ev in ("Stop", "PreInvocation", "SessionEnd") and _as_float(stop_state.get("ts")) > since_ts:
            return True
        if _as_float(stop_state.get("cmuxPromptSubmitTs")) > since_ts:
            return True
        if _as_float(stop_state.get("reassertTs")) > since_ts:
            return True
    clobber = _read_json_file(_bridge_clobber_path(surface_id))
    clob_conv = str(clobber.get("convId") or "").strip()
    if not (conv_id and clob_conv and clob_conv != conv_id):
        if _as_float(clobber.get("ts")) > since_ts:
            return True
    return False


def _extract_conv_id(payload: dict) -> str:
    for key in ("session_id", "conversation_id", "conversationId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_cwd(payload: dict) -> str:
    ws = payload.get("workspace")
    cur_dir = (ws.get("current_dir") if isinstance(ws, dict) else None) or payload.get("cwd")
    if isinstance(cur_dir, str) and cur_dir.strip():
        return cur_dir.strip()
    try:
        return os.getcwd()
    except OSError:
        return ""


def _with_file_lock(lock_path: str):
    """Open and exclusively lock `lock_path` (0o600); returns open file or None."""
    if not lock_path:
        return None
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        f = os.fdopen(fd, "r+", encoding="utf-8")
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        return f
    except Exception:
        return None


def _release_file_lock(f) -> None:
    if f is None:
        return
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        f.close()
    except Exception:
        pass


def _spawn_detached(flag: str, surface_id: str, owner_pid: int | None = None) -> None:
    child_env = os.environ.copy()
    if owner_pid is not None and _is_pid_alive(owner_pid):
        child_env["CMUX_ANTIGRAVITY_PID"] = str(owner_pid)
    else:
        child_env.pop("CMUX_ANTIGRAVITY_PID", None)
    try:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), flag, surface_id],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=child_env,
            start_new_session=True,
        )
    except Exception:
        pass


def _idle_check_worker(surface_id: str) -> None:
    """Detached timer helper: waits for idle settle grace WITHOUT holding locks."""
    if not surface_id:
        return
    if os.environ.get("AGY_CMUX_BRIDGE_DISABLED", "").strip() == "1":
        return
    if os.environ.get("AGY_STATUSLINE_NO_CMUX_CONFIRM", "").strip() == "1":
        return

    state = _read_json_file(_confirm_state_path(surface_id))
    if not state.get("needSettle"):
        return
    cleared_at = _as_float(state.get("clearedAt"))
    grace = _idle_settle_grace_secs()
    if cleared_at > 0:
        remaining = grace - (time.time() - cleared_at)
        if remaining > 0:
            time.sleep(min(remaining + 0.05, 31.0))
    _sync_cmux_confirm_worker(surface_id)


def _bg_recheck_worker(surface_id: str) -> None:
    """Detached timer helper: catches duplicate cmux Stop hooks right after turn yield."""
    if not surface_id:
        return
    if os.environ.get("AGY_CMUX_BRIDGE_DISABLED", "").strip() == "1":
        return
    if os.environ.get("AGY_STATUSLINE_NO_CMUX_CONFIRM", "").strip() == "1":
        return
    time.sleep(BG_RECHECK_DELAY_SECS)
    obs = _read_json_file(_confirm_obs_path(surface_id))
    if not obs or bool(obs.get("pending")) or _extract_task_count(obs) <= 0:
        return
    _sync_cmux_confirm_worker(surface_id)


def _sync_cmux_confirm_worker(surface_id: str) -> None:
    """Serialized worker that reconciles wait-free obs with cmux Ruby & bg-task state."""
    if not surface_id:
        return
    if os.environ.get("AGY_CMUX_BRIDGE_DISABLED", "").strip() == "1":
        return
    if os.environ.get("AGY_STATUSLINE_NO_CMUX_CONFIRM", "").strip() == "1":
        return

    workspace_id = os.environ.get("CMUX_WORKSPACE_ID", "").strip()
    obs_path = _confirm_obs_path(surface_id)
    state_path = _confirm_state_path(surface_id)
    dispatch_lock = _with_file_lock(_confirm_lock_path(surface_id, "dispatch.lock"))
    if dispatch_lock is None:
        return

    try:
        # Run up to 4 reconciliation passes in case `obs` changes while an RPC runs.
        for _ in range(4):
            obs = _read_json_file(obs_path)
            state = _read_json_file(state_path)
            if not obs and not state:
                return

            now = time.time()
            desired = bool(obs.get("pending")) if obs else False
            obs_conv = str(obs.get("convId") or "").strip()
            obs_cwd = str(obs.get("cwd") or "").strip()
            agent_state = str(obs.get("agentState") or "").strip().lower()
            task_count = _extract_task_count(obs)
            is_active = _is_active_work(agent_state, task_count)
            obs_ts = _as_float(obs.get("obsTs"))

            applied = bool(state.get("appliedPending"))
            applied_conv = str(state.get("appliedConvId") or "").strip()
            applied_at = _as_float(state.get("appliedAt"))
            need_mark_read = bool(state.get("needMarkRead"))
            need_settle = bool(state.get("needSettle"))
            raw_settle_conv = str(state.get("settleConvId") or "").strip()
            settle_conv = raw_settle_conv or applied_conv or obs_conv
            settle_source = str(state.get("settleSource") or "").strip()
            settle_anchor_ts = _as_float(state.get("settleAnchorTs")) or applied_at
            cleared_at = _as_float(state.get("clearedAt"))
            bg_asserted = bool(state.get("bgAsserted"))
            bg_asserted_conv = str(state.get("bgAssertedConvId") or "").strip()
            bg_asserted_at = _as_float(state.get("bgAssertedAt"))
            active_old_conv = (
                (applied_conv if applied else "")
                or (raw_settle_conv if need_settle else "")
                or (bg_asserted_conv if bg_asserted else "")
                or (applied_conv if need_mark_read else "")
            )
            conv_switched = bool(
                obs_conv
                and active_old_conv
                and obs_conv != active_old_conv
                and (applied or need_mark_read or need_settle or bg_asserted)
            )

            # Branch 0: Conversation switched while old conv still owns Ruby/settle/bg state.
            # Retire the OLD conversation cleanly (and retain retry flags if either RPC
            # fails) so cmux/flight-strips cannot keep picking the abandoned record.
            if conv_switched:
                if _has_active_pending_asks(surface_id, now):
                    state = dict(state)
                    state.update({
                        "appliedPending": False,
                        "appliedConvId": obs_conv,
                        "needMarkRead": False,
                        "needSettle": False,
                        "settleConvId": "",
                        "settleSource": "",
                        "settleAnchorTs": 0.0,
                        "bgAsserted": False,
                        "bgAssertedConvId": "",
                        "bgAssertedAt": 0.0,
                        "idleCheckScheduledFor": 0.0,
                        "ts": time.time(),
                    })
                    _write_json_atomic(state_path, state)
                    continue

                rem_mark_read = bool(workspace_id) and (applied or need_mark_read)
                if rem_mark_read:
                    if _run_cmux([
                        "mark-notification-read",
                        "--workspace", workspace_id,
                        "--surface", surface_id,
                    ]):
                        rem_mark_read = False

                # Strict conversation-scoped PID check: only emit stop for old conv
                # if its own verified process generation is still alive (e.g. /new or
                # /resume inside the same agy). If the old agy exited, do NOT attribute
                # its stop event to the new agy process's PID.
                old_pid = _verified_worker_owner_pid(
                    obs, state, expected_conv=active_old_conv, strict_conv=True,
                )
                old_anchor_ts = (
                    applied_at if applied
                    else settle_anchor_ts if need_settle
                    else bg_asserted_at
                )
                rem_stop = (
                    (applied or need_settle or bg_asserted)
                    and old_pid is not None
                    and not _had_stop_or_end_since(surface_id, active_old_conv, old_anchor_ts)
                )
                if rem_stop:
                    stop_payload = {
                        "conversationId": active_old_conv,
                        "session_id": active_old_conv,
                        "cwd": str(state.get("cwd") or obs_cwd or ""),
                        "hookEventName": "Stop",
                        "hook_event_name": "Stop",
                    }
                    if _run_cmux(
                        ["hooks", "enqueue", "antigravity", "stop"],
                        stdin_obj=stop_payload,
                        extra_env={"CMUX_ANTIGRAVITY_PID": str(old_pid)},
                    ):
                        rem_stop = False
                        _mark_stop_state_settled(
                            surface_id,
                            active_old_conv,
                            old_pid,
                            "STATUSLINE_CONV_SWITCH_STOP",
                            time.time(),
                        )

                state = dict(state)
                if rem_mark_read or rem_stop:
                    state.update({
                        "appliedPending": False,
                        "appliedConvId": active_old_conv,
                        "needMarkRead": rem_mark_read,
                        "needSettle": rem_stop,
                        "settleConvId": active_old_conv if rem_stop else "",
                        "settleSource": (
                            "confirm"
                            if (applied or settle_source == "confirm")
                            else (settle_source or "bg")
                        ),
                        "settleAnchorTs": old_anchor_ts if rem_stop else 0.0,
                        "bgAsserted": False,
                        "bgAssertedConvId": "",
                        "bgAssertedAt": 0.0,
                        "idleCheckScheduledFor": 0.0,
                        "ts": time.time(),
                    })
                    _write_json_atomic(state_path, state)
                    return

                state.update({
                    "appliedPending": False,
                    "appliedConvId": obs_conv,
                    "needMarkRead": False,
                    "needSettle": False,
                    "settleConvId": "",
                    "settleSource": "",
                    "settleAnchorTs": 0.0,
                    "bgAsserted": False,
                    "bgAssertedConvId": "",
                    "bgAssertedAt": 0.0,
                    "idleCheckScheduledFor": 0.0,
                    "ts": time.time(),
                })
                _write_json_atomic(state_path, state)
                continue

            # Branch 1: Raise Ruby (`needs_input`)
            if desired:
                clobbered = applied and _bridge_clobbered_since(surface_id, applied_at)
                if applied and not clobbered:
                    if need_mark_read or need_settle or bg_asserted:
                        state = dict(state)
                        state["needMarkRead"] = False
                        state["needSettle"] = False
                        state["settleConvId"] = ""
                        state["settleSource"] = ""
                        state["settleAnchorTs"] = 0.0
                        state["bgAsserted"] = False
                        state["bgAssertedConvId"] = ""
                        state["bgAssertedAt"] = 0.0
                        state["ts"] = now
                        _write_json_atomic(state_path, state)
                    return

                if not obs_conv:
                    return
                if _has_active_pending_asks(surface_id, now):
                    # agy-cmux-bridge.py owns Ruby for an open ask_question.
                    return
                if _had_stop_or_end_since(surface_id, obs_conv, obs_ts):
                    # Stop/SessionEnd already landed after this pending frame.
                    return
                owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=obs_conv)
                if owner_pid is None:
                    # Fail closed: never enqueue hooks without a verified live `agy` PID.
                    return

                notif = {
                    "conversationId": obs_conv,
                    "session_id": obs_conv,
                    "cwd": obs_cwd or str(state.get("cwd") or ""),
                    "hookEventName": "Notification",
                    "hook_event_name": "Notification",
                    "notification_type": "permission_prompt",
                    "notificationType": "permission_prompt",
                    "message": "Tool confirmation pending",
                }
                ok = _run_cmux(
                    ["hooks", "enqueue", "antigravity", "notification"],
                    stdin_obj=notif,
                    extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                )
                if not ok:
                    return

                applied_now = max(time.time(), _bridge_clobber_ts(surface_id))
                state = dict(state)
                state.update({
                    "appliedPending": True,
                    "appliedConvId": obs_conv,
                    "appliedAt": applied_now,
                    "cwd": obs_cwd or str(state.get("cwd") or ""),
                    "ownerPid": owner_pid,
                    "ownerConvId": obs_conv,
                    "needMarkRead": False,
                    "needSettle": False,
                    "settleConvId": "",
                    "settleSource": "",
                    "settleAnchorTs": 0.0,
                    "bgAsserted": False,
                    "bgAssertedConvId": "",
                    "bgAssertedAt": 0.0,
                    "idleCheckScheduledFor": 0.0,
                    "ts": applied_now,
                })
                _write_json_atomic(state_path, state)
                continue

            # Branch 2: Clear / Settle Ruby or bg-armed idle settle (`desired is False`)
            if applied or need_mark_read or need_settle:
                if _has_active_pending_asks(surface_id, now):
                    # Hand Ruby ownership back to open ask_question without clearing cmux.
                    state = dict(state)
                    state.update({
                        "appliedPending": False,
                        "needMarkRead": False,
                        "needSettle": False,
                        "settleConvId": "",
                        "settleSource": "",
                        "settleAnchorTs": 0.0,
                        "bgAsserted": False,
                        "bgAssertedConvId": "",
                        "bgAssertedAt": 0.0,
                        "idleCheckScheduledFor": 0.0,
                        "ts": now,
                    })
                    _write_json_atomic(state_path, state)
                    return

                if applied:
                    state = dict(state)
                    state.update({
                        "appliedPending": False,
                        "needMarkRead": bool(workspace_id),
                        "needSettle": True,
                        "settleConvId": applied_conv or obs_conv,
                        "settleSource": "confirm",
                        "settleAnchorTs": applied_at,
                        "clearedAt": now,
                        "idleCheckScheduledFor": 0.0,
                        "ts": now,
                    })
                    _write_json_atomic(state_path, state)
                    applied = False
                    need_mark_read = bool(workspace_id)
                    need_settle = True
                    settle_conv = str(state["settleConvId"])
                    settle_source = "confirm"
                    settle_anchor_ts = applied_at
                    cleared_at = now

                if need_mark_read:
                    if not workspace_id:
                        need_mark_read = False
                        state = dict(state)
                        state["needMarkRead"] = False
                        state["ts"] = time.time()
                        _write_json_atomic(state_path, state)
                    else:
                        ok_mr = _run_cmux([
                            "mark-notification-read",
                            "--workspace", workspace_id,
                            "--surface", surface_id,
                        ])
                        if ok_mr:
                            need_mark_read = False
                            state = dict(state)
                            state["needMarkRead"] = False
                            state["ts"] = time.time()
                            _write_json_atomic(state_path, state)

                if need_settle:
                    # Re-read the freshest wait-free observation right before mutating cmux
                    # so a rapid `pending -> running -> idle` sequence never sends a stale
                    # `prompt-submit`.
                    fresh_obs = _read_json_file(obs_path)
                    if fresh_obs:
                        fresh_conv = str(fresh_obs.get("convId") or "").strip()
                        if fresh_conv and settle_conv and fresh_conv != settle_conv:
                            # Conversation switched while mark-notification-read was in flight;
                            # restart reconciliation so Branch 0 retires `settle_conv` cleanly.
                            continue
                        if bool(fresh_obs.get("pending")):
                            state = dict(state)
                            state["needSettle"] = False
                            state["settleSource"] = ""
                            state["settleAnchorTs"] = 0.0
                            state["ts"] = time.time()
                            _write_json_atomic(state_path, state)
                            continue
                        agent_state = str(fresh_obs.get("agentState") or "").strip().lower()
                        task_count = _extract_task_count(fresh_obs)
                        is_active = _is_active_work(agent_state, task_count)
                        obs_cwd = str(fresh_obs.get("cwd") or obs_cwd).strip()
                        obs = fresh_obs

                    if _has_active_pending_asks(surface_id, time.time()):
                        state = dict(state)
                        state["needSettle"] = False
                        state["settleSource"] = ""
                        state["settleAnchorTs"] = 0.0
                        state["ts"] = time.time()
                        _write_json_atomic(state_path, state)
                        return

                    if not settle_conv or _had_bridge_transition_since(surface_id, settle_conv, settle_anchor_ts):
                        state = dict(state)
                        state["needSettle"] = False
                        state["settleConvId"] = ""
                        state["settleSource"] = ""
                        state["settleAnchorTs"] = 0.0
                        state["idleCheckScheduledFor"] = 0.0
                        state["ts"] = time.time()
                        _write_json_atomic(state_path, state)
                        return

                    if is_active:
                        if settle_source in ("bg", "cancel"):
                            # cmux is already working; cancel idle settle without emitting
                            # a redundant prompt-submit.
                            now_t = time.time()
                            state = dict(state)
                            state["needSettle"] = False
                            state["settleConvId"] = ""
                            state["settleSource"] = ""
                            state["settleAnchorTs"] = 0.0
                            state["idleCheckScheduledFor"] = 0.0
                            if settle_source == "bg" and task_count > 0 and agent_state not in ACTIVE_AGENT_STATES:
                                state["bgAsserted"] = True
                                state["bgAssertedConvId"] = settle_conv
                                state["bgAssertedAt"] = settle_anchor_ts or now_t
                            state["ts"] = now_t
                            _write_json_atomic(state_path, state)
                            return

                        owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=settle_conv)
                        if owner_pid is None:
                            state = dict(state)
                            state["needSettle"] = False
                            state["settleSource"] = ""
                            state["settleAnchorTs"] = 0.0
                            state["ts"] = time.time()
                            _write_json_atomic(state_path, state)
                            return

                        resume = {
                            "conversationId": settle_conv,
                            "session_id": settle_conv,
                            "cwd": obs_cwd or str(state.get("cwd") or ""),
                            "hookEventName": "PreInvocation",
                            "hook_event_name": "PreInvocation",
                        }
                        ok_ps = _run_cmux(
                            ["hooks", "enqueue", "antigravity", "prompt-submit"],
                            stdin_obj=resume,
                            extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                        )
                        if ok_ps:
                            now_t = time.time()
                            state = dict(state)
                            state["needSettle"] = False
                            state["settleConvId"] = ""
                            state["settleSource"] = ""
                            state["settleAnchorTs"] = 0.0
                            state["idleCheckScheduledFor"] = 0.0
                            if task_count > 0 and agent_state not in ACTIVE_AGENT_STATES:
                                state["bgAsserted"] = True
                                state["bgAssertedConvId"] = settle_conv
                                state["bgAssertedAt"] = now_t
                                state["lastBgCheckTs"] = now_t
                            state["ts"] = now_t
                            _write_json_atomic(state_path, state)
                        return

                    if settle_source == "cancel":
                        still_eligible, cur_stop_ts = _silent_cancel_candidate(
                            surface_id, settle_conv, agent_state, task_count, False, time.time(),
                        )
                        if not still_eligible or (settle_anchor_ts > 0 and cur_stop_ts > settle_anchor_ts):
                            state = dict(state)
                            state["needSettle"] = False
                            state["settleConvId"] = ""
                            state["settleSource"] = ""
                            state["settleAnchorTs"] = 0.0
                            state["idleCheckScheduledFor"] = 0.0
                            state["ts"] = time.time()
                            _write_json_atomic(state_path, state)
                            return

                    # Non-active / idle after clear: wait for the brief grace window so a
                    # lagging `thinking`/`running` redraw or `Stop` hook can settle naturally;
                    # if neither arrives, settle `working`/`needs_input -> idle` via `stop`.
                    grace = _idle_settle_grace_secs()
                    elapsed = (time.time() - cleared_at) if cleared_at > 0 else grace
                    if elapsed < grace:
                        if (
                            os.environ.get("AGY_STATUSLINE_SYNC_DISPATCH", "").strip() != "1"
                            and _as_float(state.get("idleCheckScheduledFor")) != cleared_at
                        ):
                            state = dict(state)
                            state["idleCheckScheduledFor"] = cleared_at
                            state["ts"] = time.time()
                            _write_json_atomic(state_path, state)
                            owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=settle_conv)
                            _spawn_detached("--cmux-idle-check", surface_id, owner_pid=owner_pid)
                        return

                    owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=settle_conv)
                    if owner_pid is None:
                        state = dict(state)
                        state["needSettle"] = False
                        state["settleSource"] = ""
                        state["settleAnchorTs"] = 0.0
                        state["ts"] = time.time()
                        _write_json_atomic(state_path, state)
                        return

                    cwd_val = obs_cwd or str(state.get("cwd") or "")
                    stop_payload = {
                        "conversationId": settle_conv,
                        "session_id": settle_conv,
                        "cwd": cwd_val,
                        "hookEventName": "Stop",
                        "hook_event_name": "Stop",
                    }
                    if settle_source == "cancel":
                        stop_payload["terminationReason"] = "USER_CANCELED"
                    ok_stop = _run_cmux(
                        ["hooks", "enqueue", "antigravity", "stop"],
                        stdin_obj=stop_payload,
                        extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                    )
                    if ok_stop:
                        if settle_source == "cancel":
                            if (
                                surface_id
                                and surface_id.strip().lower() != settle_conv.strip().lower()
                                and _cmux_session_is_working(surface_id)
                            ):
                                _run_cmux(
                                    ["hooks", "enqueue", "antigravity", "stop"],
                                    stdin_obj={
                                        "cwd": cwd_val,
                                        "hookEventName": "Stop",
                                        "hook_event_name": "Stop",
                                    },
                                    extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                                )
                            if workspace_id:
                                _run_cmux([
                                    "mark-notification-read",
                                    "--workspace", workspace_id,
                                    "--surface", surface_id,
                                ])
                        settled_now = time.time()
                        _mark_stop_state_settled(
                            surface_id,
                            settle_conv,
                            owner_pid,
                            (
                                "STATUSLINE_IDLE_CANCEL"
                                if settle_source == "cancel"
                                else f"STATUSLINE_{(settle_source or 'idle').upper()}_SETTLE"
                            ),
                            settled_now,
                        )
                        state = dict(state)
                        state["needSettle"] = False
                        state["settleConvId"] = ""
                        state["settleSource"] = ""
                        state["settleAnchorTs"] = 0.0
                        state["idleCheckScheduledFor"] = 0.0
                        state["ts"] = settled_now
                        _write_json_atomic(state_path, state)
                    return

                return

            # Branch 3: Background-task self-heal & silent-cancel settle (`desired is False`)
            # 3a: Background tasks finished/cancelled after we asserted working.
            if bg_asserted and task_count == 0:
                if (
                    is_active
                    or _has_active_pending_asks(surface_id, now)
                    or not bg_asserted_conv
                    or _had_bridge_transition_since(surface_id, bg_asserted_conv, bg_asserted_at)
                ):
                    state = dict(state)
                    state.update({
                        "bgAsserted": False,
                        "bgAssertedConvId": "",
                        "bgAssertedAt": 0.0,
                        "ts": now,
                    })
                    _write_json_atomic(state_path, state)
                    return

                # Task disappeared while agent stayed idle with no bridge Stop/PreInvocation:
                # arm the idle settle grace window so a cancelled task never leaves a ghost running.
                state = dict(state)
                state.update({
                    "bgAsserted": False,
                    "bgAssertedConvId": "",
                    "bgAssertedAt": 0.0,
                    "needSettle": True,
                    "settleConvId": bg_asserted_conv,
                    "settleSource": "bg",
                    "settleAnchorTs": bg_asserted_at,
                    "clearedAt": now,
                    "idleCheckScheduledFor": 0.0,
                    "ts": now,
                })
                _write_json_atomic(state_path, state)
                continue

            # 3b: Background tasks are running — heal cmux if a duplicate/stale Stop marked
            # this session idle (e.g. long-running panes started before CMUX_ANTIGRAVITY_HOOKS_DISABLED=1).
            if task_count > 0:
                if not obs_conv or _has_active_pending_asks(surface_id, now):
                    return
                if _had_stop_or_end_since(surface_id, obs_conv, obs_ts):
                    return

                if _cmux_session_is_stopped(obs_conv):
                    owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=obs_conv)
                    if owner_pid is None:
                        return
                    if workspace_id:
                        _run_cmux([
                            "mark-notification-read",
                            "--workspace", workspace_id,
                            "--surface", surface_id,
                        ])
                    resume = {
                        "conversationId": obs_conv,
                        "session_id": obs_conv,
                        "cwd": obs_cwd or str(state.get("cwd") or ""),
                        "hookEventName": "PreInvocation",
                        "hook_event_name": "PreInvocation",
                    }
                    ok_ps = _run_cmux(
                        ["hooks", "enqueue", "antigravity", "prompt-submit"],
                        stdin_obj=resume,
                        extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                    )
                    if ok_ps:
                        healed_now = time.time()
                        state = dict(state)
                        state.update({
                            "bgAsserted": True,
                            "bgAssertedConvId": obs_conv,
                            "bgAssertedAt": healed_now,
                            "lastBgCheckTs": healed_now,
                            "cwd": obs_cwd or str(state.get("cwd") or ""),
                            "ownerPid": owner_pid,
                            "ownerConvId": obs_conv,
                            "ts": healed_now,
                        })
                        _write_json_atomic(state_path, state)
                    return

                # cmux already considers this session working — record check timestamp.
                bg_yield_ts = _as_float(obs.get("bgYieldTs"))
                need_recheck = (
                    agent_state not in ACTIVE_AGENT_STATES
                    and os.environ.get("CMUX_ANTIGRAVITY_HOOKS_DISABLED", "").strip() != "1"
                    and os.environ.get("AGY_STATUSLINE_SYNC_DISPATCH", "").strip() != "1"
                    and bg_yield_ts > 0
                    and (now - bg_yield_ts) < 2.0
                    and _as_float(state.get("bgRecheckScheduledFor")) != bg_yield_ts
                )
                state = dict(state)
                state["lastBgCheckTs"] = now
                state["ts"] = now
                if need_recheck:
                    state["bgRecheckScheduledFor"] = bg_yield_ts
                _write_json_atomic(state_path, state)
                if need_recheck:
                    owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=obs_conv)
                    _spawn_detached("--cmux-bg-recheck", surface_id, owner_pid=owner_pid)
                return

            # Branch 4: Dropped-stop self-heal (`desired is False`, `task_count == 0`).
            # If agy-cmux-bridge already transitioned this conversation to `idle` (either
            # flagged `stopDeliveryFailed` or cmux's session store is still stuck on
            # `working` past the grace window) and agy reports idle with 0 tasks, flush
            # the missed `stop` once.
            need_idle_heal, heal_stop_ts = _dropped_stop_heal_needed(
                surface_id, obs_conv, agent_state, task_count, desired, state, now,
            )
            if need_idle_heal:
                owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=obs_conv)
                if owner_pid is None:
                    return
                stop_path = _stop_state_path(surface_id)
                stop_state = _read_json_file(stop_path)
                delivery_failed = bool(stop_state.get("stopDeliveryFailed"))
                conv_stuck = delivery_failed or _cmux_session_is_working(obs_conv)
                fallback_stuck = (
                    bool(surface_id)
                    and surface_id.strip().lower() != obs_conv.strip().lower()
                    and _cmux_session_is_working(surface_id)
                )
                cwd_val = obs_cwd or str(state.get("cwd") or "")
                ok_stop = True
                if conv_stuck:
                    stop_payload = {
                        "conversationId": obs_conv,
                        "session_id": obs_conv,
                        "cwd": cwd_val,
                        "hookEventName": "Stop",
                        "hook_event_name": "Stop",
                    }
                    ok_stop = _run_cmux(
                        ["hooks", "enqueue", "antigravity", "stop"],
                        stdin_obj=stop_payload,
                        extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                    )
                ok_fallback = True
                if fallback_stuck:
                    ok_fallback = _run_cmux(
                        ["hooks", "enqueue", "antigravity", "stop"],
                        stdin_obj={
                            "cwd": cwd_val,
                            "hookEventName": "Stop",
                            "hook_event_name": "Stop",
                        },
                        extra_env={"CMUX_ANTIGRAVITY_PID": str(owner_pid)},
                    )
                if ok_stop and ok_fallback:
                    healed_now = time.time()
                    stop_state = _read_json_file(stop_path)
                    if (
                        stop_state
                        and stop_state.get("stopDeliveryFailed")
                        and str(stop_state.get("convId") or "").strip() == obs_conv
                        and str(stop_state.get("phase") or "").strip().lower() == "idle"
                    ):
                        stop_state = dict(stop_state)
                        stop_state.pop("stopDeliveryFailed", None)
                        _write_json_atomic(stop_path, stop_state)
                    state = dict(state)
                    state.update({
                        "lastIdleHealTs": healed_now,
                        "lastIdleHealStopTs": heal_stop_ts,
                        "cwd": cwd_val,
                        "ownerPid": owner_pid,
                        "ownerConvId": obs_conv,
                        "ts": healed_now,
                    })
                    _write_json_atomic(state_path, state)
                return

            # Branch 5: Silent foreground-turn cancel (`Esc` without `Stop` hook).
            # Bridge is still in `phase == "working"` (`PreInvocation` / `PostAsk`) with
            # no active swarm/subagent workers or open asks, while agy reports `idle` with
            # 0 background tasks: arm the idle-settle grace window so cmux does not stay
            # stuck on Amber `running`.
            cancel_eligible, cancel_stop_ts = _silent_cancel_candidate(
                surface_id, obs_conv, agent_state, task_count, desired, now,
            )
            if cancel_eligible:
                anchor_ts = max(cancel_stop_ts, _bridge_clobber_ts(surface_id))
                if anchor_ts <= 0:
                    anchor_ts = now
                owner_pid = _verified_worker_owner_pid(obs, state, expected_conv=obs_conv)
                state = dict(state)
                state.update({
                    "needSettle": True,
                    "settleConvId": obs_conv,
                    "settleSource": "cancel",
                    "settleAnchorTs": anchor_ts,
                    "clearedAt": now,
                    "idleCheckScheduledFor": 0.0,
                    "cwd": obs_cwd or str(state.get("cwd") or ""),
                    "ts": now,
                })
                if owner_pid is not None:
                    state["ownerPid"] = owner_pid
                    state["ownerConvId"] = obs_conv
                _write_json_atomic(state_path, state)
                continue

            return
    finally:
        _release_file_lock(dispatch_lock)


def sync_cmux_confirmation(payload: dict, payload_valid: bool) -> None:
    """Wait-free observer for agy's `tool_confirmation_pending` & background tasks -> detached worker."""
    if not payload_valid:
        return
    if os.environ.get("AGY_CMUX_BRIDGE_DISABLED", "").strip() == "1":
        return
    if os.environ.get("AGY_STATUSLINE_NO_CMUX_CONFIRM", "").strip() == "1":
        return

    surface_id = os.environ.get("CMUX_SURFACE_ID", "").strip()
    if not surface_id:
        return

    agent_state = str(payload.get("agent_state") or "").strip().lower()
    task_count = _extract_task_count(payload)
    is_pending = _is_confirmation_pending(payload, agent_state)
    conv_id = _extract_conv_id(payload)
    is_active = _is_active_work(agent_state, task_count)

    obs_path = _confirm_obs_path(surface_id)
    state_path = _confirm_state_path(surface_id)
    if not obs_path or not state_path:
        return

    # Ultra-fast hot path: when neither pending nor running background tasks and no prior state exists,
    # do zero I/O unless a dropped-stop heal or silent-cancel settle is needed.
    if not is_pending and task_count == 0 and not os.path.exists(obs_path) and not os.path.exists(state_path):
        now_fast = time.time()
        if (
            not _dropped_stop_heal_needed(surface_id, conv_id, agent_state, task_count, is_pending, {}, now_fast)[0]
            and not _silent_cancel_candidate(surface_id, conv_id, agent_state, task_count, is_pending, now_fast)[0]
        ):
            return

    now = time.time()
    obs = _read_json_file(obs_path)
    state = _read_json_file(state_path)

    prev_pending = bool(obs.get("pending")) if obs else bool(state.get("appliedPending"))
    prev_agent_state = str(obs.get("agentState") or "").strip().lower()
    prev_task_count = _extract_task_count(obs)
    prev_was_active = _is_active_work(prev_agent_state, prev_task_count)
    prev_conv = str(obs.get("convId") or state.get("appliedConvId") or "").strip()
    applied = bool(state.get("appliedPending"))
    applied_conv = str(state.get("appliedConvId") or "").strip()
    applied_at = _as_float(state.get("appliedAt"))
    need_mark_read = bool(state.get("needMarkRead"))
    need_settle = bool(state.get("needSettle"))
    cleared_at = _as_float(state.get("clearedAt"))
    bg_asserted = bool(state.get("bgAsserted"))
    bg_asserted_conv = str(state.get("bgAssertedConvId") or "").strip()
    last_bg_check = _as_float(state.get("lastBgCheckTs"))
    last_spawn = _as_float(obs.get("lastSpawnTs"))

    effective_conv = conv_id or prev_conv
    active_old_conv = (
        (applied_conv if applied else "")
        or (str(state.get("settleConvId") or "").strip() if need_settle else "")
        or (bg_asserted_conv if bg_asserted else "")
        or (applied_conv if need_mark_read else "")
    )
    conv_switched = bool(effective_conv and active_old_conv and effective_conv != active_old_conv)
    obs_changed = (
        (not obs)
        or (is_pending != prev_pending)
        or (agent_state != prev_agent_state)
        or (task_count != prev_task_count)
        or (effective_conv != prev_conv)
    )

    prev_state_active = prev_agent_state in ACTIVE_AGENT_STATES
    cur_state_active = agent_state in ACTIVE_AGENT_STATES
    last_idle_heal = _as_float(state.get("lastIdleHealTs"))
    idle_heal_due = False
    if (
        not is_pending
        and task_count == 0
        and not cur_state_active
        and agent_state not in BLOCKED_AGENT_STATES
        and (obs_changed or (now - max(last_idle_heal, last_spawn)) >= RETRY_DISPATCH_BACKOFF_SECS)
    ):
        idle_heal_due, _ = _dropped_stop_heal_needed(
            surface_id, effective_conv, agent_state, task_count, is_pending, state, now,
        )

    cancel_due = False
    cancel_stop_ts = 0.0
    if (
        not is_pending
        and task_count == 0
        and not applied
        and not need_mark_read
        and not need_settle
        and not bg_asserted
        and not idle_heal_due
        and agent_state in IDLE_AGENT_STATES
    ):
        cancel_due, cancel_stop_ts = _silent_cancel_candidate(
            surface_id, effective_conv, agent_state, task_count, is_pending, now,
        )

    if (
        not is_pending
        and task_count == 0
        and not applied
        and not need_mark_read
        and not need_settle
        and not bg_asserted
        and not obs_changed
        and not idle_heal_due
        and not cancel_due
    ):
        return

    pending_edge = is_pending != prev_pending
    clobbered = applied and is_pending and _bridge_clobbered_since(surface_id, applied_at)
    bg_active = (not is_pending) and (task_count > 0)
    bg_edge = (task_count > 0) != (prev_task_count > 0)
    bg_turn_yielded = bg_active and prev_state_active and (not cur_state_active)
    bg_check_due = (
        bg_active
        and (not cur_state_active)
        and (now - max(last_bg_check, last_spawn)) >= _bg_check_interval_secs()
    )
    bg_cleared = bg_asserted and (not is_pending) and (task_count == 0)

    work_pending = (
        (is_pending and ((not applied) or conv_switched or clobbered))
        or ((not is_pending) and (applied or need_mark_read or need_settle))
        or bg_cleared
        or (bg_active and (bg_edge or bg_turn_yielded or bg_check_due or (not obs)))
        or idle_heal_due
        or cancel_due
    )
    idle_settle_due = (
        (not is_pending)
        and need_settle
        and (not is_active)
        and cleared_at > 0
        and (now - cleared_at) >= _idle_settle_grace_secs()
    )
    urgent_change = (
        pending_edge
        or (need_settle and is_active and not prev_was_active)
        or (conv_switched and (applied or need_mark_read or need_settle or bg_asserted or is_pending))
        or clobbered
        or idle_settle_due
        or bg_edge
        or bg_turn_yielded
        or bg_cleared
        or bg_check_due
        or (idle_heal_due and obs_changed)
        or (cancel_due and (obs_changed or cancel_stop_ts > last_spawn))
    )
    retry_due = (now - last_spawn) >= RETRY_DISPATCH_BACKOFF_SECS
    # Always dispatch on any pending edge even if an in-flight worker hasn't persisted
    # `appliedPending` yet, so a fast `True -> False` cannot be missed.
    should_spawn = pending_edge or (work_pending and (urgent_change or retry_due))

    if not (obs_changed or should_spawn):
        return

    owner_pid = _resolve_owner_pid(effective_conv, obs, state)
    cwd = _extract_cwd(payload)
    edge_ts = now if (is_pending != prev_pending or not obs) else _as_float(obs.get("edgeTs"), now)
    bg_yield_ts = now if bg_turn_yielded else (_as_float(obs.get("bgYieldTs")) if bg_active else 0.0)
    new_obs = {
        "pending": is_pending,
        "agentState": agent_state,
        "taskCount": task_count,
        "convId": effective_conv,
        "cwd": cwd or str(obs.get("cwd") or ""),
        "ownerPid": owner_pid,
        "ownerConvId": effective_conv if owner_pid is not None else "",
        "obsTs": now,
        "edgeTs": edge_ts,
        "bgYieldTs": bg_yield_ts,
        "lastSpawnTs": now if should_spawn else last_spawn,
    }
    _write_json_atomic(obs_path, new_obs)

    if not should_spawn:
        return

    if os.environ.get("AGY_STATUSLINE_SYNC_DISPATCH", "").strip() == "1":
        _sync_cmux_confirm_worker(surface_id)
        return

    _spawn_detached("--cmux-sync-surface", surface_id, owner_pid=owner_pid)


def _maybe_log_debug_payload(payload: dict, payload_valid: bool, args: argparse.Namespace) -> None:
    """Opt-in diagnostic logger for raw statusLine payloads (zero I/O unless enabled)."""
    cache_dir = _cmux_cache_dir()
    env_on = os.environ.get("AGY_STATUSLINE_DEBUG_LOG", "").strip() == "1"
    flag_path = os.path.join(cache_dir, "statusline-debug.enabled") if cache_dir else ""
    if not env_on and not (flag_path and os.path.exists(flag_path)):
        return
    if not cache_dir:
        return
    log_path = os.path.join(cache_dir, "statusline-debug.jsonl")
    try:
        if os.path.exists(log_path) and os.path.getsize(log_path) >= 128 * 1024:
            os.replace(log_path, log_path + ".1")
        scalars = {}
        for k, v in payload.items():
            if isinstance(v, (bool, int, float, type(None))):
                scalars[k] = v
            elif isinstance(v, str):
                scalars[k] = v[:80]
            elif isinstance(v, dict):
                scalars[k] = list(v.keys())[:12]
            elif isinstance(v, list):
                scalars[k] = f"list[{len(v)}]"
        rec = {
            "ts": round(time.time(), 3),
            "surf": os.environ.get("CMUX_SURFACE_ID", "")[:8],
            "ws": os.environ.get("CMUX_WORKSPACE_ID", "")[:8],
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "valid": payload_valid,
            "noConfirmFlag": bool(getattr(args, "no_cmux_confirm", False)),
            "noConfirmEnv": os.environ.get("AGY_STATUSLINE_NO_CMUX_CONFIRM", ""),
            "bridgeDisabled": os.environ.get("AGY_CMUX_BRIDGE_DISABLED", ""),
            "keys": sorted(payload.keys()),
            "scalars": scalars,
        }
        fd = os.open(log_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--style", choices=("chip", "editorial", "minimal"), default="chip")
    parser.add_argument("--light", action="store_true")
    parser.add_argument("--no-path", action="store_true")
    parser.add_argument("--max-path-segments", type=int, default=4)
    parser.add_argument("--no-hint", action="store_true")
    parser.add_argument("--no-cost", action="store_true")
    parser.add_argument("--no-quota", action="store_true")
    parser.add_argument("--no-branch", action="store_true")
    parser.add_argument("--no-sandbox", action="store_true")
    parser.add_argument("--show-artifacts", action="store_true")
    parser.add_argument("--no-cmux-confirm", action="store_true")
    parser.add_argument("--cmux-sync-surface", default="")
    parser.add_argument("--cmux-idle-check", default="")
    parser.add_argument("--cmux-bg-recheck", default="")
    parser.add_argument("--title", action="store_true")
    args, _ = parser.parse_known_args()

    if args.cmux_sync_surface:
        try:
            _sync_cmux_confirm_worker(args.cmux_sync_surface.strip())
        except Exception:
            pass
        return

    if args.cmux_idle_check:
        try:
            _idle_check_worker(args.cmux_idle_check.strip())
        except Exception:
            pass
        return

    if args.cmux_bg_recheck:
        try:
            _bg_recheck_worker(args.cmux_bg_recheck.strip())
        except Exception:
            pass
        return

    raw = sys.stdin.read().strip()
    payload_valid = False
    try:
        parsed = json.loads(raw) if raw else {}
        if isinstance(parsed, dict) and parsed:
            payload = parsed
            payload_valid = True
        else:
            payload = {}
    except json.JSONDecodeError:
        payload = {}

    if args.title:
        print(render_title(payload))
        sys.stdout.flush()
        return

    print(render_status(payload, args))
    sys.stdout.flush()
    _maybe_log_debug_payload(payload, payload_valid, args)
    if not args.no_cmux_confirm:
        try:
            sync_cmux_confirmation(payload, payload_valid)
        except Exception:
            pass


if __name__ == "__main__":
    main()
