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
//   Yellow        = Active multi-worker swarm (agent.status === "working" + swarm×N)
//   Amber Gold    = Working / loading single agent (agent.status === "working")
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
const SWARM_COLOR = "#FACC15";
const SWARM_TITLE_PREFIX_RE = /^⚡(\d+)\s*·\s*(.*)$/;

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

  // Active multi-worker swarm
  swarm: SWARM_COLOR,
  swarmPillHover: "#FACC152E",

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

// Ignore zombie "working" hook records with no activity for this long
// (e.g. an ephemeral `codex exec` or crashed CLI that exited without firing a stop hook).
// Real `needs_input` questions are never expired purely by age.
const STALE_WORKING_SECS = 4 * 3600;
// If a pane's title has returned to a bare shell prompt/path and no agent hook fired
// within this window, treat the pane as a plain shell rather than a ghost agent.
const STALE_SHELL_AGENT_SECS = 60;
// Recency windows for resolving multiple agent records on the same surface.
const AGENT_RECENCY_TIE_SECS = 5;
const AGENT_SAME_KIND_IDLE_OVERRIDE_SECS = 180;
const AGENT_DIFF_KIND_IDLE_OVERRIDE_SECS = 90;
// Max duration for optimistic local selection/title overrides before syncing back.
const OVERRIDE_TTL_MS = 2000;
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

const CLI_CANONICAL_KIND = new Map();
for (const [canonical, aliases] of Object.entries(AGENT_CLI_ALIASES)) {
  CLI_CANONICAL_KIND.set(canonical, canonical);
  for (const alias of aliases) {
    CLI_CANONICAL_KIND.set(alias, canonical);
  }
}

// --- formatting & matching helpers -------------------------------------------
const list = (v) => (Array.isArray(v) ? v : []);
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

function epochNum(v) {
  let n = null;
  if (typeof v === "number" && Number.isFinite(v)) {
    n = v;
  } else if (typeof v === "string" && v.trim() !== "") {
    const parsed = Number(v);
    if (Number.isFinite(parsed)) n = parsed;
  }
  if (n === null) return null;
  // Normalize millisecond timestamps to seconds.
  return n > 1e12 ? n / 1000 : n;
}

function normId(id) {
  return id ? String(id).trim().toLowerCase() : "";
}

function normDir(path) {
  if (!path) return "";
  return String(path).trim().replace(/\/+$/, "");
}

function canonicalAgentKind(agent) {
  const raw = String(agent?.kind || agent?.name || "").trim().toLowerCase();
  return CLI_CANONICAL_KIND.get(raw) || raw;
}

function agentRank(a) {
  return a ? (AGENT_PRIORITY[a.status] ?? 0) : -1;
}

function agentTimestamp(a) {
  const last = epochNum(a?.lastActivityAt) || 0;
  const since = epochNum(a?.sinceEpoch) || 0;
  return Math.max(last, since);
}

function isStaleWorkingAgent(a, now) {
  if (!a) return false;
  // Never auto-delete an unanswered `needs_input` prompt purely by age.
  if (a.status !== "working") return false;
  const ts = agentTimestamp(a);
  return now > 0 && ts > 0 && (now - ts) > STALE_WORKING_SECS;
}

function isBareShellProcessTitle(tab) {
  const lower = String(tab?.title || "").trim().toLowerCase();
  return (
    lower === "zsh" || lower === "bash" || lower === "fish" || lower === "sh" ||
    lower === "-zsh" || lower === "-bash" || lower === "-fish" || lower === "-sh"
  );
}

function isPlainShellTitle(tab) {
  const raw = String(tab?.title || "").trim();
  if (!raw) return true;
  if (isBareShellProcessTitle(tab)) return true;
  return raw.startsWith("~/") || raw.startsWith("/") || raw.startsWith("…/") || raw.startsWith(".../");
}

