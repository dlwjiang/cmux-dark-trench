#!/usr/bin/env node
/**
 * Exhaustive property & scenario tests for `sidebars/flight-strips.js`.
 *
 * Loads `sidebars/flight-strips.js` directly in a Node `vm` sandbox with a
 * minimal cmux DSL harness so tests exercise the exact production
 * `buildWorkspaceModel()` with zero drift.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FLIGHT_STRIPS_PATH = path.resolve(__dirname, "..", "sidebars", "flight-strips.js");
const SOURCE = fs.readFileSync(FLIGHT_STRIPS_PATH, "utf8");

function makeFluentProxy() {
  const fn = () => proxy;
  const proxy = new Proxy(fn, {
    get(_target, prop) {
      if (prop === Symbol.toPrimitive) return () => "";
      return fn;
    },
    apply() {
      return proxy;
    },
  });
  return proxy;
}

function loadFlightStrips() {
  const ctx = {
    console,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    RegExp,
    JSON,
    parseInt,
    parseFloat,
    isFinite,
    isNaN,
    data: {
      workspaces: () => [],
      selectedId: () => "",
      clock: () => ({ epoch: 1796621400 }),
    },
    signal: (init) => {
      let val = init;
      return [() => val, (next) => { val = next; }];
    },
    state: (init) => {
      let val = init;
      return [() => val, (next) => { val = next; }];
    },
    computed: (fn) => fn,
    cmux: () => {},
    sidebar: () => {},
    VStack: makeFluentProxy,
    HStack: makeFluentProxy,
    ZStack: makeFluentProxy,
    Text: makeFluentProxy,
    Image: makeFluentProxy,
    Spacer: makeFluentProxy,
    Divider: makeFluentProxy,
    Button: makeFluentProxy,
    Menu: makeFluentProxy,
    TextField: makeFluentProxy,
    RoundedRectangle: makeFluentProxy,
    Rectangle: makeFluentProxy,
    ForEach: makeFluentProxy,
    Reorderable: makeFluentProxy,
  };
  vm.createContext(ctx);
  vm.runInContext(SOURCE, ctx, { filename: FLIGHT_STRIPS_PATH });
  return ctx;
}

const ctx = loadFlightStrips();
const buildWorkspaceModel = ctx.buildWorkspaceModel;
assert.equal(typeof buildWorkspaceModel, "function", "buildWorkspaceModel must be defined");

const NOW = 1796621400;

{
  const label = (kind, title, agentTitle = "ok let's do the diagnostic") => {
    const model = buildWorkspaceModel({
      id: "ws-topics",
      tabs: [{ surfaceId: "s1", title, directory: "/src/trench", latestPrompt: "go ahead" }],
      agents: [{ id: "a1", surfaceId: "s1", kind, title: agentTitle, status: "working" }],
    }, 0, NOW);
    return model.agentSurfaces[0].label;
  };
  assert.equal(label("antigravity", "⚡3 · Bilingual TTS Flashcard Model"), "Bilingual TTS Flashcard Model");
  assert.equal(label("agy", "Gemini Decisions API"), "Gemini Decisions API");
  assert.equal(label("agy", "agy -c", "Session title"), "Session title");
  for (const activity of ["", "⠋ ", "⠙ | ", "[ ! ] Action Required | ", "[ . ] Action Required | "]) {
    assert.equal(label("codex", activity + "Improve left-side label clarity | trench"), "Improve left-side label clarity");
    assert.equal(label("codex", activity + "trench", "Fix sidebar"), "Fix sidebar");
  }
  assert.equal(label("codex", "Fix A | B | trench"), "Fix A | B");
  assert.equal(label("codex", "codex resume --last", "Fix sidebar"), "Fix sidebar");
  assert.equal(label("claude", "Claude Code", "Deck import"), "Deck import");
  assert.equal(label("claude", "New deck design"), "New deck design");
  assert.equal(label("custom-harness", "My manual label"), "My manual label");
}

// ---------------------------------------------------------------------------
// 1. Exact Collab / Kanso / Garden regressions
// ---------------------------------------------------------------------------
{
  // Collab with orphaned w.unread=1 (no tab.hasUnread): 14h idle row MUST stay green `idle`
  const collabOrphaned = buildWorkspaceModel(
    {
      id: "ws-collab",
      title: "Collab",
      directory: "/Users/me/Documents/GitHub/Collab",
      selected: false,
      unread: 1,
      tabs: [
        { surfaceId: "s-run-1", title: "so for our inkmorph page", directory: "/Users/me/Documents/GitHub/Collab", focused: false, hasUnread: false },
        { surfaceId: "s-run-2", title: "ok let's do the diagnostic", directory: "/Users/me/Documents/GitHub/Collab", focused: false, hasUnread: false },
        { surfaceId: "s-idle-14h", title: "so on the deployed thing", directory: "/Users/me/Documents/GitHub/Collab", focused: true, hasUnread: false },
      ],
      agents: [
        { id: "a1", surfaceId: "s-run-1", status: "working", sinceEpoch: NOW - 53, lastActivityAt: NOW - 5 },
        { id: "a2", surfaceId: "s-run-2", status: "working", sinceEpoch: NOW - 60, lastActivityAt: NOW - 10 },
        { id: "a3", surfaceId: "s-idle-14h", status: "idle", lastActivityAt: NOW - 14 * 3600 },
      ],
    },
    1,
    NOW
  );
  const idleRow = collabOrphaned.agentSurfaces.find((s) => s.surfaceId === "s-idle-14h");
  assert.ok(idleRow, "14h idle row must exist");
  assert.equal(idleRow.status, "idle", "14h idle row must NEVER be hijacked to attn");
  assert.match(idleRow.rightText, /^ready · 14h$/);
}

{
  // Collab with single-writer bridge (w.unread = 0): zero blue badge, zero attn rows
  const collabClean = buildWorkspaceModel(
    {
      id: "ws-collab",
      title: "Collab",
      directory: "/Users/me/Documents/GitHub/Collab",
      selected: false,
      unread: 0,
      tabs: [
        { surfaceId: "s-run-1", title: "so for our inkmorph page", directory: "/Users/me/Documents/GitHub/Collab", hasUnread: false },
        { surfaceId: "s-run-2", title: "ok let's do the diagnostic", directory: "/Users/me/Documents/GitHub/Collab", hasUnread: false },
        { surfaceId: "s-idle-14h", title: "so on the deployed thing", directory: "/Users/me/Documents/GitHub/Collab", hasUnread: false },
      ],
      agents: [
        { id: "a1", surfaceId: "s-run-1", status: "working", sinceEpoch: NOW - 53, lastActivityAt: NOW - 5 },
        { id: "a2", surfaceId: "s-run-2", status: "working", sinceEpoch: NOW - 60, lastActivityAt: NOW - 10 },
        { id: "a3", surfaceId: "s-idle-14h", status: "idle", lastActivityAt: NOW - 14 * 3600 },
      ],
    },
    1,
    NOW
  );
  assert.equal(collabClean.alertBadge, null, "No ghost unread badge when w.unread=0");
  assert.equal(collabClean.hasUnread, false);
  assert.deepEqual(
    Array.from(collabClean.agentSurfaces, (s) => s.status),
    ["work", "work", "idle"]
  );
}

{
  // Garden with genuine Stop (w.unread = 1 AND tab.hasUnread = true): renders blue `done · 44s`
  const gardenDone = buildWorkspaceModel(
    {
      id: "ws-garden",
      title: "Garden",
      directory: "/Users/me/Documents/GitHub/garden",
      selected: false,
      unread: 1,
      tabs: [
        { surfaceId: "s-garden", title: "there's a vekatesh rao article", directory: "/Users/me/Documents/GitHub/garden", hasUnread: true },
        { surfaceId: "s-old", title: "older chat", directory: "/Users/me/Documents/GitHub/garden", hasUnread: false },
      ],
      agents: [
        { id: "ag1", surfaceId: "s-garden", status: "idle", lastActivityAt: NOW - 44 },
        { id: "ag2", surfaceId: "s-old", status: "idle", lastActivityAt: NOW - 5 * 3600 },
      ],
    },
    3,
    NOW
  );
  assert.equal(gardenDone.alertBadge?.text, "1");
  const doneRow = gardenDone.agentSurfaces.find((s) => s.surfaceId === "s-garden");
  const oldRow = gardenDone.agentSurfaces.find((s) => s.surfaceId === "s-old");
  assert.equal(doneRow.status, "attn");
  assert.equal(doneRow.rightText, "done · 44s");
  assert.equal(oldRow.status, "idle");
  assert.equal(oldRow.rightText, "ready · 5h");
}

{
  // Swarm worker count: yellow `swarm×8 · 1h`, strips `⚡8 · ` from label, sorts above single running,
  // and NEVER overrides Ruby Red `blocked` or green `idle`.
  const kansoSwarm = buildWorkspaceModel(
    {
      id: "ws-kanso",
      title: "Kanso",
      directory: "/Users/me/Documents/GitHub/RWKV",
      selected: true,
      unread: 0,
      tabs: [
        { surfaceId: "s-single", title: "single agent task", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: false },
        { surfaceId: "s-swarm", title: "⚡8 · on the deck complete page", directory: "/Users/me/Documents/GitHub/RWKV", focused: true, hasUnread: false },
        { surfaceId: "s-blocked", title: "⚡4 · blocked swarm ask", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: true },
        { surfaceId: "s-idle-stale", title: "⚡3 · finished swarm", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: false },
      ],
      agents: [
        { id: "a1", surfaceId: "s-single", status: "working", sinceEpoch: NOW - 120, lastActivityAt: NOW - 5 },
        { id: "a2", surfaceId: "s-swarm", status: "working", sinceEpoch: NOW - 4800, lastActivityAt: NOW - 10 },
        { id: "a3", surfaceId: "s-blocked", status: "needs_input", sinceEpoch: NOW - 30, lastActivityAt: NOW - 30 },
        { id: "a4", surfaceId: "s-idle-stale", status: "idle", lastActivityAt: NOW - 300 },
      ],
    },
    2,
    NOW
  );
  // Sort order: blocked -> swarm×8 -> single running -> idle
  assert.deepEqual(
    Array.from(kansoSwarm.agentSurfaces, (s) => s.surfaceId),
    ["s-blocked", "s-swarm", "s-single", "s-idle-stale"]
  );
  const swarmRow = kansoSwarm.agentSurfaces.find((s) => s.surfaceId === "s-swarm");
  assert.equal(swarmRow.status, "work");
  assert.equal(swarmRow.isSwarm, true);
  assert.equal(swarmRow.swarmCount, 8);
  assert.equal(swarmRow.label, "on the deck complete page");
  assert.equal(swarmRow.rightText, "swarm×8 · 1h");
  assert.equal(swarmRow.rightColor, "#FACC15");
  assert.equal(swarmRow.ledColor, "#FACC15");
  assert.equal(swarmRow.focusBorderColor, "#FACC15");

  const blockedRow = kansoSwarm.agentSurfaces.find((s) => s.surfaceId === "s-blocked");
  assert.equal(blockedRow.status, "blocked");
  assert.equal(blockedRow.isSwarm, false);
  assert.equal(blockedRow.label, "blocked swarm ask");
  assert.equal(blockedRow.rightColor, "#E5484D");

  const idleRow = kansoSwarm.agentSurfaces.find((s) => s.surfaceId === "s-idle-stale");
  assert.equal(idleRow.status, "idle");
  assert.equal(idleRow.isSwarm, false);
  assert.equal(idleRow.label, "finished swarm");
  assert.equal(idleRow.rightText, "ready · 5m");
}

// ---------------------------------------------------------------------------
// 2. Exhaustive property check: Invariants I6 (No False Blame) & I7 (Monotonicity)
// ---------------------------------------------------------------------------
const AGENT_STATES = ["needs_input", "working", "idle", null];
const UNREAD_COUNTS = [0, 1, 2];
const BOOL = [false, true];
const PORT_SETS = [[], [5173]];
const TIER = { blocked: 0, work: 1, attn: 2, idle: 3, unknown: 4, serving: 5, shell: 6 };

let casesChecked = 0;

for (const wUnread of UNREAD_COUNTS) {
  for (const s0 of AGENT_STATES) {
    for (const s1 of AGENT_STATES) {
      for (const u0 of BOOL) {
        for (const u1 of BOOL) {
          for (const p0 of PORT_SETS) {
            for (const focusedIdx of [-1, 0, 1]) {
              const tabs = [
                { surfaceId: "t0", title: s0 ? "task zero" : "zsh", directory: "/repo", focused: focusedIdx === 0, hasUnread: u0, ports: p0 },
                { surfaceId: "t1", title: s1 ? "task one" : "zsh", directory: "/repo", focused: focusedIdx === 1, hasUnread: u1, ports: [] },
              ];
              const agents = [];
              if (s0) agents.push({ id: "a0", surfaceId: "t0", status: s0, sinceEpoch: NOW - 30, lastActivityAt: NOW - 30 });
              if (s1) {
                const age1 = s1 === "idle" ? 36000 : 120;
                agents.push({ id: "a1", surfaceId: "t1", status: s1, sinceEpoch: NOW - age1, lastActivityAt: NOW - age1 });
              }

              const model = buildWorkspaceModel(
                {
                  id: "ws-prop",
                  title: "PropTest",
                  directory: "/repo",
                  selected: focusedIdx >= 0,
                  unread: wUnread,
                  tabs,
                  agents,
                },
                0,
                NOW
              );

              const all = [...model.agentSurfaces, ...model.shellSurfaces];
              const byId = new Map(all.map((r) => [r.surfaceId, r]));

              // I6: No row may EVER be `attn` unless its own tab has `hasUnread === true` AND `wUnread > 0`.
              for (const [idx, tabHasUnread, rawAgentStatus, tabPorts] of [
                ["t0", u0, s0, p0],
                ["t1", u1, s1, []],
              ]) {
                const row = byId.get(idx);
                assert.ok(row, `Row ${idx} missing`);
                if (row.status === "attn") {
                  assert.equal(tabHasUnread, true, `I6 violated: row ${idx} marked attn with tab.hasUnread=false (wUnread=${wUnread}, raw=${rawAgentStatus})`);
                  assert.ok(wUnread > 0, `I6 violated: row ${idx} marked attn with wUnread=0`);
                  assert.notEqual(rawAgentStatus, "working", `I6 violated: working row marked attn`);
                  assert.notEqual(rawAgentStatus, "needs_input", `I6 violated: blocked row marked attn`);
                }
                // I7a: Priority guarantees
                if (rawAgentStatus === "needs_input") {
                  assert.equal(row.status, "blocked", `I7 violated: needs_input did not render blocked`);
                }
                if (rawAgentStatus === "working") {
                  assert.equal(row.status, "work", `I7 violated: working did not render work`);
                }
                // I9: Non-unread idle or shell tab with a live server port MUST render `serving`.
                if ((rawAgentStatus === null || rawAgentStatus === "idle") && !tabHasUnread && tabPorts.length > 0) {
                  assert.equal(row.status, "serving", `I9 violated: live server port hidden behind ${row.status}`);
                }
              }

              // I7b: Tier sort monotonicity within agentSurfaces and shellSurfaces
              for (const group of [model.agentSurfaces, model.shellSurfaces]) {
                for (let i = 1; i < group.length; i++) {
                  assert.ok(
                    TIER[group[i - 1].status] <= TIER[group[i].status],
                    `I7b violated: unsorted tiers ${group.map((g) => g.status).join(",")}`
                  );
                }
              }

              casesChecked++;
            }
          }
        }
      }
    }
  }
}

console.log(`PASS flight-strips.js invariants: ${casesChecked} exhaustive workspace configurations + 3 regression scenarios verified.`);

// ---------------------------------------------------------------------------
// 4. Synthetic `fallback-*` / surface-ID authority regressions & invariants
// ---------------------------------------------------------------------------
{
  // 4a. Theory A Marketing: surface with ONLY an antigravity `fallback-*` working ghost
  //     (from cmux built-in hook empty-stdin retry) MUST NOT fabricate an agent row
  //     (`running`, `ready`, or unread `done`). It drops to plain shell.
  const mOnlyGhost = buildWorkspaceModel(
    {
      id: "ws-tam",
      title: "Theory A Marketing",
      directory: "/Users/me/Documents/GitHub/TheoryAProduction",
      selected: false,
      unread: 1,
      tabs: [
        { surfaceId: "E73FCB47-5359-4AA5-A331-87B3EC8B8C6B", title: "we previously had some posts on...", directory: "/Users/me/Documents/GitHub/TheoryAProduction", focused: false, hasUnread: false },
      ],
      agents: [
        {
          id: "fallback-3dec79fefbaefedc",
          sessionId: "fallback-3dec79fefbaefedc",
          kind: "antigravity",
          surfaceId: "E73FCB47-5359-4AA5-A331-87B3EC8B8C6B",
          status: "working",
          sinceEpoch: NOW - 3600,
          lastActivityAt: NOW - 3600,
        },
      ],
    },
    0,
    NOW
  );
  assert.equal(mOnlyGhost.agentSurfaces.length, 0, "Antigravity synthetic-only fallback-* must not fabricate an agent row");
  assert.equal(mOnlyGhost.shellSurfaces.length, 1);
  assert.equal(mOnlyGhost.shellSurfaces[0].status, "shell");

  // 4b. Real UUID antigravity session (idle 11s later) + fallback-* working ghost on same surface:
  //     real idle session immediately wins with zero 180s stall.
  const mRealAndGhost = buildWorkspaceModel(
    {
      id: "ws-tam2",
      title: "Theory A Marketing",
      directory: "/Users/me/Documents/GitHub/TheoryAProduction",
      selected: false,
      unread: 0,
      tabs: [
        { surfaceId: "s-e73", title: "we previously had some posts on...", directory: "/Users/me/Documents/GitHub/TheoryAProduction", focused: false, hasUnread: false },
      ],
      agents: [
        {
          id: "antigravity/fallback-3dec79fefbaefedc",
          sessionId: "fallback-3dec79fefbaefedc",
          kind: "antigravity",
          surfaceId: "s-e73",
          status: "working",
          lastActivityAt: NOW - 20,
        },
        {
          id: "d2a37a6a-28cb-4170-9fa9-d2b80e24cadc",
          sessionId: "d2a37a6a-28cb-4170-9fa9-d2b80e24cadc",
          kind: "antigravity",
          surfaceId: "s-e73",
          status: "idle",
          lastActivityAt: NOW - 9,
        },
      ],
    },
    0,
    NOW
  );
  assert.equal(mRealAndGhost.agentSurfaces[0].status, "idle", "Real idle session must beat fallback-* working ghost immediately");

  // 4c. Real UUID antigravity session (working) + fallback-* idle ghost -> real working wins.
  const mRealWorking = buildWorkspaceModel(
    {
      id: "ws-real-work",
      title: "Active",
      directory: "/repo",
      selected: false,
      unread: 0,
      tabs: [
        { surfaceId: "s-1", title: "real work", directory: "/repo", focused: false, hasUnread: false },
      ],
      agents: [
        { id: "fallback-aaa", sessionId: "fallback-aaa", kind: "antigravity", surfaceId: "s-1", status: "idle", lastActivityAt: NOW - 1 },
        { id: "b4fbb4eb-f62c-45f0-bef9-60d3b8685e72", sessionId: "b4fbb4eb-f62c-45f0-bef9-60d3b8685e72", kind: "antigravity", surfaceId: "s-1", status: "working", sinceEpoch: NOW - 30, lastActivityAt: NOW - 5 },
      ],
    },
    0,
    NOW
  );
  assert.equal(mRealWorking.agentSurfaces[0].status, "work", "Real working session must beat fallback-* idle ghost");

  // 4d. Non-REQUIRES_NAMED_SESSION CLI (e.g. claude):
  //     - standalone fallback-* stays working
  //     - live same-kind named session supersedes fallback-*
  //     - an unrelated ended named session MUST NOT cross-suppress an active fallback-* session
  const mOtherCliFallback = buildWorkspaceModel(
    {
      id: "ws-other-cli",
      title: "Other CLI",
      directory: "/repo",
      selected: false,
      unread: 0,
      tabs: [
        { surfaceId: "s-c1", title: "claude", directory: "/repo", focused: false, hasUnread: false },
        { surfaceId: "s-c2", title: "claude", directory: "/repo", focused: false, hasUnread: false },
        { surfaceId: "s-c3", title: "claude", directory: "/repo", focused: false, hasUnread: false },
      ],
      agents: [
        { id: "fallback-c1", sessionId: "fallback-c1", kind: "claude", surfaceId: "s-c1", status: "working", lastActivityAt: NOW - 10 },
        { id: "fallback-c2", sessionId: "fallback-c2", kind: "claude", surfaceId: "s-c2", status: "working", lastActivityAt: NOW - 10 },
        { id: "01a23117-87c4-7223-b193-a12115549701", sessionId: "01a23117-87c4-7223-b193-a12115549701", kind: "claude", surfaceId: "s-c2", status: "idle", lastActivityAt: NOW - 5 },
        // Active fallback-backed claude at t=NOW-10 while an unrelated named claude ended at t=NOW-9
        { id: "fallback-c3", sessionId: "fallback-c3", kind: "claude", surfaceId: "s-c3", status: "working", lastActivityAt: NOW - 10 },
        { id: "01a23117-87c4-7223-b193-a12115549799", sessionId: "01a23117-87c4-7223-b193-a12115549799", kind: "claude", surfaceId: "s-c3", status: "ended", lastActivityAt: NOW - 9 },
      ],
    },
    0,
    NOW
  );
  const byId = new Map(mOtherCliFallback.agentSurfaces.map((r) => [r.surfaceId, r]));
  assert.equal(byId.get("s-c1")?.status, "work");
  assert.equal(byId.get("s-c2")?.status, "idle");
  assert.equal(byId.get("s-c3")?.status, "work", "Unrelated ended named claude session must not suppress active fallback-backed claude");
  assert.equal(mOtherCliFallback.shellSurfaces.length, 0);

  // 4e. Exact Pixel world Codex exit bug + authority edge cases:
  const mCodexExited = buildWorkspaceModel(
    {
      id: "ws-pixel-world",
      title: "Pixel world",
      directory: "/Users/me/Documents/GitHub/MatchCutTestAstra",
      selected: false,
      unread: 0,
      tabs: [
        // Live Codex pane with real UUID + phantom fallback-*
        { surfaceId: "s-live", title: "Explain how to run it | MatchCutTestAstra", directory: "/Users/me/Documents/GitHub/MatchCutTestAstra", focused: false, hasUnread: false },
        // Exited Codex pane (shell path title + stale latestPrompt + lingering fallback-*)
        { surfaceId: "s-exited", title: "…/Documents/GitHub/Portfolio", latestPrompt: "hmm this is way too photolr...", directory: "/Users/me/Documents/GitHub/Portfolio", focused: false, hasUnread: false },
        // Exited Codex pane with custom/renamed title and very recent fallback-* (3s ago)
        { surfaceId: "s-exited-recent", title: "My notes", directory: "/Users/me/Documents/GitHub/Portfolio", focused: false, hasUnread: false },
        // Defensive: Codex fallback-* with needs_input still surfaces blocked even alongside an idle named session
        { surfaceId: "s-codex-gate", title: "codex", directory: "/Users/me/Documents/GitHub/MatchCutTestAstra", focused: false, hasUnread: false },
        // Same synthetic session resolved its own needs_input (needs_input @ -20, working @ -10):
        // must NOT resurrect the stale needs_input after filtering out synthetic working.
        { surfaceId: "s-resolved-gate", title: "My notes", directory: "/Users/me/Documents/GitHub/Portfolio", focused: false, hasUnread: false },
        // Genuine sessionId paired with a surface-keyed registry row id (`codex:s-named-row`)
        // must still classify as named and stay live (even if another session with that row id ended).
        { surfaceId: "s-named-row", title: "codex", directory: "/Users/me/Documents/GitHub/MatchCutTestAstra", focused: false, hasUnread: false },
        // Panel-only fallback (`panelId` without `surfaceId`, keyed by panelId)
        { panelId: "p-only", title: "zsh", directory: "/Users/me/Documents/GitHub/Portfolio", focused: false, hasUnread: false },
        // Tab alias fallback (record matched via surfaceId, synthetic key uses tab's panelId)
        { surfaceId: "s-alias", panelId: "p-alias", title: "zsh", directory: "/Users/me/Documents/GitHub/Portfolio", focused: false, hasUnread: false },
      ],
      agents: [
        { id: "fallback-2906d3d392d80bfd", sessionId: "fallback-2906d3d392d80bfd", kind: "codex", surfaceId: "s-live", status: "working", sinceEpoch: NOW - 7 * 3600, lastActivityAt: NOW - 300 },
        { id: "01a27c78-268d-75d2-883c-f01094da59c6", sessionId: "01a27c78-268d-75d2-883c-f01094da59c6", kind: "codex", surfaceId: "s-live", status: "idle", lastActivityAt: NOW - 15 },
        { id: "fallback-e2133f34c6b3afb7", sessionId: "fallback-e2133f34c6b3afb7", kind: "codex", surfaceId: "s-exited", status: "working", sinceEpoch: NOW - 3 * 3600 - 1800, lastActivityAt: NOW - 16 * 60 },
        { id: "fallback-recent", sessionId: "fallback-recent", kind: "codex", surfaceId: "s-exited-recent", status: "working", sinceEpoch: NOW - 120, lastActivityAt: NOW - 3 },
        // Named idle @ NOW-12 + synthetic needs_input @ NOW-10 -> must preserve blocked approval
        { id: "01a27c78-0000-7000-8000-000000000001", sessionId: "01a27c78-0000-7000-8000-000000000001", kind: "codex", surfaceId: "s-codex-gate", status: "idle", lastActivityAt: NOW - 12 },
        { id: "fallback-gate", sessionId: "fallback-gate", kind: "codex", surfaceId: "s-codex-gate", status: "needs_input", lastActivityAt: NOW - 10 },
        // Same synthetic session: stale needs_input @ NOW-20 superseded by working @ NOW-10 -> drops cleanly to shell
        { id: "fallback-res", sessionId: "fallback-res", kind: "codex", surfaceId: "s-resolved-gate", status: "needs_input", lastActivityAt: NOW - 20 },
        { id: "fallback-res", sessionId: "fallback-res", kind: "codex", surfaceId: "s-resolved-gate", status: "working", lastActivityAt: NOW - 10 },
        // Genuine sessionId + surface-keyed row id, plus an older ended session sharing the same row id
        { id: "codex:s-named-row", sessionId: "01a27c78-0000-7000-8000-000000000002", kind: "codex", surfaceId: "s-named-row", status: "ended", lastActivityAt: NOW - 2 },
        { id: "codex:s-named-row", sessionId: "01a27c78-0000-7000-8000-000000000003", kind: "codex", surfaceId: "s-named-row", status: "working", sinceEpoch: NOW - 30, lastActivityAt: NOW - 5 },
        // Panel-only fallback
        { id: "codex:p-only", sessionId: "codex:p-only", kind: "codex", panelId: "p-only", status: "working", lastActivityAt: NOW - 5 },
        // Tab-alias fallback (surfaceId matched, key is panelId)
        { id: "codex:p-alias", kind: "codex", surfaceId: "s-alias", status: "working", lastActivityAt: NOW - 5 },
        // Orphan synthetic-only Codex record on a closed tab must NOT leak into agentSurfaces
        { id: "fallback-orphan", sessionId: "fallback-orphan", kind: "codex", surfaceId: "s-closed-tab", status: "working", lastActivityAt: NOW - 5 },
      ],
    },
    0,
    NOW
  );
  const codexAgentsById = new Map(mCodexExited.agentSurfaces.map((r) => [r.surfaceId || r.id, r]));
  const codexShellsById = new Map(mCodexExited.shellSurfaces.map((r) => [r.surfaceId || r.id, r]));
  assert.equal(codexAgentsById.get("s-live")?.status, "idle", "Live Codex UUID idle session must win over fallback-*");
  assert.equal(codexAgentsById.has("s-exited"), false, "Exited Codex pane with only fallback-* must not appear as an agent");
  assert.equal(codexShellsById.get("s-exited")?.status, "shell");
  assert.equal(codexShellsById.get("s-exited")?.label, "zsh");
  assert.equal(codexAgentsById.has("s-exited-recent"), false, "Recently exited Codex pane with fallback-* must immediately drop to shell");
  assert.equal(codexShellsById.get("s-exited-recent")?.status, "shell");
  assert.equal(codexAgentsById.get("s-codex-gate")?.status, "blocked", "Codex fallback-* needs_input must defensively remain blocked even when named session is idle");
  assert.equal(codexAgentsById.has("s-resolved-gate"), false, "Superseded synthetic needs_input must not be resurrected after synthetic working is excluded");
  assert.equal(codexShellsById.get("s-resolved-gate")?.status, "shell");
  assert.equal(codexAgentsById.get("s-named-row")?.status, "work", "Genuine sessionId paired with surface-keyed row id must remain named and working");
  assert.equal(codexAgentsById.has("p-only"), false, "Panel-only synthetic fallback must drop to shell");
  assert.equal(codexShellsById.get("p-only")?.status, "shell");
  assert.equal(codexAgentsById.has("s-alias"), false, "Tab-alias synthetic fallback must drop to shell");
  assert.equal(codexShellsById.get("s-alias")?.status, "shell");
  assert.equal(codexAgentsById.has("s-closed-tab"), false, "Orphan synthetic-only Codex record must never leak into agentSurfaces");

  // 4f. Invariant check across codex and antigravity:
  //     Injecting any synthetic non-approval (working/idle) record in any order, age, or
  //     with/without an ended named record MUST leave rendered [status, label, rightText]
  //     identical to the baseline without the synthetic record.
  for (const kind of ["codex", "antigravity"]) {
    const baseConfigs = [
      { name: "empty", agents: [] },
      { name: "ended-only", agents: [{ id: "uuid-ended", sessionId: "uuid-ended", kind, surfaceId: "s-inv", status: "ended", lastActivityAt: NOW - 15 }] },
      { name: "named-work", agents: [{ id: "uuid-work", sessionId: "uuid-work", kind, surfaceId: "s-inv", status: "working", sinceEpoch: NOW - 90, lastActivityAt: NOW - 5 }] },
      { name: "named-idle", agents: [{ id: "uuid-idle", sessionId: "uuid-idle", kind, surfaceId: "s-inv", status: "idle", lastActivityAt: NOW - 120 }] },
      { name: "named-gate", agents: [{ id: "uuid-gate", sessionId: "uuid-gate", kind, surfaceId: "s-inv", status: "needs_input", lastActivityAt: NOW - 20 }] },
    ];
    const syntheticNoise = [
      { id: "fallback-deadbeef", sessionId: "fallback-deadbeef", kind, surfaceId: "s-inv", status: "working", sinceEpoch: NOW - 7200, lastActivityAt: NOW - 2 },
      { id: `${kind}:s-inv`, sessionId: `${kind}:s-inv`, kind, surfaceId: "s-inv", status: "idle", lastActivityAt: NOW - 1 },
    ];
    const project = (agents, title) => {
      const m = buildWorkspaceModel(
        {
          id: "ws-inv",
          title: "Invariant",
          directory: "/repo",
          selected: false,
          unread: 0,
          tabs: [{ surfaceId: "s-inv", title, directory: "/repo", focused: false, hasUnread: false }],
          agents,
        },
        0,
        NOW
      );
      const row = m.agentSurfaces[0] || m.shellSurfaces[0];
      return [m.agentSurfaces.length, m.shellSurfaces.length, row.status, row.label, row.rightText];
    };
    for (const title of ["zsh", "Custom prompt title"]) {
      for (const cfg of baseConfigs) {
        const expected = project(cfg.agents, title);
        for (const noise of syntheticNoise) {
          assert.deepEqual(project([...cfg.agents, noise], title), expected, `${kind}/${cfg.name}/${title} + trailing synthetic`);
          assert.deepEqual(project([noise, ...cfg.agents], title), expected, `${kind}/${cfg.name}/${title} + leading synthetic`);
        }
      }
    }
  }
  console.log("PASS synthetic fallback authority regressions & invariants (6 suites)");
}

// ---------------------------------------------------------------------------
// 5. Kanso :5173 regression: live dev server port on a locked-title ghost idle pane
// ---------------------------------------------------------------------------
{
  const kansoPort = buildWorkspaceModel(
    {
      id: "ws-kanso-port",
      title: "Kanso",
      directory: "/Users/me/Documents/GitHub/RWKV",
      selected: true,
      unread: 1,
      tabs: [
        // Exact Kanso bug: rename-tab locked title, dead idle agent 8h ago, Vite listening on 5173 (+ ephemeral 53773)
        { surfaceId: "s-vite", title: "i ran cap:sync, again bc i had new changes…", directory: "/Users/me/Documents/GitHub/RWKV", focused: true, hasUnread: false, ports: [5173, 53773] },
        // Normal idle agy with only ephemeral sidecar port 53773 MUST stay ready
        { surfaceId: "s-agy-idle", title: "can we create a deck for understanding…", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: false, ports: [53773] },
        // Working agent with port 5173 MUST stay working
        { surfaceId: "s-agy-work", title: "active agent", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: false, ports: [5173] },
        // Unread idle agent with port 5173 MUST keep blue attn until read
        { surfaceId: "s-agy-unread", title: "finished agent", directory: "/Users/me/Documents/GitHub/RWKV", focused: false, hasUnread: true, ports: [5173] },
      ],
      agents: [
        { id: "a-vite", kind: "antigravity", status: "idle", surfaceId: "s-vite", lastActivityAt: NOW - 8 * 3600 },
        { id: "a-idle", kind: "antigravity", status: "idle", surfaceId: "s-agy-idle", lastActivityAt: NOW - 60 },
        { id: "a-work", kind: "antigravity", status: "working", surfaceId: "s-agy-work", sinceEpoch: NOW - 120, lastActivityAt: NOW - 5 },
        { id: "a-unread", kind: "antigravity", status: "idle", surfaceId: "s-agy-unread", lastActivityAt: NOW - 30 },
      ],
    },
    2,
    NOW
  );
  const viteRow = kansoPort.shellSurfaces.find((s) => s.surfaceId === "s-vite");
  assert.ok(viteRow, "Locked-title ghost idle pane serving :5173 must demote to serving shell");
  assert.equal(viteRow.status, "serving");
  assert.equal(viteRow.rightText, ":5173");
  assert.equal(viteRow.rightColor, "#A78BFA");

  const idleRow = kansoPort.agentSurfaces.find((s) => s.surfaceId === "s-agy-idle");
  assert.ok(idleRow, "Idle agy with only ephemeral port 53773 must stay an agent");
  assert.equal(idleRow.status, "idle");

  const workRow = kansoPort.agentSurfaces.find((s) => s.surfaceId === "s-agy-work");
  assert.ok(workRow && workRow.status === "work", "Working agent with port must stay work");

  const unreadRow = kansoPort.agentSurfaces.find((s) => s.surfaceId === "s-agy-unread");
  assert.ok(unreadRow && unreadRow.status === "attn", "Unread idle agent with port must stay attn");
  console.log("PASS Kanso :5173 locked-title serving port regressions (4 cases)");
}
