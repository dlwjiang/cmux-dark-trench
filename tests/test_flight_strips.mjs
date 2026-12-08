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
const TIER = { blocked: 0, work: 1, attn: 2, idle: 3, unknown: 4, serving: 5, shell: 6 };

let casesChecked = 0;

for (const wUnread of UNREAD_COUNTS) {
  for (const s0 of AGENT_STATES) {
    for (const s1 of AGENT_STATES) {
      for (const u0 of BOOL) {
        for (const u1 of BOOL) {
          for (const focusedIdx of [-1, 0, 1]) {
            const tabs = [
              { surfaceId: "t0", title: s0 ? "task zero" : "zsh", directory: "/repo", focused: focusedIdx === 0, hasUnread: u0 },
              { surfaceId: "t1", title: s1 ? "task one" : "zsh", directory: "/repo", focused: focusedIdx === 1, hasUnread: u1 },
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
            for (const [idx, tabHasUnread, rawAgentStatus] of [
              ["t0", u0, s0],
              ["t1", u1, s1],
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

console.log(`PASS flight-strips.js invariants: ${casesChecked} exhaustive workspace configurations + 3 regression scenarios verified.`);
