#!/usr/bin/env python3
"""Design-forward statusLine & terminal title renderer for Antigravity CLI (agy).

Usage:
  statusline.py [--style chip|editorial|minimal] [--light]
                [--no-path] [--max-path-segments 4] [--no-hint]
                [--no-cost] [--no-quota] [--no-branch] [--no-sandbox] [--show-artifacts]
  statusline.py --title
"""

import argparse
import fcntl
import json
import os
import re
import struct
import sys
import termios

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
    if st in ("thinking", "running", "tool_call", "working", "streaming", "generating"):
        return f"{BOLD}{accent}◈{RESET}"
    if st in ("waiting", "permission", "blocked", "approval"):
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
    active = st in ("thinking", "running", "tool_call", "working", "streaming", "generating")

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
    parser.add_argument("--title", action="store_true")
    args, _ = parser.parse_known_args()

    raw = sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            payload = {}
    except json.JSONDecodeError:
        payload = {}

    if args.title:
        print(render_title(payload))
    else:
        print(render_status(payload, args))


if __name__ == "__main__":
    main()
