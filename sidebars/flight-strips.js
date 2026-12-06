// flight-strips: Instrument Bay left sidebar for cmux.
//
// Each workspace renders as a distinct raised card with:
//   - Bold workspace title + dominant project root path & git branch in the header
//   - All surfaces splayed inline, grouped cleanly into Agents and Shells
//   - Session titles (when populated) + relative subpaths + idle recency
//   - Amethyst highlighting for shells actively serving on non-ephemeral ports
//   - Colored 2px right border marking the focused surface in the active workspace
//   - Zero-shift color-matched pill hover on the right status column to jump straight to a surface
//
// Color semantics:
//   Ruby Red      = Hard-blocked waiting for approval (agent.status === "needs_input")
//   cmux Blue     = Unread / needs attention (workspace.unread > 0, synced with cmux)
//   Amber Gold    = Working / loading (agent.status === "working")
//   Emerald Green = Ready / idle agent
//   Amethyst      = Shell actively listening on a server port (< 49152)
//   Dim Grey      = Idle plain shell
//   Neutral       = Selected workspace (elevated frosted card + crisp hairline)
//
// Install:  cp flight-strips.js ~/.config/cmux/sidebars/flight-strips.js
// Validate: cmux sidebar validate flight-strips
// Activate: cmux sidebar select flight-strips

// --- theme & preferences -----------------------------------------------------
// Set to true for translucent Liquid Glass; false matches cmux's opaque charcoal backdrop.
const USE_GLASS_SURFACE = true;

const WORK_COLOR = "#F5A524";

const COLORS = {
  // Hard-blocked (permission / approval gate)
  blocked: "#E5484D",
  blockedBadgeBg: "#E5484D",
  blockedCardBg: "#E5484D18",
  blockedCardHover: "#E5484D24",
  blockedCardBorder: "#E5484D52",
  blockedPillHover: "#E5484D30",

  // Unread / needs attention (synced with cmux native blue)
  attn: "#5E9EFF",
  attnBadgeBg: "#3B82F6",
  attnCardBg: "#5E9EFF14",
  attnCardHover: "#5E9EFF20",
  attnCardBorder: "#5E9EFF42",
  attnPillHover: "#5E9EFF2C",

  // Working / loading
  work: WORK_COLOR,
  workPillHover: "#F5A5242A",

  // Ready / idle agent
  ready: "#34D399",
  readyPillHover: "#34D39928",

  // Live serving shell (listening port < 49152)
  serving: "#A78BFA",
  servingPillHover: "#A78BFA2C",

  // Quiet idle shell
  shellLed: "#FFFFFF24",
  shellPillHover: "#FFFFFF1C",

  // Instrument Bay cards (every workspace reads as a distinct block)
  cardBg: "#FFFFFF0C",
  cardHoverBg: "#FFFFFF14",
  cardBorder: "#FFFFFF1C",
  selectedBg: "#FFFFFF1C",
  selectedBorder: "#FFFFFF44",

  // Internal hairlines
  headerDivider: "#FFFFFF12",
  shellDivider: "#FFFFFF0C",
};

// Ignore zombie "working" / "needs_input" hook records with no activity for this long
// (e.g. an ephemeral `codex exec` or crashed CLI that exited without firing a stop hook).
const STALE_WORKING_SECS = 4 * 3600;
// If a pane's title has returned to a bare shell prompt/path and no agent hook fired
// within this window, treat the pane as a plain shell rather than a ghost agent.
const STALE_SHELL_AGENT_SECS = 60;
// macOS ephemeral port floor (net.inet.ip.portrange.first); ports >= this are internal IPC
// sockets (e.g. agy sidecar ports) rather than dev/web servers.
const EPHEMERAL_PORT_FLOOR = 49152;

const AGENT_PRIORITY = {
  needs_input: 4,
  working: 3,
  idle: 2,
  ended: 1,
};

const AGENT_CLI_ALIASES = {
  antigravity: ["agy", "antigravity"],
  claude: ["claude"],
  codex: ["codex"],
  opencode: ["opencode", "omo"],
  gemini: ["gemini"],
  cursor: ["cursor"],
  pi: ["pi"],
  amp: ["amp"],
  kiro: ["kiro"],
};

// --- formatting & matching helpers -------------------------------------------
const list = (v) => (Array.isArray(v) ? v : []);
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

function normId(id) {
  return id ? String(id).trim().toLowerCase() : "";
}

function agentRank(a) {
  return a ? (AGENT_PRIORITY[a.status] ?? 0) : -1;
}

function agentTimestamp(a) {
  const last = num(a?.lastActivityAt) || 0;
  const since = num(a?.sinceEpoch) || 0;
  return Math.max(last, since);
}

