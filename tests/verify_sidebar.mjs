import fs from "node:fs";
import vm from "node:vm";
import assert from "node:assert/strict";

const src = fs.readFileSync(new URL("../sidebars/flight-strips.js", import.meta.url), "utf8");

function makeHarness(workspaces, selectedId = "w1", clockEpoch = 100000) {
  const calls = [];
  let currentWorkspaces = workspaces;
  let currentSelected = selectedId;
  let currentClock = clockEpoch;

  const makeView = () => new Proxy({}, {
    get(_t, prop) {
      if (prop === "then") return undefined;
      return (...args) => makeView();
    },
  });

  const sandbox = {
    console,
    Date,
    Math,
    Number,
    String,
    Array,
    Map,
    Set,
    Object,
    JSON,
    signal(init) {
      let v = init;
      return [() => v, (nv) => { v = nv; }];
    },
    computed(fn) { return fn; },
    data: {
      workspaces: () => currentWorkspaces,
      selectedId: () => currentSelected,
      clock: () => ({ epoch: currentClock }),
    },
    cmux(method, params) { calls.push({ method, params }); },
    sidebar() {},
    HStack: makeView,
    VStack: makeView,
    ZStack: makeView,
    Text: makeView,
    Image: makeView,
    Rectangle: makeView,
    RoundedRectangle: makeView,
    Spacer: makeView,
    Divider: makeView,
    Button: makeView,
    Menu: makeView,
    TextField: makeView,
    ForEach: makeView,
    Reorderable: makeView,
  };

  vm.createContext(sandbox);
  vm.runInContext(src + "\nthis.__exports = { buildWorkspaceModel, serverPortsOf, cleanShellLabel, computeDominantRoot, relativeDirDisplay, selectWorkspace, isSelected, displayTitle, titleOverride, stripItems };", sandbox);
  return {
    ...sandbox.__exports,
    calls,
    setState({ workspaces: w, selectedId: s, clockEpoch: c }) {
      if (w !== undefined) currentWorkspaces = w;
      if (s !== undefined) currentSelected = s;
      if (c !== undefined) currentClock = c;
    },
  };
}

// 1. Ended nested CLI does not hijack foreground row
{
  const ws = {
    id: "w1", title: "Collab", selected: true, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "c1", kind: "codex", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "c1", kind: "codex", status: "ended", surfaceId: "s1", lastActivityAt: 1020 },
      { id: "a1", kind: "antigravity", status: "idle", surfaceId: "s1", lastActivityAt: 1050 },
    ],
  };
  const h = makeHarness([ws], "w1", 1100);
  const m = h.buildWorkspaceModel(ws, 0, 1100);
  assert.equal(m.agentSurfaces.length, 1);
  assert.equal(m.agentSurfaces[0].status, "idle");
  assert.equal(m.hasBlocked, false);
}

// 2. Dead nested codex working (no ended) beaten by newer agy idle (>90s), while finishing subagent/child preserves parent working & needs_input
{
  const ws1 = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "c1", kind: "codex", status: "working", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "a1", kind: "antigravity", status: "idle", surfaceId: "s1", lastActivityAt: 1100 },
    ],
  };
  const h1 = makeHarness([ws1], "w0", 1120);
  assert.equal(h1.buildWorkspaceModel(ws1, 0, 1120).agentSurfaces[0].status, "idle");

  // Same-kind subagent finishing 20s into parent's turn MUST NOT flip parent from working to idle
  const wsSub = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "parent", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "sub", kind: "antigravity", status: "idle", surfaceId: "s1", lastActivityAt: 1020 },
    ],
  };
  const hSub = makeHarness([wsSub], "w0", 1025);
  assert.equal(hSub.buildWorkspaceModel(wsSub, 0, 1025).agentSurfaces[0].status, "work");

  // Background subagent finishing later MUST NEVER hide an active needs_input gate
  const wsAsk = {
    id: "w1", title: "Collab", selected: false, unread: 1,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "parent", kind: "antigravity", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "sub", kind: "antigravity", status: "idle", surfaceId: "s1", lastActivityAt: 1500 },
    ],
  };
  const hAsk = makeHarness([wsAsk], "w0", 1510);
  assert.equal(hAsk.buildWorkspaceModel(wsAsk, 0, 1510).agentSurfaces[0].status, "blocked");

  // Same-second ended + live working record does not suppress live working
  const wsSameSec = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "a1", kind: "antigravity", status: "ended", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "a1", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1000 },
    ],
  };
  const hSameSec = makeHarness([wsSameSec], "w0", 1005);
  assert.equal(hSameSec.buildWorkspaceModel(wsSameSec, 0, 1005).agentSurfaces[0].status, "work");

  const ws2 = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Fix auth", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [
      { id: "a1", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "c1", kind: "codex", status: "idle", surfaceId: "s1", lastActivityAt: 1045 },
    ],
  };
  const h2 = makeHarness([ws2], "w0", 1050);
  assert.equal(h2.buildWorkspaceModel(ws2, 0, 1050).agentSurfaces[0].status, "work");
}