// Integrations whose real sessions always carry a durable session ID (UUID).
// Synthetic fallback records (e.g. from truncated/timed-out hook stdin) cannot
// independently establish live working/idle state for these CLIs.
const REQUIRES_NAMED_SESSION = new Set(["codex", "antigravity"]);

function agentSessionKey(a) {
  return normId(a?.sessionId || a?.id);
}

function collectLocationAliases(a, locationAliases) {
  const aliases = new Set(locationAliases || []);
  for (const loc of [a?.surfaceId, a?.panelId]) {
    const norm = normId(loc);
    if (norm) aliases.add(norm);
  }
  return aliases;
}

function isSyntheticKey(sk, aliases) {
  if (!sk) return false;
  if (sk.startsWith("fallback-") || sk.includes("/fallback-") || sk.includes(":fallback-")) {
    return true;
  }
  if (aliases) {
    for (const loc of aliases) {
      if (loc && (sk === loc || sk.endsWith("/" + loc) || sk.endsWith(":" + loc))) {
        return true;
      }
    }
  }
  return false;
}

// Classify a record's session identity as "named", "synthetic", or "unknown".
// Prefer an explicit sessionId over the registry row id so a genuine sessionId
// paired with a surface-keyed row id is never misclassified as synthetic.
function classifySessionIdentity(a, locationAliases) {
  const aliases = collectLocationAliases(a, locationAliases);
  const sid = normId(a?.sessionId);
  if (sid) {
    return isSyntheticKey(sid, aliases) ? "synthetic" : "named";
  }
  const rid = normId(a?.id);
  if (rid) {
    return isSyntheticKey(rid, aliases) ? "synthetic" : "named";
  }
  return "unknown";
}

function sessionLookupKeys(a, locationAliases) {
  const sid = normId(a?.sessionId);
  const rid = normId(a?.id);
  if (sid && rid && rid !== sid) {
    const aliases = collectLocationAliases(a, locationAliases);
    if (!isSyntheticKey(sid, aliases) && isSyntheticKey(rid, aliases)) {
      return [sid];
    }
    return [sid, rid];
  }
  const key = sid || rid;
  return key ? [key] : [];
}

// Compare a whole surface at once. Pairwise recency overrides can form a
// cycle (approval beats idle, idle beats work, work beats approval).
function agentOrder(a, b) {
  const delta = agentRank(b) - agentRank(a) || agentTimestamp(b) - agentTimestamp(a);
  if (delta) return delta;
  const key = (x) => JSON.stringify([canonicalAgentKind(x), agentSessionKey(x),
    x.id, x.surfaceId, x.panelId, x.title, x.name, x.directory, x.sinceEpoch, x.status, x.children]);
  const ak = key(a), bk = key(b);
  return ak < bk ? -1 : ak > bk ? 1 : 0;
}

// Pure session-resolution stage for a single surface/location:
//   1. Reconcile multiple observations of the same session first (a newer
//      observation of a session supersedes its own older observation, keeping
//      an approval only within AGENT_RECENCY_TIE_SECS).
//   2. Apply fallback authority policy:
//      - Named and unknown-identity sessions remain eligible.
//      - Unresolved `needs_input` approvals are preserved defensively.
//      - Synthetic records for REQUIRES_NAMED_SESSION CLIs are excluded.
//      - Synthetic records for other CLIs yield when a live named session of
//        the same kind exists on the surface.
function resolveSessionCandidates(records, locationAliases) {
  if (!records || !records.length) return [];
  const latest = new Map();
  for (const a of records) {
    const key = scopedSessionKey(a, agentSessionKey(a));
    if (key) latest.set(key, Math.max(latest.get(key) || 0, agentTimestamp(a)));
  }
  const reconciled = records.filter((a) => {
    const ts = agentTimestamp(a);
    const key = scopedSessionKey(a, agentSessionKey(a));
    const grace = a.status === "needs_input" ? AGENT_RECENCY_TIE_SECS : 0;
    return !ts || !key || latest.get(key) <= ts + grace;
  });

  const identities = new Map();
  const namedKinds = new Set();
  for (const a of reconciled) {
    const idKind = classifySessionIdentity(a, locationAliases);
    identities.set(a, idKind);
    if (idKind === "named") {
      namedKinds.add(canonicalAgentKind(a));
    }
  }

  return reconciled.filter((a) => {
    if (identities.get(a) !== "synthetic") return true;
    if (a.status === "needs_input") return true;
    const kind = canonicalAgentKind(a);
    if (REQUIRES_NAMED_SESSION.has(kind)) return false;
    return !namedKinds.has(kind);
  });
}