function isStaleWorkingAgent(a, now) {
  if (!a) return false;
  if (a.status !== "working" && a.status !== "needs_input") return false;
  const ts = agentTimestamp(a);
  return now > 0 && ts > 0 && (now - ts) > STALE_WORKING_SECS;
}

function isPlainShellTitle(tab) {
  const raw = String(tab?.title || "").trim();
  if (!raw) return true;
  const lower = raw.toLowerCase();
  if (
    lower === "zsh" || lower === "bash" || lower === "fish" ||
    lower === "sh" || lower === "-zsh" || lower === "-bash"
  ) {
    return true;
  }
  return raw.startsWith("~/") || raw.startsWith("/") || raw.startsWith("…/") || raw.startsWith(".../");
}

function pickBetterAgent(prev, cur) {
  if (!prev) return cur;
  const pr = agentRank(prev);
  const cr = agentRank(cur);
  if (cr !== pr) return cr > pr ? cur : prev;
  return agentTimestamp(cur) >= agentTimestamp(prev) ? cur : prev;
}

function tabMatchesAgentCli(tab, agent) {
  const title = String(tab?.title || "").trim().toLowerCase();
  if (!title) return false;
  const firstToken = title.split(/\s+/)[0];
  const kind = String(agent?.kind || agent?.name || "").trim().toLowerCase();
  const aliases = AGENT_CLI_ALIASES[kind] || (kind ? [kind] : []);
  for (const alias of aliases) {
    if (firstToken === alias || title === alias || title.startsWith(alias + " ") || title.startsWith(alias + "·")) {
      return true;
    }
  }
  return false;
}

function fmtElapsed(secs) {
  const s = Math.max(0, Math.floor(secs));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  if (m < 60) return m + "m";
  const h = Math.floor(m / 60);
  return h < 48 ? h + "h" : Math.floor(h / 24) + "d";
}

function fmtIdleAge(secs) {
  const s = Math.max(0, Math.floor(secs));
  if (s < 60) return "";
  const m = Math.floor(s / 60);
  if (m < 60) return m + "m";
  const h = Math.floor(m / 60);
  return h < 48 ? h + "h" : Math.floor(h / 24) + "d";
}

function dirTail(path) {
  if (!path) return "";
  const clean = String(path).replace(/\/+$/, "");
  const parts = clean.split("/").filter((p) => p.length > 0);
  return parts.length ? parts[parts.length - 1] : clean;
}

function shortenPath(path) {
  if (!path) return "";
  let s = String(path).trim().replace(/\/+$/, "");
  if (!s) return "";
  s = s.replace(/^\/Users\/[^/]+\/Documents\/GitHub(?=\/|$)/, "~/GitHub");
  s = s.replace(/^~\/Documents\/GitHub(?=\/|$)/, "~/GitHub");
  s = s.replace(/^\/Users\/[^/]+(?=\/|$)/, "~");
  return s;
}

function projectCandidate(shortPath) {
  if (!shortPath) return "";
  const parts = shortPath.split("/");
  if (parts.length >= 3 && parts[0] === "~" && parts[1] === "GitHub") {
    return parts.slice(0, 3).join("/");
  }
  return shortPath;
}

function computeDominantRoot(entries) {
  const score = new Map();
  let totalW = 0;
  for (const e of entries) {
    if (!e.shortDir) continue;
    const cand = projectCandidate(e.shortDir);
    const w = e.isAgent ? 2 : 1;
    score.set(cand, (score.get(cand) || 0) + w);
    totalW += w;
  }
  if (totalW === 0) return "";
  let best = "";
  let bestW = 0;
  for (const [d, w] of score.entries()) {
    if (w > bestW || (w === bestW && d.length > best.length)) {
      best = d;
      bestW = w;
    }
  }
  return (best && bestW / totalW >= 0.5) ? best : "";
}

function relativeDirDisplay(shortDir, headerRoot, tabTitle) {
  // Handle truncated terminal titles like "…/monorepo/apps/web" when
  // tab.directory still reports the repo root.
  const rawTitle = String(tabTitle || "").trim();
  if (headerRoot && (rawTitle.startsWith("…/") || rawTitle.startsWith(".../") )) {
    const leaf = dirTail(headerRoot);
    const marker = "/" + leaf + "/";
    const idx = rawTitle.indexOf(marker);
    if (idx !== -1 && (!shortDir || shortDir === headerRoot)) {
      const sub = rawTitle.slice(idx + marker.length).replace(/\/+$/, "");
      if (sub) return sub;
    }
  }

  if (!shortDir) return "";
  if (!headerRoot) {
    // Mixed multi-repo workspace: show repo/subpath concisely
    const parts = shortDir.split("/");
    if (parts.length >= 3 && parts[0] === "~" && parts[1] === "GitHub") {
      return parts.slice(2).join("/");
    }
    return shortDir;
  }
  if (shortDir === headerRoot) return "";
  if (shortDir.startsWith(headerRoot + "/")) {
    return shortDir.slice(headerRoot.length + 1);
  }
  return shortDir;
}