// 3. Real needs_input survives past 4h (14,401s), while crashed needs_input back at bare "zsh" demotes after 60s
{
  const wsOpen = {
    id: "w1", title: "Collab", selected: false, unread: 1,
    tabs: [{ surfaceId: "s1", title: "Deploy?", directory: "/repo" }],
    agents: [{ id: "a1", kind: "antigravity", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 }],
  };
  const hOpen = makeHarness([wsOpen], "w0", 15401);
  const mOpen = hOpen.buildWorkspaceModel(wsOpen, 0, 15401);
  assert.equal(mOpen.agentSurfaces[0].status, "blocked");
  assert.equal(mOpen.hasBlocked, true);

  const wsCrashed = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "zsh", directory: "/repo" }],
    agents: [{ id: "a1", kind: "antigravity", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 }],
  };
  const hCrashed = makeHarness([wsCrashed], "w0", 1070);
  const mCrashed = hCrashed.buildWorkspaceModel(wsCrashed, 0, 1070);
  assert.equal(mCrashed.agentSurfaces.length, 0);
  assert.equal(mCrashed.shellSurfaces.length, 1);

  // Active working on path title MUST NOT demote even after 5m
  const wsPath = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "/Users/me/Documents/GitHub/Collab", directory: "/Users/me/Documents/GitHub/Collab" }],
    agents: [{ id: "a1", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1000 }],
  };
  const hPath = makeHarness([wsPath], "w0", 1300);
  assert.equal(hPath.buildWorkspaceModel(wsPath, 0, 1300).agentSurfaces[0].status, "work");
}

// 4. now === 0 startup does NOT demote idle agent
{
  const ws = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "/repo", directory: "/repo" }],
    agents: [{ id: "a1", kind: "antigravity", status: "idle", surfaceId: "s1", lastActivityAt: 1000 }],
  };
  const h = makeHarness([ws], "w0", 0);
  assert.equal(h.buildWorkspaceModel(ws, 0, 0).agentSurfaces.length, 1);
}

// 5. Pass 2 prefers canonical full path over leaf tie and focuses live tab surfaceId
{
  const ws = {
    id: "w1", title: "Work", selected: false, unread: 0,
    tabs: [
      { surfaceId: "live-A", title: "codex", directory: "/a/src" },
      { surfaceId: "live-B", title: "codex", directory: "/b/src" },
    ],
    agents: [
      { id: "c1", kind: "codex", status: "needs_input", surfaceId: "gone", directory: "/b/src", lastActivityAt: 1000 },
    ],
  };
  const h = makeHarness([ws], "w0", 1010);
  const m = h.buildWorkspaceModel(ws, 0, 1010);
  assert.equal(m.agentSurfaces.length, 1);
  assert.equal(m.agentSurfaces[0].surfaceId, "live-B");
  assert.equal(m.agentSurfaces[0].key, "w1::live-B");
  assert.equal(m.shellSurfaces[0].surfaceId, "live-A");
}

// 6. Pass 1 indexes tab.panelId & reverse alias `agy` works
{
  const ws = {
    id: "w1", title: "Work", selected: false, unread: 0,
    tabs: [{ panelId: "panel-77", title: "antigravity", directory: "/repo" }],
    agents: [{ id: "a1", kind: "agy", status: "working", panelId: "panel-77", lastActivityAt: 1000 }],
  };
  const h = makeHarness([ws], "w0", 1010);
  const m = h.buildWorkspaceModel(ws, 0, 1010);
  assert.equal(m.agentSurfaces.length, 1);
  assert.equal(m.agentSurfaces[0].surfaceId, "panel-77");
}