function chooseAgent(records, locationAliases) {
  const eligible = resolveSessionCandidates(records, locationAliases);
  if (eligible.length <= 1) return eligible[0] || null;
  const current = eligible.slice().sort(agentOrder);
  // Only the newest idle record of each kind can invalidate a working record.
  const idle = new Map();
  for (const a of current) {
    if (a.status === "idle") {
      const kind = canonicalAgentKind(a);
      idle.set(kind, Math.max(idle.get(kind) || 0, agentTimestamp(a)));
    }
  }
  const work = current.filter(a => {
    if (a.status !== "working") return false;
    const ts = agentTimestamp(a);
    if (!ts) return true;
    for (const [kind, last] of idle) {
      const grace = kind === canonicalAgentKind(a)
        ? AGENT_SAME_KIND_IDLE_OVERRIDE_SECS : AGENT_DIFF_KIND_IDLE_OVERRIDE_SECS;
      if (last > ts + grace) return false;
    }
    return true;
  });
  // Only a still-live replacement CLI can displace a different CLI's question.
  const gate = current.find(a => a.status === "needs_input" && !work.some(b =>
    canonicalAgentKind(a) !== canonicalAgentKind(b) && agentTimestamp(a) > 0 &&
    agentTimestamp(b) > agentTimestamp(a) + AGENT_DIFF_KIND_IDLE_OVERRIDE_SECS
  ));
  return gate || work[0] || current.find(a => a.status === "idle") || current[0];
}

function scopedSessionKey(a, raw) {
  const id = normId(raw);
  return id && JSON.stringify([canonicalAgentKind(a), id]);
}

function parseSwarmTitle(rawTitle) {
  const raw = String(rawTitle || "").trim();
  const m = raw.match(SWARM_TITLE_PREFIX_RE);
  if (!m) return { count: 0, title: raw };
  const count = Number.parseInt(m[1], 10);
  return {
    count: Number.isFinite(count) && count > 0 ? count : 0,
    title: String(m[2] || "").trim(),
  };
}

function detectSwarmCount(agent, tab) {
  const fromTab = parseSwarmTitle(tab?.title).count;
  const fromAgent = parseSwarmTitle(agent?.title).count;
  const nativeRunning = list(agent?.children).filter((c) => c && c.running).length;
  const fromNative = nativeRunning >= 2 ? nativeRunning : 0;
  return Math.max(fromTab, fromAgent, fromNative);
}

function tabMatchesAgentCli(tab, agent) {
  const title = parseSwarmTitle(tab?.title).title.toLowerCase();
  if (!title) return false;
  const firstToken = title.split(/\s+/)[0];
  const kind = canonicalAgentKind(agent);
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
  // Require either a single root or a strict majority (>50%) so 50/50 ties
  // between two unrelated repos do not arbitrarily claim the workspace branch.
  return (best && (score.size === 1 || bestW / totalW > 0.5)) ? best : "";
}