function serverPortsOf(tab) {
  const out = [];
  for (const raw of list(tab?.ports)) {
    const p = Number(raw);
    if (Number.isFinite(p) && p > 0 && p < EPHEMERAL_PORT_FLOOR && !out.includes(p)) {
      out.push(p);
    }
  }
  out.sort((a, b) => a - b);
  return out;
}

function stripTextNoise(raw) {
  return String(raw || "")
    .replace(/^(antigravity|claude|codex|opencode|pi|gemini|cursor)\s*[·:\-–]\s*/i, "")
    .replace(/^#+\s+/, "")
    .replace(/\*\*/g, "")
    .replace(/`/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function isBoilerplateAgentText(text) {
  const lower = String(text || "").trim().toLowerCase();
  return (
    !lower ||
    lower === "working" ||
    lower === "working..." ||
    lower === "ready" ||
    lower === "ready for input" ||
    lower === "idle" ||
    lower === "needs input" ||
    lower === "antigravity" ||
    lower === "antigravity cli is ready for input" ||
    lower === "cli is ready for input"
  );
}

function isGenericCliTabTitle(rawTitle) {
  const t = String(rawTitle || "").trim();
  if (!t) return true;
  const lower = t.toLowerCase();
  if (isBoilerplateAgentText(lower)) return true;
  // Bare CLI command or CLI with flags (e.g. "agy", "agy -c", "claude --resume ...")
  if (/^(agy|antigravity|claude|codex|opencode|omo|gemini|cursor|pi|amp|kiro)(\s|$)/i.test(t)) {
    return true;
  }
  return false;
}

function extractDescriptiveTabTitle(tab) {
  const raw = String(tab?.title || "").trim();
  if (!raw || isPlainShellTitle(tab) || isGenericCliTabTitle(raw)) return "";

  // If a statusline-style title is used ("● Neon (high) · Project — Session Title"),
  // prefer the session title after the em-dash.
  if (/^[●◆◈○]\s+/.test(raw)) {
    const dashIdx = raw.indexOf(" — ");
    if (dashIdx !== -1) {
      const after = stripTextNoise(raw.slice(dashIdx + 3));
      if (!isBoilerplateAgentText(after)) return after;
    }
    return "";
  }

  const cleaned = stripTextNoise(raw);
  return isBoilerplateAgentText(cleaned) ? "" : cleaned;
}

function cleanAgentLabel(agent, tab, status) {
  // 1. Agent session title reported by cmux (e.g. Claude / Codex first prompt)
  const agentTitle = stripTextNoise(agent?.title);
  if (!isBoilerplateAgentText(agentTitle)) return agentTitle;

  // 2. Descriptive terminal tab title (e.g. from agy's native `title` script or manual rename)
  const descriptiveTab = extractDescriptiveTabTitle(tab);
  if (descriptiveTab) return descriptiveTab;

  // 3. Per-surface last submitted prompt tracked by cmux (`w.tabs[k].latestPrompt`)
  const tabPrompt = stripTextNoise(tab?.latestPrompt);
  if (!isBoilerplateAgentText(tabPrompt)) return tabPrompt;

  // 4. Active running child subagent label, if any
  const runningChild = list(agent?.children).find((c) => c && c.running && c.label);
  if (runningChild) {
    const childLabel = stripTextNoise(runningChild.label);
    if (!isBoilerplateAgentText(childLabel)) return childLabel;
  }

  // 5. Clean fallback
  const tabTitle = String(tab?.title || "").trim();
  if (/^agy\s+-c\b/i.test(tabTitle)) return "Antigravity (resume)";

  const agentName = String(agent?.name || agent?.kind || "").trim();
  if (agentName) return agentName;

  if (tabTitle && !isBoilerplateAgentText(tabTitle)) {
    return tabTitle;
  }
  return status === "blocked" ? "approval needed" : "agent";
}

function cleanShellLabel(tab) {
  const raw = String(tab?.title || "").trim();
  if (!raw || isPlainShellTitle(tab)) return "zsh";
  return raw;
}

// --- optimistic local state --------------------------------------------------
let selectOverride = null;
const [selectTick, setSelectTick] = signal(0);

function isSelected(w) {
  selectTick();
  if (!w) return false;
  if (selectOverride) {
    if (data.selectedId() === selectOverride) selectOverride = null;
    else return w.id === selectOverride;
  }
  return !!w.selected;
}

function selectWorkspace(id) {
  if (!id) return;
  selectOverride = id;
  setSelectTick(selectTick() + 1);
  cmux("workspace.select", { workspace_id: id });
}

function focusSurface(wsId, surfaceId) {
  if (!wsId) return;
  selectWorkspace(wsId);
  if (surfaceId) {
    cmux("surface.focus", { surface_id: surfaceId });
  }
}

const closedOverride = new Set();
const [closeTick, setCloseTick] = signal(0);

function closeWorkspace(id) {
  if (!id) return;
  closedOverride.add(id);
  setCloseTick(closeTick() + 1);
  cmux("workspace.close", { workspace_id: id });
}

const titleOverride = new Map();
const [titleTick, setTitleTick] = signal(0);

function displayTitle(w) {
  titleTick();
  if (!w) return "untitled";
  if (titleOverride.has(w.id)) {
    const t = titleOverride.get(w.id);
    if (w.title === t) titleOverride.delete(w.id);
    else return t;
  }
  return w.title || "untitled";
}

const [editingId, setEditingId] = signal(null);

// --- data model --------------------------------------------------------------
function visibleWorkspaces() {
  closeTick();
  const ws = list(data.workspaces());
  for (const id of Array.from(closedOverride)) {
    if (!ws.some((w) => w.id === id)) closedOverride.delete(id);
  }
  return ws.filter((w) => !closedOverride.has(w.id));
}

function buildWorkspaceModel(w, index, now) {
  const tabs = list(w.tabs);
  const rawAgents = list(w.agents);
  const unread = num(w.unread) || 0;
  const selected = isSelected(w);

  // Step 1: Deduplicate live agents by normalized surfaceId; ignore "ended"
  // and stale zombie "working"/"needs_input" hook records with no recent activity.
  const liveBySurface = new Map();
  const liveNoSurface = [];
  for (const a of rawAgents) {
    if (!a || a.status === "ended" || isStaleWorkingAgent(a, now)) continue;
    const key = normId(a.surfaceId);
    if (key) {
      liveBySurface.set(key, pickBetterAgent(liveBySurface.get(key), a));
    } else {
      liveNoSurface.push(a);
    }
  }
  const liveAgents = [...liveBySurface.values(), ...liveNoSurface];

  // Step 2: Index open tabs by every possible surface/tab ID (case-insensitive).
  const tabByKey = new Map();
  tabs.forEach((t, i) => {
    const k1 = normId(t?.surfaceId);
    const k2 = normId(t?.id);
    if (k1) tabByKey.set(k1, i);
    if (k2 && !tabByKey.has(k2)) tabByKey.set(k2, i);
  });

  // Pass 1: Direct normalized ID match (a.surfaceId -> t.surfaceId / t.id).
  const matchedAgentByTab = new Array(tabs.length).fill(null);
  const matchedByHeuristic = new Array(tabs.length).fill(false);
  const unmatchedAgents = [];

  for (const a of liveAgents) {
    const tabIdx = tabByKey.has(normId(a.surfaceId))
      ? tabByKey.get(normId(a.surfaceId))
      : (tabByKey.has(normId(a.panelId)) ? tabByKey.get(normId(a.panelId)) : undefined);
    if (tabIdx !== undefined) {
      matchedAgentByTab[tabIdx] = pickBetterAgent(matchedAgentByTab[tabIdx], a);
    } else {
      unmatchedAgents.push(a);
    }
  }

  // Pass 2: Fallback 1-to-1 pairing by CLI name + leaf directory if IDs differ.
  unmatchedAgents.sort((a, b) => (agentRank(b) - agentRank(a)) || (agentTimestamp(b) - agentTimestamp(a)));
  const orphanActiveAgents = [];

  for (const a of unmatchedAgents) {
    const aDir = dirTail(a.directory);
    let bestIdx = -1;
    for (let i = 0; i < tabs.length; i += 1) {
      if (matchedAgentByTab[i]) continue;
      if (!tabMatchesAgentCli(tabs[i], a)) continue;
      if (aDir && dirTail(tabs[i].directory) === aDir) {
        bestIdx = i;
        break;
      }
      if (bestIdx === -1) bestIdx = i;
    }
    if (bestIdx !== -1) {
      matchedAgentByTab[bestIdx] = a;
      matchedByHeuristic[bestIdx] = true;
    } else if (tabs.length === 0 || a.status === "needs_input" || a.status === "working") {
      orphanActiveAgents.push(a);
    }
  }

  // Pass 3: Demote ghost agent records on panes whose title has returned to a bare shell.
  for (let i = 0; i < tabs.length; i += 1) {
    const a = matchedAgentByTab[i];
    if (!a) continue;
    if (isPlainShellTitle(tabs[i])) {
      const ts = agentTimestamp(a);
      if (now <= 0 || ts <= 0 || (now - ts) > STALE_SHELL_AGENT_SECS) {
        matchedAgentByTab[i] = null;
      }
    }
  }

  // Prefer cmux's exact per-surface `tab.hasUnread` boolean; fall back to the
  // most recently active idle agent only if `w.unread > 0` with no per-tab flag.
  const hasPerSurfaceUnread = tabs.some((t) => !!(t && t.hasUnread));
  let unreadHighlightAgent = null;
  if (unread > 0 && !hasPerSurfaceUnread) {
    let bestTs = -1;
    const candidates = [...matchedAgentByTab.filter(Boolean), ...orphanActiveAgents];
    for (const a of candidates) {
      if (a.status === "idle") {
        const ts = agentTimestamp(a);
        if (ts >= bestTs) {
          bestTs = ts;
          unreadHighlightAgent = a;
        }
      }
    }
  }

  // Gather raw paired entries to compute the workspace's dominant project root.
  const pairedEntries = [];
  tabs.forEach((t, i) => {
    const a = matchedAgentByTab[i];
    const shortDir = shortenPath(t?.directory || a?.directory || w.directory);
    pairedEntries.push({ tab: t, agent: a, idx: i, preferAgentFocus: matchedByHeuristic[i], shortDir, isAgent: !!a });
  });
  orphanActiveAgents.forEach((a, i) => {
    const shortDir = shortenPath(a?.directory || w.directory);
    pairedEntries.push({ tab: null, agent: a, idx: tabs.length + i, preferAgentFocus: true, shortDir, isAgent: true });
  });

  const headerRoot = computeDominantRoot(pairedEntries);

  const allSurfaces = [];

  function pushSurface(entry) {
    const { tab, agent, idx, preferAgentFocus, shortDir } = entry;
    const rowId = (tab && (tab.surfaceId || tab.id))
      || (agent && (agent.surfaceId || ("agent:" + agent.id)))
      || String(idx);
    const hasAgent = !!agent;
    const rawStatus = hasAgent ? agent.status : "shell";
    const sPorts = hasAgent ? [] : serverPortsOf(tab);

    const surfaceHasUnread = !!(tab && tab.hasUnread);
    let status = "shell";
    if (rawStatus === "needs_input") status = "blocked";
    else if (rawStatus === "working") status = "work";
    else if (hasAgent && unread > 0 && (surfaceHasUnread || agent === unreadHighlightAgent)) status = "attn";
    else if (hasAgent) status = "idle";
    else if (sPorts.length > 0) status = "serving";

    const label = hasAgent ? cleanAgentLabel(agent, tab, status) : cleanShellLabel(tab);
    const relPath = relativeDirDisplay(shortDir, headerRoot, tab?.title);

    const since = hasAgent ? (num(agent.sinceEpoch) ?? num(agent.lastActivityAt)) : null;
    const lastTs = hasAgent ? agentTimestamp(agent) : 0;
    const elapsed = since !== null && now > 0 ? fmtElapsed(now - since) : "";
    const idleAge = lastTs > 0 && now > 0 ? fmtIdleAge(now - lastTs) : "";

    let rightText = "shell";
    let rightColor = "quaternary";
    let rightHoverBg = COLORS.shellPillHover;
    let ledColor = COLORS.shellLed;
    let labelColor = "quaternary";
    let focusBorderColor = COLORS.attn;
    let monoLabel = !hasAgent;

    if (status === "blocked") {
      rightText = elapsed ? "approve · " + elapsed : "approve";
      rightColor = COLORS.blocked;
      rightHoverBg = COLORS.blockedPillHover;
      ledColor = COLORS.blocked;
      labelColor = "primary";
      focusBorderColor = COLORS.blocked;
    } else if (status === "work") {
      rightText = elapsed ? "running · " + elapsed : "running";
      rightColor = COLORS.work;
      rightHoverBg = COLORS.workPillHover;
      ledColor = COLORS.work;
      labelColor = "secondary";
      focusBorderColor = COLORS.work;
    } else if (status === "attn") {
      rightText = idleAge ? "done · " + idleAge : (elapsed ? "done · " + elapsed : "unread");
      rightColor = COLORS.attn;
      rightHoverBg = COLORS.attnPillHover;
      ledColor = COLORS.attn;
      labelColor = "secondary";
      focusBorderColor = COLORS.attn;
    } else if (status === "idle") {
      rightText = idleAge ? "ready · " + idleAge : "ready";
      rightColor = COLORS.ready;
      rightHoverBg = COLORS.readyPillHover;
      ledColor = COLORS.ready;
      labelColor = "secondary";
      focusBorderColor = COLORS.ready;
    } else if (status === "serving") {
      rightText = sPorts.slice(0, 2).map((p) => ":" + p).join(" ");
      rightColor = COLORS.serving;
      rightHoverBg = COLORS.servingPillHover;
      ledColor = COLORS.serving;
      labelColor = "secondary";
      focusBorderColor = COLORS.serving;
    }

    const focusTarget = preferAgentFocus
      ? ((agent && agent.surfaceId) || (tab && tab.surfaceId) || "")
      : ((tab && tab.surfaceId) || (agent && agent.surfaceId) || "");

    allSurfaces.push({
      key: w.id + "::" + rowId,
      wsId: w.id,
      surfaceId: focusTarget,
      status,
      isAgent: hasAgent,
      focused: !!(tab && tab.focused && selected),
      label,
      monoLabel,
      relPath,
      rightText,
      rightColor,
      rightHoverBg,
      ledColor,
      labelColor,
      focusBorderColor,
      pulsing: status === "work" && now % 2 === 1,
    });
  }

  pairedEntries.forEach(pushSurface);

  // Fallback if a workspace momentarily reports zero tabs and zero agents.
  if (allSurfaces.length === 0) {
    allSurfaces.push({
      key: w.id + "::fallback",
      wsId: w.id,
      surfaceId: "",
      status: "shell",
      isAgent: false,
      focused: false,
      label: "zsh",
      monoLabel: true,
      relPath: "",
      rightText: "shell",
      rightColor: "quaternary",
      rightHoverBg: COLORS.shellPillHover,
      ledColor: COLORS.shellLed,
      labelColor: "quaternary",
      focusBorderColor: COLORS.attn,
      pulsing: false,
    });
  }

  // Sort: blocked -> work -> attn -> idle -> serving shells -> idle shells (preserving tab order within tier)
  const tier = { blocked: 0, work: 1, attn: 2, idle: 3, serving: 4, shell: 5 };
  const indexed = allSurfaces.map((s, order) => ({ s, order }));
  indexed.sort((a, b) => (tier[a.s.status] - tier[b.s.status]) || (a.order - b.order));
  const sortedSurfaces = indexed.map((x) => x.s);

  const agentSurfaces = sortedSurfaces.filter((s) => s.isAgent);
  const shellSurfaces = sortedSurfaces.filter((s) => !s.isAgent);

  const blockedCount = agentSurfaces.filter((s) => s.status === "blocked").length;
  const workCount = agentSurfaces.filter((s) => s.status === "work").length;
  const hasBlocked = blockedCount > 0;
  const hasUnread = unread > 0;
  const hot = hasBlocked || hasUnread || workCount > 0;
  const cold = !hot && agentSurfaces.length === 0 && !shellSurfaces.some((s) => s.status === "serving");

  let badgeKind = "index";
  let badgeText = String(index + 1);
  if (hasBlocked) {
    badgeKind = "blocked";
    badgeText = blockedCount > 1 ? String(blockedCount) : "!";
  } else if (hasUnread) {
    badgeKind = "unread";
    badgeText = String(unread);
  }

  const branch = w.branch ? w.branch + (w.dirty ? "*" : "") : "";
  const headerSub = headerRoot
    ? (branch ? headerRoot + " · " + branch : headerRoot)
    : "";

  return {
    id: w.id,
    key: w.id + (editingId() === w.id ? ":edit" : ""),
    editing: editingId() === w.id,
    title: displayTitle(w),
    headerRoot,
    headerSub,
    headerBranch: headerRoot ? "" : branch,
    pinned: !!w.pinned,
    selected,
    unread,
    hasBlocked,
    hasUnread,
    hot,
    cold,
    badgeKind,
    badgeText,
    agentSurfaces,
    shellSurfaces,
    hasBothGroups: agentSurfaces.length > 0 && shellSurfaces.length > 0,
  };
}

const stripItems = computed(() => {
  const now = Math.floor(num(data.clock()?.epoch) ?? 0);
  return visibleWorkspaces().map((w, i) => buildWorkspaceModel(w, i, now));
});

// --- drag reorder ------------------------------------------------------------
function handleMove(id, index) {
  const wsId = String(id).replace(/:edit$/, "");
  cmux("workspace.reorder", { workspace_id: wsId, index: Math.max(0, index) });
}

// --- views -------------------------------------------------------------------
function surfaceMicroRow(s) {
  const pathItems = () => (s().relPath ? [{ id: "p", text: s().relPath }] : []);

  return HStack({ spacing: 6 }, [
    RoundedRectangle({ width: 5.5, height: 5.5, cornerRadius: 1.5 })
      .fill(() => s().ledColor)
      .opacity(() => (s().pulsing ? 0.45 : 1)),
    Text(() => s().label)
      .font(() => (s().monoLabel ? 10 : 11))
      .monospaced(() => s().monoLabel)
      .weight(() => (s().status === "blocked" ? "medium" : "regular"))
      .lineLimit(1)
      .truncation("tail")
      .color(() => s().labelColor),
    ForEach({ items: pathItems, key: (p) => p.id }, (p) =>
      Text(() => p().text)
        .font(9.5)
        .monospaced()
        .lineLimit(1)
        .truncation("middle")
        .color("quaternary")
    ),
    Spacer({ minLength: 4 }),
    // Direct-to-surface jump pill: fixed padding at rest (zero layout shift on hover),
    // color-matched translucent pill glow on hover, clicks straight into this surface.
    Text(() => s().rightText)
      .font(10)
      .monospaced()
      .weight(() => (
        s().status === "blocked" || s().status === "attn" || s().status === "serving"
          ? "semibold"
          : "regular"
      ))
      .color(() => s().rightColor)
      .paddingHorizontal(6)
      .paddingVertical(1.5)
      .cornerRadius(5)
      .hoverBackground(() => s().rightHoverBg)
      .fixedSize()
      .onTap(() => focusSurface(s().wsId, s().surfaceId)),
    RoundedRectangle({ width: 2, height: 14, cornerRadius: 1 })
      .fill(() => s().focusBorderColor)
      .opacity(() => (s().focused ? 1 : 0)),
  ])
    .paddingLeading(4)
    .paddingTrailing(0)
    .paddingVertical(2)
    .frame({ maxWidth: "infinity" });
}

function stripContextMenu(s) {
  const act = (action) => () => cmux("workspace.action", { action, workspace_id: s().id });
  return [
    Button("Rename", () => setEditingId(s().id)),
    Button(() => (s().pinned ? "Unpin" : "Pin"), () =>
      cmux("workspace.action", { action: s().pinned ? "unpin" : "pin", workspace_id: s().id })
    ),
    Button(() => (s().unread > 0 ? "Mark as Read" : "Mark as Unread"), () =>
      cmux("workspace.action", { action: s().unread > 0 ? "mark_read" : "mark_unread", workspace_id: s().id })
    ),
    Divider(),
    Menu("Move", [
      Button("Move Up", act("move_up")),
      Button("Move Down", act("move_down")),
      Button("Move to Top", act("move_top")),
    ]),
    Divider(),
    Button("Close Others", act("close_others")).destructive(),
    Button("Close", () => closeWorkspace(s().id)).destructive(),
  ];
}

function workspaceEditStrip(s) {
  return HStack({ spacing: 8 }, [
    TextField(() => s().title, {
      placeholder: "Workspace name",
      onSubmit: (t) => {
        const title = (t ?? "").trim();
        if (title) {
          titleOverride.set(s().id, title);
          setTitleTick(titleTick() + 1);
          cmux("workspace.action", { action: "rename", workspace_id: s().id, title });
        } else {
          cmux("workspace.action", { action: "clear_name", workspace_id: s().id });
        }
        setEditingId(null);
      },
      onCancel: () => setEditingId(null),
    }).font(14),
  ])
    .paddingHorizontal(10)
    .paddingVertical(8)
    .cornerRadius(10)
    .background(COLORS.selectedBg)
    .borderColor(COLORS.selectedBorder)
    .borderWidth(1)
    .frame({ maxWidth: "infinity" });
}

function workspaceStrip(s) {
  const pinItems = () => (s().pinned ? [{ id: "pin" }] : []);
  const subItems = () => (s().headerSub ? [{ id: "sub", text: s().headerSub }] : []);
  const hdrBranchItems = () => (s().headerBranch ? [{ id: "br", text: s().headerBranch }] : []);
  const agentDividerItems = () => (s().hasBothGroups ? [{ id: "div" }] : []);

  const cardBg = () => {
    const cur = s();
    if (cur.selected) return COLORS.selectedBg;
    if (cur.hasBlocked) return COLORS.blockedCardBg;
    if (cur.hasUnread) return COLORS.attnCardBg;
    return COLORS.cardBg;
  };

  const cardHoverBg = () => {
    const cur = s();
    if (cur.selected) return COLORS.selectedBg;
    if (cur.hasBlocked) return COLORS.blockedCardHover;
    if (cur.hasUnread) return COLORS.attnCardHover;
    return COLORS.cardHoverBg;
  };

  const cardBorder = () => {
    const cur = s();
    if (cur.selected) return COLORS.selectedBorder;
    if (cur.hasBlocked) return COLORS.blockedCardBorder;
    if (cur.hasUnread) return COLORS.attnCardBorder;
    return COLORS.cardBorder;
  };

  return VStack({ spacing: 0 }, [
    // Header block: strong title + quiet dominant project root subtitle
    VStack({ spacing: 2 }, [
      HStack({ spacing: 6 }, [
        Text(() => s().badgeText)
          .font(10)
          .monospaced()
          .weight(() => (s().badgeKind === "index" ? "regular" : "bold"))
          .color(() => (s().badgeKind === "index" ? (s().selected ? "secondary" : "quaternary") : "white"))
          .paddingHorizontal(() => (s().badgeKind === "index" ? 0 : 5))
          .paddingVertical(() => (s().badgeKind === "index" ? 0 : 1))
          .background(() => (
            s().badgeKind === "blocked" ? COLORS.blockedBadgeBg
              : s().badgeKind === "unread" ? COLORS.attnBadgeBg
                : null
          ))
          .cornerRadius(8)
          .frame(() => (s().badgeKind === "index" ? { minWidth: 14, alignment: "leading" } : { minWidth: 17, alignment: "center" })),

        ForEach({ items: pinItems, key: (p) => p.id }, () =>
          Image("pin.fill").font(8).color("tertiary")
        ),

        Text(() => s().title)
          .font(14)
          .weight("bold")
          .lineLimit(1)
          .truncation("tail")
          .marquee()
          .color(() => (s().cold && !s().selected ? "secondary" : "primary")),

        Spacer({ minLength: 4 }),

        ForEach({ items: hdrBranchItems, key: (b) => b.id }, (b) =>
          Text(() => b().text)
            .font(10)
            .monospaced()
            .lineLimit(1)
            .color("quaternary")
            .fixedSize()
        ),
      ]).paddingTrailing(4),

      ForEach({ items: subItems, key: (sub) => sub.id }, (sub) =>
        HStack({ spacing: 0 }, [
          Text(() => sub().text)
            .font(9.5)
            .monospaced()
            .lineLimit(1)
            .truncation("middle")
            .color("quaternary"),
          Spacer({ minLength: 0 }),
        ]).paddingLeading(20).paddingTrailing(4)
      ),
    ]).paddingBottom(6),

    // Header / surface body hairline separator
    Rectangle({ height: 1 })
      .fill(COLORS.headerDivider)
      .frame({ maxWidth: "infinity" })
      .paddingBottom(5),

    // Agents section
    VStack({ spacing: 1.5 }, [
      ForEach(
        { items: () => s().agentSurfaces, key: (surf) => surf.key },
        surfaceMicroRow
      ),
    ]),

    // Subtle divider between Agents and Shells when both are present
    ForEach({ items: agentDividerItems, key: (d) => d.id }, () =>
      Rectangle({ height: 1 })
        .fill(COLORS.shellDivider)
        .frame({ maxWidth: "infinity" })
        .paddingVertical(4)
    ),

    // Shells section (Amethyst active servers first, then idle shells)
    VStack({ spacing: 1.5 }, [
      ForEach(
        { items: () => s().shellSurfaces, key: (surf) => surf.key },
        surfaceMicroRow
      ),
    ]),
  ])
    .paddingLeading(10)
    .paddingTrailing(8)
    .paddingTop(9)
    .paddingBottom(7)
    .cornerRadius(10)
    .background(cardBg)
    .hoverBackground(cardHoverBg)
    .borderColor(cardBorder)
    .borderWidth(1)
    .frame({ maxWidth: "infinity" })
    .onTap(() => selectWorkspace(s().id))
    .onDoubleTap(() => setEditingId(s().id))
    .contextMenu(stripContextMenu(s));
}

// --- root --------------------------------------------------------------------
sidebar(
  () =>
    VStack({ spacing: 0 }, [
      Reorderable(
        {
          items: stripItems,
          key: (s) => s.key,
          spacing: 8,
          onMove: handleMove,
        },
        (s) => (s().editing ? workspaceEditStrip(s) : workspaceStrip(s))
      ),
      Spacer({ minLength: 0 }),
    ])
      .paddingHorizontal(7)
      .paddingTop(8)
      .paddingBottom(14),
  USE_GLASS_SURFACE ? { surface: "glass" } : undefined
);