// 7. Unread shell renders blue `attn`, unknown phase renders `unknown` (not green `ready`)
{
  const ws = {
    id: "w1", title: "Work", selected: false, unread: 1,
    tabs: [
      { surfaceId: "s1", title: "bash", hasUnread: true },
      { surfaceId: "s2", title: "Gemini", hasUnread: false },
    ],
    agents: [
      { id: "g1", kind: "gemini", status: "paused", surfaceId: "s2", lastActivityAt: 1000 },
    ],
  };
  const h = makeHarness([ws], "w0", 1010);
  const m = h.buildWorkspaceModel(ws, 0, 1010);
  assert.equal(m.shellSurfaces[0].status, "attn");
  assert.equal(m.shellSurfaces[0].rightText, "unread");
  assert.equal(m.shellSurfaces[0].label, "bash");
  assert.equal(m.agentSurfaces[0].status, "unknown");
  assert.equal(m.agentSurfaces[0].rightText, "paused");
}

// 8. Ports, shell names, dominant root 50/50 tie, relativeDirDisplay repeated leaf, ms timestamps, orphan keys
{
  const h = makeHarness([], "w0", 1000);
  assert.deepEqual(Array.from(h.serverPortsOf({ ports: [3000, 3000.5, 55000, 0, -5, 8080] })), [3000, 8080]);
  assert.equal(h.cleanShellLabel({ title: "fish" }), "fish");
  assert.equal(h.cleanShellLabel({ title: "-bash" }), "bash");
  assert.equal(h.cleanShellLabel({ title: "/Users/me/repo" }), "zsh");
  assert.equal(h.computeDominantRoot([
    { shortDir: "~/GitHub/RepoA", isAgent: true },
    { shortDir: "~/GitHub/RepoB", isAgent: true },
  ]), "");
  assert.equal(h.relativeDirDisplay("~/GitHub/app", "~/GitHub/app", "…/app/packages/app/web"), "web");

  // Orphan agents without id/surfaceId have unique keys + millisecond timestamps normalize
  const ws = {
    id: "w1", title: "Work", selected: false, unread: 0,
    tabs: [],
    agents: [
      { kind: "codex", status: "working", lastActivityAt: 1700000000000 },
      { kind: "claude", status: "working", lastActivityAt: "1700000005" },
    ],
  };
  const h2 = makeHarness([ws], "w0", 1700000010);
  const m = h2.buildWorkspaceModel(ws, 0, 1700000010);
  assert.equal(m.agentSurfaces.length, 2);
  assert.notEqual(m.agentSurfaces[0].key, m.agentSurfaces[1].key);
  assert.equal(m.agentSurfaces[0].rightText, "running · 5s");
  assert.equal(m.agentSurfaces[1].rightText, "running · 10s");
}

// 9. Sibling subagent `working` NEVER erases live `needs_input`; same session moving on DOES; different CLI >90s DOES
{
  // Sibling Antigravity subagent working 30s after child-A asked a question -> Ruby `blocked` MUST win
  const wsSibling = {
    id: "w1", title: "Collab", selected: false, unread: 1,
    tabs: [{ surfaceId: "s1", title: "Deploy check", directory: "/repo" }],
    agents: [
      { id: "child-A", sessionId: "child-A", kind: "antigravity", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "child-B", sessionId: "child-B", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1030 },
    ],
  };
  const hSibling = makeHarness([wsSibling], "w0", 1035);
  assert.equal(hSibling.buildWorkspaceModel(wsSibling, 0, 1035).agentSurfaces[0].status, "blocked");

  // Same session moving from needs_input -> working >5s later -> amber `work` wins
  const wsSame = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Deploy check", directory: "/repo" }],
    agents: [
      { id: "s-1", sessionId: "s-1", kind: "antigravity", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "s-1", sessionId: "s-1", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1010 },
    ],
  };
  const hSame = makeHarness([wsSame], "w0", 1012);
  assert.equal(hSame.buildWorkspaceModel(wsSame, 0, 1012).agentSurfaces[0].status, "work");

  // Crashed older different CLI (codex) needs_input beaten by newer antigravity working >90s later
  const wsDiffCli = {
    id: "w1", title: "Collab", selected: false, unread: 0,
    tabs: [{ surfaceId: "s1", title: "Deploy check", directory: "/repo" }],
    agents: [
      { id: "c1", sessionId: "c1", kind: "codex", status: "needs_input", surfaceId: "s1", lastActivityAt: 1000 },
      { id: "a1", sessionId: "a1", kind: "antigravity", status: "working", surfaceId: "s1", lastActivityAt: 1120 },
    ],
  };
  const hDiffCli = makeHarness([wsDiffCli], "w0", 1125);
  assert.equal(hDiffCli.buildWorkspaceModel(wsDiffCli, 0, 1125).agentSurfaces[0].status, "work");
}

console.log("ALL SIDEBAR TESTS PASSED");