function relativeDirDisplay(shortDir, headerRoot, tabTitle) {
  // Handle truncated terminal titles like "…/Collab/apps/zoomflow-showcase" when
  // tab.directory still reports the repo root.
  const rawTitle = String(tabTitle || "").trim();
  if (headerRoot && (rawTitle.startsWith("…/") || rawTitle.startsWith(".../") )) {
    const leaf = dirTail(headerRoot);
    const marker = "/" + leaf + "/";
    const idx = rawTitle.lastIndexOf(marker);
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
    if (Number.isInteger(p) && p >= 1 && p < EPHEMERAL_PORT_FLOOR && !out.includes(p)) {
      out.push(p);
    }
  }
  out.sort((a, b) => a - b);
  return out;
}

function stripTextNoise(raw) {
  return parseSwarmTitle(raw).title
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
    CLI_CANONICAL_KIND.has(lower) ||
    lower === "claude code" ||
    lower === "openai codex" ||
    lower === "gemini cli" ||
    lower === "action required" ||
    lower === "antigravity cli is ready for input" ||
    lower === "cli is ready for input"
  );
}

function isGenericCliTabTitle(rawTitle) {
  const t = String(rawTitle || "").trim();
  if (!t) return true;
  const lower = t.toLowerCase();
  if (isBoilerplateAgentText(lower)) return true;
  // A topic like "Gemini Decisions API" can also begin with a CLI name.
  if (/^(agy|antigravity|claude|codex|opencode|omo|gemini|cursor|pi|amp|kiro)\s+(?:--?\w|resume\b|exec\b|continue\b)/i.test(t)) {
    return true;
  }
  return false;
}

function extractDescriptiveTabTitle(tab, agent, headerRoot) {
  let raw = parseSwarmTitle(tab?.title).title;
  const isProject = (value) => [tab?.directory, agent?.directory, headerRoot].some(dir => dir && dirTail(dir) === value);
  if (canonicalAgentKind(agent) === "codex") {
    // Codex renders activity + thread name + project. Keep the topic stable
    // while its spinner or action-required indicator changes.
    raw = raw.replace(/^(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]|\[ [!.] \] Action Required)\s*(?:\|\s*)?/, "");
    const suffix = raw.lastIndexOf(" | ");
    if (suffix >= 0 && isProject(raw.slice(suffix + 3))) raw = raw.slice(0, suffix).trim();
  }
  if (!raw || isPlainShellTitle({ title: raw }) || isGenericCliTabTitle(raw)) return "";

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
  return isBoilerplateAgentText(cleaned) || isProject(cleaned) ? "" : cleaned;
}

function cleanAgentLabel(agent, tab, status, headerRoot) {
  // Native thread names and manual renames can change after cmux records
  // the opening prompt. Ignore generic process, activity and project titles.
  const descriptiveTab = extractDescriptiveTabTitle(tab, agent, headerRoot);
  if (descriptiveTab) return descriptiveTab;

  const agentTitle = stripTextNoise(agent?.title);
  if (!isBoilerplateAgentText(agentTitle)) return agentTitle;

  // Per-surface last submitted prompt tracked by cmux (`w.tabs[k].latestPrompt`)
  const tabPrompt = stripTextNoise(tab?.latestPrompt);
  if (!isBoilerplateAgentText(tabPrompt)) return tabPrompt;

  // Active running child subagent label, if any
  const runningChild = list(agent?.children).find((c) => c && c.running && c.label);
  if (runningChild) {
    const childLabel = stripTextNoise(runningChild.label);
    if (!isBoilerplateAgentText(childLabel)) return childLabel;
  }

  // Clean fallback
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
  if (isBareShellProcessTitle(tab)) {
    return raw.toLowerCase().replace(/^-/, "");
  }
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
    const expired = (Date.now() - selectOverride.setAt) > OVERRIDE_TTL_MS;
    const confirmed = data.selectedId() === selectOverride.id;
    const missing = !visibleWorkspaces().some((ws) => ws && ws.id === selectOverride.id);
    if (confirmed || expired || missing) selectOverride = null;
    else return w.id === selectOverride.id;
  }
  return !!w.selected;
}

function selectWorkspace(id) {
  if (!id) return;
  selectOverride = { id, setAt: Date.now() };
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

function closeWorkspace(id) {
  if (!id) return;
  if (selectOverride && selectOverride.id === id) {
    selectOverride = null;
    setSelectTick(selectTick() + 1);
  }
  // Pass force: true so cmux closes workspaces with active shells/agents instead
  // of silently rejecting with workspaceCloseConfirmationRequired (no UI dialog
  // is shown for socket-dispatched closes). Pinned workspaces remain protected.
  cmux("workspace.close", { workspace_id: id, force: true });
}

const titleOverride = new Map();
const [titleTick, setTitleTick] = signal(0);

function displayTitle(w) {
  titleTick();
  if (!w) return "untitled";
  if (titleOverride.has(w.id)) {
    const entry = titleOverride.get(w.id);
    if (w.title === entry.title || (Date.now() - entry.setAt) > OVERRIDE_TTL_MS) {
      titleOverride.delete(w.id);
    } else {
      return entry.title;
    }
  }
  return w.title || "untitled";
}

const [editingId, setEditingId] = signal(null);

// --- data model --------------------------------------------------------------
function visibleWorkspaces() {
  return list(data.workspaces());
}

function buildWorkspaceModel(w, index, now) {
  const tabs = list(w.tabs);
  const rawAgents = list(w.agents);
  const unread = num(w.unread) || 0;
  const selected = isSelected(w);

  // Step 1: Index open tabs by every possible surface/panel/tab ID (case-insensitive)
  // so both pairing and synthetic-identity classification share the exact tab aliases.
  const tabByKey = new Map();
  const tabAliases = tabs.map((t, i) => {
    const aliases = new Set();
    for (const rawKey of [t?.surfaceId, t?.panelId, t?.id]) {
      const k = normId(rawKey);
      if (k) {
        aliases.add(k);
        if (!tabByKey.has(k)) tabByKey.set(k, i);
      }
    }
    return aliases;
  });

  function resolveTabIndex(a) {
    const s = normId(a?.surfaceId);
    if (s && tabByKey.has(s)) return tabByKey.get(s);
    const p = normId(a?.panelId);
    if (p && tabByKey.has(p)) return tabByKey.get(p);
    return undefined;
  }

  // Step 2: Suppress sessions explicitly marked "ended", and ignore stale zombie
  // "working" hook records. Session reconciliation and fallback authority policy
  // run next per surface/location in resolveSessionCandidates().
  const endedTsBySession = new Map();
  for (const a of rawAgents) {
    if (!a || a.status !== "ended") continue;
    const ts = agentTimestamp(a);
    const tabIdx = resolveTabIndex(a);
    const aliases = tabIdx !== undefined ? tabAliases[tabIdx] : null;
    for (const rawKey of sessionLookupKeys(a, aliases)) {
      const sk = scopedSessionKey(a, rawKey);
      if (sk) {
        const prevTs = endedTsBySession.get(sk);
        if (prevTs === undefined || ts >= prevTs) endedTsBySession.set(sk, ts);
      }
    }
  }

  const liveAgents = [];
  for (const a of rawAgents) {
    if (!a || a.status === "ended" || isStaleWorkingAgent(a, now)) continue;
    const ts = agentTimestamp(a);
    const tabIdx = resolveTabIndex(a);
    const aliases = tabIdx !== undefined ? tabAliases[tabIdx] : null;
    let supersededByEnd = false;
    for (const rawKey of sessionLookupKeys(a, aliases)) {
      const sk = scopedSessionKey(a, rawKey);
      if (sk && endedTsBySession.has(sk)) {
        const endTs = endedTsBySession.get(sk);
        if (endTs > 0 && (ts === 0 || endTs > ts || (a.status === "idle" && endTs >= ts))) {
          supersededByEnd = true;
          break;
        }
      }
    }
    if (supersededByEnd) continue;
    liveAgents.push(a);
  }

  // Pass 1: Direct normalized ID match (a.surfaceId / a.panelId -> t.surfaceId / t.panelId / t.id).
  const byTab = tabs.map(() => []);
  const unmatched = new Map();

  for (const a of liveAgents) {
    const tabIdx = resolveTabIndex(a);
    if (tabIdx !== undefined) {
      byTab[tabIdx].push(a);
    } else {
      const key = normId(a.surfaceId || a.panelId) || a;
      if (!unmatched.has(key)) unmatched.set(key, []);
      unmatched.get(key).push(a);
    }
  }

  const matchedAgentByTab = byTab.map((records, i) => chooseAgent(records, tabAliases[i]));

  // Pair a missing ID only when both sides have a unique full-path match.
  // Never guess between duplicate panes or use a basename as an identity.
  const orphanActiveAgents = [];
  const candidates = new Map();
  const claims = new Map();
  for (const records of unmatched.values()) {
    const a = chooseAgent(records);
    if (!a) continue;
    const dir = normDir(a.directory);
    const matches = [];
    if (dir) tabs.forEach((tab, i) => {
      if (!matchedAgentByTab[i] && normDir(tab.directory) === dir && tabMatchesAgentCli(tab, a)) {
        matches.push(i);
      }
    });
    const idx = matches.length === 1 ? matches[0] : -1;
    candidates.set(a, idx);
    claims.set(idx, (claims.get(idx) || 0) + 1);
  }
  for (const [a, idx] of candidates) {
    if (idx >= 0 && claims.get(idx) === 1) {
      matchedAgentByTab[idx] = a;
    } else if (!tabs.length || a.status === "needs_input" || a.status === "working") {
      orphanActiveAgents.push(a);
    }
  }
  orphanActiveAgents.sort(agentOrder);

  // Pass 3: Demote ghost agent records on panes whose title has returned to a
  // bare shell (e.g. Ctrl-C / crashed CLI without SessionEnd) OR on non-unread
  // idle panes that are actively listening on a non-ephemeral server port
  // (< 49152, e.g. Vite :5173 after an ungraceful agy exit locked rename-tab).
  // Active working or needs_input agents are only demoted if the title is an
  // explicit bare shell executable (`zsh`/`bash`/`fish`, never a path) for > 60s.
  for (let i = 0; i < tabs.length; i += 1) {
    const a = matchedAgentByTab[i];
    if (!a) continue;
    const ts = agentTimestamp(a);
    if (a.status === "working" || a.status === "needs_input") {
      if (a.status === "needs_input" && tabs[i]?.hasUnread) continue;
      if (isBareShellProcessTitle(tabs[i]) && now > 0 && ts > 0 && (now - ts) > STALE_SHELL_AGENT_SECS) {
        matchedAgentByTab[i] = null;
      }
      continue;
    }
    if (tabs[i] && tabs[i].hasUnread) continue;
    if (serverPortsOf(tabs[i]).length > 0) {
      matchedAgentByTab[i] = null;
      continue;
    }
    if (isPlainShellTitle(tabs[i])) {
      if (now > 0 && (ts <= 0 || (now - ts) > STALE_SHELL_AGENT_SECS)) {
        matchedAgentByTab[i] = null;
      }
    }
  }

  // Only trust cmux's per-surface `tab.hasUnread` flag for row-level attention.
  // Workspace-level `w.unread` without a per-surface flag badges the workspace
  // card header instead of misattributing attention onto an unrelated idle pane.

  // Gather raw paired entries to compute the workspace's dominant project root.
  const pairedEntries = [];
  tabs.forEach((t, i) => {
    const a = matchedAgentByTab[i];
    const shortDir = shortenPath(t?.directory || a?.directory || w.directory);
    pairedEntries.push({ tab: t, agent: a, idx: i, shortDir, isAgent: !!a });
  });
  orphanActiveAgents.forEach((a, i) => {
    const shortDir = shortenPath(a?.directory || w.directory);
    pairedEntries.push({ tab: null, agent: a, idx: tabs.length + i, shortDir, isAgent: true });
  });

  const headerRoot = computeDominantRoot(pairedEntries);

  const allSurfaces = [];

  function pushSurface(entry) {
    const { tab, agent, idx, shortDir } = entry;
    const rowId = (tab && (tab.surfaceId || tab.panelId || tab.id))
      || (agent && (agent.surfaceId || agent.panelId || (agent.id ? "agent:" + agent.id : "")))
      || ("row:" + idx);
    const hasAgent = !!agent;
    const rawStatus = hasAgent ? String(agent.status || "").trim() : "shell";
    const sPorts = hasAgent ? [] : serverPortsOf(tab);

    const surfaceHasUnread = !!(tab && tab.hasUnread);
    let status = "shell";
    if (rawStatus === "needs_input") status = "blocked";
    else if (rawStatus === "working") status = "work";
    else if (hasAgent && rawStatus === "idle" && unread > 0 && surfaceHasUnread) status = "attn";
    else if (hasAgent && rawStatus === "idle") status = "idle";
    else if (hasAgent) status = "unknown";
    else if (sPorts.length > 0) status = "serving";
    else if (unread > 0 && surfaceHasUnread) status = "attn";

    const label = hasAgent ? cleanAgentLabel(agent, tab, status, headerRoot) : cleanShellLabel(tab);
    const relPath = relativeDirDisplay(shortDir, headerRoot, tab?.title);

    const since = hasAgent ? (epochNum(agent.sinceEpoch) ?? epochNum(agent.lastActivityAt)) : null;
    const lastTs = hasAgent ? agentTimestamp(agent) : 0;
    const elapsed = since !== null && now > 0 ? fmtElapsed(now - since) : "";
    const idleAge = lastTs > 0 && now > 0 ? fmtIdleAge(now - lastTs) : "";

    const swarmCount = status === "work" ? detectSwarmCount(agent, tab) : 0;
    const isSwarm = status === "work" && swarmCount > 0;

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
    } else if (isSwarm) {
      rightText = elapsed ? "swarm×" + swarmCount + " · " + elapsed : "swarm×" + swarmCount;
      rightColor = COLORS.swarm;
      rightHoverBg = COLORS.swarmPillHover;
      ledColor = COLORS.swarm;
      labelColor = "primary";
      focusBorderColor = COLORS.swarm;
    } else if (status === "work") {
      rightText = elapsed ? "running · " + elapsed : "running";
      rightColor = COLORS.work;
      rightHoverBg = COLORS.workPillHover;
      ledColor = COLORS.work;
      labelColor = "secondary";
      focusBorderColor = COLORS.work;
    } else if (status === "attn") {
      rightText = hasAgent
        ? (idleAge ? "done · " + idleAge : (elapsed ? "done · " + elapsed : "unread"))
        : "unread";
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
    } else if (status === "unknown") {
      rightText = rawStatus || "unknown";
      rightColor = "tertiary";
      rightHoverBg = COLORS.shellPillHover;
      ledColor = COLORS.shellLed;
      labelColor = "secondary";
      focusBorderColor = COLORS.attn;
    } else if (status === "serving") {
      rightText = sPorts.slice(0, 2).map((p) => ":" + p).join(" ");
      rightColor = COLORS.serving;
      rightHoverBg = COLORS.servingPillHover;
      ledColor = COLORS.serving;
      labelColor = "secondary";
      focusBorderColor = COLORS.serving;
    }

    const focusTarget = (tab && (tab.surfaceId || tab.panelId || tab.id))
      || "";

    if (agent && !tab && tabs.length) rightText += " · unlinked";
    allSurfaces.push({
      key: w.id + "::" + rowId,
      wsId: w.id,
      surfaceId: focusTarget,
      status,
      isAgent: hasAgent,
      swarmCount,
      isSwarm,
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

  // Sort: blocked -> work (largest swarm first) -> attn -> idle -> unknown -> serving shells -> idle shells (preserving tab order within tier)
  const tier = { blocked: 0, work: 1, attn: 2, idle: 3, unknown: 4, serving: 5, shell: 6 };
  const indexed = allSurfaces.map((s, order) => ({ s, order }));
  indexed.sort(
    (a, b) =>
      (tier[a.s.status] - tier[b.s.status]) ||
      ((b.s.swarmCount || 0) - (a.s.swarmCount || 0)) ||
      (a.order - b.order)
  );
  const sortedSurfaces = indexed.map((x) => x.s);

  const agentSurfaces = sortedSurfaces.filter((s) => s.isAgent);
  const shellSurfaces = sortedSurfaces.filter((s) => !s.isAgent);

  const blockedCount = agentSurfaces.filter((s) => s.status === "blocked").length;
  const workCount = agentSurfaces.filter((s) => s.status === "work").length;
  const hasBlocked = blockedCount > 0;
  const hasUnread = unread > 0;
  const hot = hasBlocked || hasUnread || workCount > 0;
  const cold = !hot && agentSurfaces.length === 0 && !shellSurfaces.some((s) => s.status === "serving");

  const indexLabel = String(index + 1);
  let alertBadge = null;
  if (hasBlocked) {
    alertBadge = {
      id: "alert",
      text: blockedCount > 1 ? String(blockedCount) : "!",
      bg: COLORS.blockedBadgeBg,
    };
  } else if (hasUnread) {
    alertBadge = {
      id: "alert",
      text: String(unread),
      bg: COLORS.attnBadgeBg,
    };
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
    indexLabel,
    alertBadge,
    agentSurfaces,
    shellSurfaces,
    hasBothGroups: agentSurfaces.length > 0 && shellSurfaces.length > 0,
  };
}

const stripItems = computed(() => {
  const now = Math.floor(epochNum(data.clock()?.epoch) ?? 0);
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
        s().status === "blocked" || s().isSwarm || s().status === "attn" || s().status === "serving"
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
          titleOverride.set(s().id, { title, setAt: Date.now() });
          setTitleTick(titleTick() + 1);
          cmux("workspace.action", { action: "rename", workspace_id: s().id, title });
        } else {
          titleOverride.delete(s().id);
          setTitleTick(titleTick() + 1);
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
  const alertBadgeItems = () => (s().alertBadge ? [s().alertBadge] : []);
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
      ZStack({ alignment: "trailing" }, [
        HStack({ spacing: 6 }, [
          Text(() => s().indexLabel)
            .font(10)
            .monospaced()
            .color(() => (s().selected ? "secondary" : "quaternary"))
            .frame({ minWidth: 14, alignment: "leading" }),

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

          ForEach({ items: alertBadgeItems, key: (b) => b.id }, (b) =>
            Text(() => b().text)
              .font(10)
              .monospaced()
              .weight("bold")
              .color("white")
              .paddingHorizontal(5.5)
              .paddingVertical(1)
              .background(() => b().bg)
              .cornerRadius(8)
              .frame({ minWidth: 17, alignment: "center" })
              .fixedSize()
          ),

          Spacer({ minLength: 20 }),
        ]).frame({ maxWidth: "infinity" }),

        ZStack({ alignment: "trailing" }, [
          ForEach({ items: hdrBranchItems, key: (b) => b.id }, (b) =>
            Text(() => b().text)
              .font(10)
              .monospaced()
              .lineLimit(1)
              .color("quaternary")
              .fixedSize()
              .hideOnHover()
          ),
          Image("xmark")
            .font(9)
            .weight("semibold")
            .color("secondary")
            .padding(5)
            .cornerRadius(10)
            .hoverBackground("#FFFFFF28")
            .showOnHover()
            .onTap(() => closeWorkspace(s().id)),
        ]),
      ]).paddingTrailing(2),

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
