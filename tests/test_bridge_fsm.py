#!/usr/bin/env python3
"""Exhaustive FSM model checker + end-to-end CLI tests for agy-cmux-bridge.

Proves invariants I1–I5 across every reachable state in the finite abstract
state space of `sidebars/lib/bridge_fsm.py`, plus end-to-end subprocess tests
against `sidebars/agy-cmux-bridge.py` with a mock `cmux` binary.
"""

from __future__ import annotations

from collections import deque
import json
import os
import random
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIDEBARS_DIR = os.path.join(REPO_ROOT, "sidebars")
LIB_DIR = os.path.join(SIDEBARS_DIR, "lib")
BRIDGE_PATH = os.path.join(SIDEBARS_DIR, "agy-cmux-bridge.py")

if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

from bridge_fsm import (  # noqa: E402
    STOP_CONTINUE_REASONS,
    ExternalContext,
    SurfaceState,
    displayed_swarm_count,
    is_subagent_payload,
    remove_pending_asks_for_conv,
    step,
)

NOW = 1_700_000_000.0


def canonical_key(s: SurfaceState) -> tuple:
    asks_sig = tuple(sorted(
        (k, v.get("convId", ""), v.get("rootConvId", ""))
        for k, v in s.pending_asks.items()
    ))
    workers_sig = tuple(sorted(s.active_workers.keys()))
    return (s.phase, s.conv_id, asks_sig, s.unread, workers_sig, s.swarm_active, s.last_event == "Stop")


def all_abstract_events() -> list[tuple[str, dict]]:
    return [
        # Root lifecycle
        ("session-start", {"conversationId": "rootA", "cwd": "/repo"}),
        ("session-start", {"conversationId": "rootB", "cwd": "/repo"}),
        ("pre-invocation", {"conversationId": "rootA", "cwd": "/repo", "invocationNum": 0, "lastUserInput": "fix sidebar bug"}),
        ("pre-invocation", {"conversationId": "rootA", "cwd": "/repo", "invocationNum": 1, "lastUserInput": "fix sidebar bug"}),
        ("pre-invocation", {"conversationId": "rootB", "cwd": "/repo", "invocationNum": 0, "lastUserInput": "new task"}),
        ("notification", {"conversationId": "rootA", "cwd": "/repo", "notificationType": "idle_prompt"}),
        ("notification", {"conversationId": "rootA", "cwd": "/repo", "notificationType": "permission_prompt"}),
        # Root & child ask_question
        ("pre-ask", {"conversationId": "rootA", "rootConversationId": "rootA", "toolCall": {"id": "ask-root", "args": {"questions": [{"question": "Q1"}]}}}),
        ("pre-ask", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA", "toolCall": {"id": "ask-child", "args": {"questions": [{"question": "Q2"}]}}}),
        ("post-ask", {"conversationId": "rootA", "rootConversationId": "rootA", "toolCall": {"id": "ask-root"}}),
        ("post-ask", {"conversationId": "rootA", "rootConversationId": "rootA", "toolCall": {"id": "ask-root"}, "error": "cancelled"}),
        ("post-ask", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA", "toolCall": {"id": "ask-child"}}),
        # Stops (intermediate yield vs SwarmWait vs genuine idle vs terminal error)
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": False, "terminationReason": "EARLY_CONTINUE"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": False, "terminationReason": "TERMINAL_CUSTOM_HOOK"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": False, "terminationReason": "TERMINAL_CUSTOM_HOOK", "error": "hook failed"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": False, "terminationReason": "USER_CANCELED"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "fullyIdle": True, "terminationReason": "TERMINAL_CUSTOM_HOOK"}),
        ("stop", {"conversationId": "rootA", "cwd": "/repo", "terminationReason": "NO_TOOL_CALL"}),
        # SessionEnd (active and stale) & zsh precmd shell-reclaim
        ("session-end", {"conversationId": "rootA", "cwd": "/repo"}),
        ("session-end", {"conversationId": "rootB", "cwd": "/repo"}),
        ("shell-reclaim", {"cwd": "/repo"}),
        # Subagent non-ask events (root phase/unread isolated; worker count tracked only while working/blocked)
        ("session-start", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA"}),
        ("pre-invocation", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA", "lastUserInput": "subagent prompt"}),
        ("pre-invocation", {"conversationId": "child2", "parentConversationId": "rootA", "rootConversationId": "rootA", "lastUserInput": "swarm worker 2"}),
        ("notification", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA"}),
        ("stop", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA", "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}),
        ("stop", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA", "fullyIdle": True, "terminationReason": "TERMINAL_CUSTOM_HOOK"}),
        ("stop", {"conversationId": "child2", "parentConversationId": "rootA", "rootConversationId": "rootA", "fullyIdle": True, "terminationReason": "TERMINAL_CUSTOM_HOOK"}),
        ("session-end", {"conversationId": "child1", "parentConversationId": "rootA", "rootConversationId": "rootA"}),
    ]


def all_external_contexts() -> list[ExternalContext]:
    return [
        ExternalContext(now=NOW, cwd="/repo", has_statusline_confirm=False, statusline_confirm_applied=False, needs_pid_heal=False, owner_agy_alive=False),
        ExternalContext(now=NOW, cwd="/repo", has_statusline_confirm=True, statusline_confirm_applied=False, needs_pid_heal=False, owner_agy_alive=False),
        ExternalContext(now=NOW, cwd="/repo", has_statusline_confirm=True, statusline_confirm_applied=True, needs_pid_heal=False, owner_agy_alive=False),
        ExternalContext(now=NOW, cwd="/repo", has_statusline_confirm=False, statusline_confirm_applied=False, needs_pid_heal=True, owner_agy_alive=False),
        ExternalContext(now=NOW, cwd="/repo", has_statusline_confirm=False, statusline_confirm_applied=False, needs_pid_heal=False, owner_agy_alive=True),
    ]


def assert_transition_invariants(
    prev: SurfaceState,
    mode: str,
    payload: dict,
    ext: ExternalContext,
) -> SurfaceState:
    res = step(prev, mode, payload, ext)
    nxt = res.state
    kinds = [a.kind for a in res.actions]
    sub = is_subagent_payload(payload)
    conv_id = str(payload.get("conversationId") or "").strip()

    # I1: Intermediate yield Stop (fullyIdle=False + continuation reason + no error)
    # NEVER emits cmux_stop and NEVER raises unread from False -> True.
    if (
        mode == "stop"
        and not sub
        and payload.get("fullyIdle") is False
        and not payload.get("error")
        and str(payload.get("terminationReason") or "") in STOP_CONTINUE_REASONS
    ):
        assert "cmux_stop" not in kinds, f"I1 violated: emitted cmux_stop on fullyIdle=False: {prev} -> {res}"
        if not prev.unread and not prev.pending_asks and not ext.has_statusline_confirm:
            assert nxt.unread is False, f"I1 violated: raised unread on fullyIdle=False: {prev} -> {res}"

    # I2: Subagent isolation for all non-ask hooks.
    # Never mutates root phase/conv_id/pending_asks/unread and never emits cmux
    # lifecycle actions; outside working/blocked, strictly pure no-op.
    if sub and mode not in ("pre-ask", "post-ask"):
        assert nxt.phase == prev.phase, f"I2 violated: subagent mutated phase on {mode}: {prev} -> {nxt}"
        assert nxt.conv_id == prev.conv_id, f"I2 violated: subagent mutated conv_id on {mode}: {prev} -> {nxt}"
        assert nxt.pending_asks == prev.pending_asks, f"I2 violated: subagent mutated asks on {mode}: {prev} -> {nxt}"
        assert nxt.unread == prev.unread, f"I2 violated: subagent mutated unread on {mode}: {prev} -> {nxt}"
        for k in kinds:
            assert k == "sync_swarm_title", f"I2 violated: subagent emitted non-badge action {k} on {mode}"
        if prev.phase not in ("working", "blocked"):
            assert nxt == prev, f"I2 violated: subagent mutated non-active state on {mode}: {prev} -> {nxt}"
            assert kinds == [], f"I2 violated: subagent emitted actions on non-active state: {kinds}"
            assert res.persist is False, f"I2 violated: subagent requested persist on non-active state"

    root = payload.get("rootConversationId") or conv_id
    switched = bool(root and prev.conv_id and root != prev.conv_id)
    if (mode in ("pre-ask", "post-ask") or (mode in ("notification", "stop") and not sub)) and (
        switched or prev.phase == "ended" or
        (mode == "post-ask" and prev.last_event == "Stop" and not prev.pending_asks)
    ):
        assert nxt == prev and not kinds and not res.persist, f"Stale {mode} changed {prev}"
        return nxt

    # I3: Ruby protection whenever child/remaining asks OR statusline confirm active.
    if not sub and mode in ("pre-invocation", "stop"):
        rem_asks, _ = remove_pending_asks_for_conv(prev.pending_asks, conv_id)
        if mode == "pre-invocation" and switched:
            assert not nxt.pending_asks, "Previous conversation leaked pending asks"
            rem_asks = {}
        if rem_asks or ext.has_statusline_confirm:
            assert "cmux_stop" not in kinds, f"I3 violated: emitted cmux_stop while Ruby active: {prev}, {mode}, {ext} -> {kinds}"
            assert "cmux_prompt_submit" not in kinds, f"I3 violated: emitted cmux_prompt_submit while Ruby active: {prev}, {mode}, {ext} -> {kinds}"
            assert "mark_surface_read" not in kinds, f"I3 violated: cleared unread while Ruby active: {prev}, {mode}, {ext} -> {kinds}"
            assert nxt.phase == "blocked", f"I3 violated: dropped blocked phase while Ruby active: {prev}, {mode}, {ext} -> {nxt}"

    # I4: Working implies clean unread for all root/ask working-entry transitions.
    if (not sub or mode == "post-ask") and mode in ("pre-invocation", "post-ask", "stop") and nxt.phase == "working":
        assert nxt.unread is False, f"I4 violated: working state has unread=True: {prev}, {mode} -> {nxt}"

    # I5: Stale SessionEnd isolation.
    if mode == "session-end" and not sub and conv_id and prev.conv_id and conv_id != prev.conv_id:
        assert nxt == prev, f"I5 violated: stale SessionEnd mutated state: {prev} -> {nxt}"
        assert kinds == [], f"I5 violated: stale SessionEnd emitted actions: {kinds}"

    # I8: ShellReclaim safety (never kills live agy) & completeness (reclaims every dead active/idle phase).
    if mode == "shell-reclaim" and not sub:
        if ext.owner_agy_alive or prev.phase in ("none", "ended"):
            assert nxt == prev, f"I8 violated: shell-reclaim mutated live/noop state: {prev} -> {nxt}"
            assert kinds == [], f"I8 violated: shell-reclaim emitted actions on live/noop: {kinds}"
            assert res.persist is False, "I8 violated: shell-reclaim requested persist on live/noop"
        else:
            assert nxt.phase == "ended", f"I8 violated: shell-reclaim did not end surface: {prev} -> {nxt}"
            assert nxt.unread is False, f"I8 violated: shell-reclaim left unread=True: {nxt}"
            assert nxt.pending_asks == {}, f"I8 violated: shell-reclaim left pending_asks: {nxt}"
            assert nxt.active_workers == {} and nxt.swarm_active is False, f"I8 violated: shell-reclaim left workers: {nxt}"
            assert "cmux_session_end" in kinds, f"I8 violated: missing cmux_session_end: {kinds}"
            assert "clear_tab_title" in kinds, f"I8 violated: missing clear_tab_title: {kinds}"
            if prev.unread or prev.phase == "blocked":
                assert "mark_surface_read" in kinds, f"I8 violated: missing mark_surface_read: {kinds}"

    return nxt


class TestBridgeFSMExhaustive(unittest.TestCase):
    def test_handoff_and_late_events(self):
        prev = SurfaceState()
        def apply(mode, conv, **extra):
            nonlocal prev
            res = step(prev, mode, {"conversationId": conv, **extra}, ExternalContext(now=NOW))
            prev = SurfaceState.from_dict(res.state.to_dict(res.state_extra), NOW)
            return res

        apply("pre-invocation", "A")
        apply("pre-ask", "child", parentConversationId="A", toolCall={"id": "qa"})
        self.assertEqual((prev.phase, prev.conv_id), ("blocked", "A"))
        apply("pre-invocation", "B")
        self.assertEqual((prev.phase, prev.conv_id), ("working", "B"))
        for mode in ("stop", "post-ask", "pre-ask", "notification", "session-end"):
            self.assertFalse(apply(mode, "A", toolCall={"id": "qa"}).actions)
            self.assertEqual((prev.phase, prev.conv_id), ("working", "B"))

        apply("pre-ask", "B", toolCall={"id": "qb"})
        apply("post-ask", "B", toolCall={"id": "qb"})
        apply("stop", "B", fullyIdle=True)
        self.assertFalse(apply("post-ask", "B", toolCall={"id": "qb"}).actions)
        self.assertEqual(prev.phase, "idle")

    def test_exhaustive_bfs_all_reachable_states_and_invariants(self) -> None:
        initial = SurfaceState()
        visited = {canonical_key(initial)}
        queue = deque([initial])
        events = all_abstract_events()
        exts = all_external_contexts()
        edges_checked = 0

        while queue:
            cur = queue.popleft()
            for mode, payload in events:
                for ext in exts:
                    nxt = assert_transition_invariants(cur, mode, payload, ext)
                    edges_checked += 1
                    key = canonical_key(nxt)
                    if key not in visited:
                        visited.add(key)
                        queue.append(nxt)

        # Sanity: model checker actually explored a rich state graph.
        self.assertGreaterEqual(len(visited), 20)
        self.assertGreaterEqual(edges_checked, 1500)

    def test_randomized_multi_surface_collab_simulation(self) -> None:
        """Simulate Collab (2 active panes + 1 14h idle pane) over 5,000 random steps."""
        rng = random.Random(42)
        surfaces = {
            "upper1": SurfaceState(phase="working", conv_id="c1", unread=False),
            "upper2": SurfaceState(phase="working", conv_id="c2", unread=False),
            "idle14h": SurfaceState(phase="idle", conv_id="c_old", unread=False),
        }
        cmux_unread = {"upper1": False, "upper2": False, "idle14h": False}

        for i in range(5000):
            s_id = rng.choice(["upper1", "upper2"])
            conv = "c1" if s_id == "upper1" else "c2"
            kind = rng.choice([
                "yield_stop",
                "subagent_stop",
                "pre_inv",
                "pre_ask",
                "post_ask",
                "real_stop",
            ])
            ext = ExternalContext(now=NOW + i, cwd="/Collab")
            if kind == "yield_stop":
                res = step(surfaces[s_id], "stop", {"conversationId": conv, "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}, ext)
            elif kind == "subagent_stop":
                res = step(surfaces[s_id], "stop", {"conversationId": f"{conv}-sub", "parentConversationId": conv, "rootConversationId": conv, "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}, ext)
            elif kind == "pre_inv":
                res = step(surfaces[s_id], "pre-invocation", {"conversationId": conv, "invocationNum": i % 4}, ext)
            elif kind == "pre_ask":
                res = step(surfaces[s_id], "pre-ask", {"conversationId": conv, "rootConversationId": conv, "toolCall": {"id": f"ask-{s_id}"}}, ext)
            elif kind == "post_ask":
                res = step(surfaces[s_id], "post-ask", {"conversationId": conv, "rootConversationId": conv, "toolCall": {"id": f"ask-{s_id}"}}, ext)
            else:
                res = step(surfaces[s_id], "stop", {"conversationId": conv, "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}, ext)

            surfaces[s_id] = res.state
            for act in res.actions:
                if act.kind in ("cmux_stop", "cmux_notification"):
                    cmux_unread[s_id] = True
                elif act.kind == "mark_surface_read":
                    cmux_unread[s_id] = False

            # Simulate user clicking a surface when it genuinely stops.
            if kind == "real_stop":
                cmux_unread[s_id] = False
                surfaces[s_id] = SurfaceState(
                    phase=surfaces[s_id].phase,
                    conv_id=surfaces[s_id].conv_id,
                    pending_asks=surfaces[s_id].pending_asks,
                    last_event=surfaces[s_id].last_event,
                    ts=surfaces[s_id].ts,
                    unread=False,
                )

            # Invariant: idle14h is NEVER touched, and yield_stop / subagent_stop
            # NEVER create unread on upper1/upper2 when they were working.
            self.assertFalse(cmux_unread["idle14h"])
            if kind in ("yield_stop", "subagent_stop") and surfaces[s_id].phase == "working":
                self.assertFalse(cmux_unread[s_id], f"Ghost unread after {kind} on {s_id} at step {i}")


class TestBridgeCLIEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache_dir = os.path.join(self.tmpdir.name, "cache")
        self.cmux_log = os.path.join(self.tmpdir.name, "cmux-calls.jsonl")
        self.sock_path = os.path.join(self.tmpdir.name, "cmux.sock")
        with open(self.sock_path, "w", encoding="utf-8") as f:
            f.write("")

        self.fake_cmux = os.path.join(self.tmpdir.name, "fake-cmux")
        with open(self.fake_cmux, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "if 'list-panels' in sys.argv:\n"
                "  print(json.dumps({'surfaces': [{'id': os.environ['CMUX_SURFACE_ID'].lower(),\n"
                "                                  'title': os.getenv('MOCK_TITLE', '')}]}))\n"
                "rec = {\n"
                "  'args': sys.argv[1:],\n"
                "  'stdin': sys.stdin.read(),\n"
                "  'hooks_disabled_env': os.environ.get('CMUX_ANTIGRAVITY_HOOKS_DISABLED'),\n"
                "  'agy_pid_env': os.environ.get('CMUX_ANTIGRAVITY_PID'),\n"
                "}\n"
                f"with open({self.cmux_log!r}, 'a', encoding='utf-8') as out:\n"
                "  out.write(json.dumps(rec) + '\\n')\n"
            )
        os.chmod(self.fake_cmux, os.stat(self.fake_cmux).st_mode | stat.S_IEXEC)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def run_bridge(self, mode: str, payload: dict, extra_env: dict | None = None) -> tuple[subprocess.CompletedProcess, list[dict]]:
        if os.path.exists(self.cmux_log):
            os.unlink(self.cmux_log)
        env = os.environ.copy()
        env.update({
            "HOME": self.tmpdir.name,
            "CMUX_SURFACE_ID": "9C2B7DDD-F5C8-4A43-977E-6C76DD73EAC2",
            "CMUX_WORKSPACE_ID": "WS-COLLAB-1111",
            "CMUX_SOCKET_PATH": self.sock_path,
            "CMUX_BUNDLED_CLI_PATH": self.fake_cmux,
            "AGY_CMUX_BRIDGE_CACHE_DIR": self.cache_dir,
            "AGY_CMUX_HOOK_SESSIONS_PATH": os.path.join(self.tmpdir.name, "sessions.json"),
            "CMUX_ANTIGRAVITY_HOOKS_DISABLED": "1",
        })
        env.pop("AGY_CMUX_BRIDGE_DISABLED", None)
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, BRIDGE_PATH, mode],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        calls = []
        if os.path.exists(self.cmux_log):
            with open(self.cmux_log, "r", encoding="utf-8") as f:
                calls = [json.loads(line) for line in f if line.strip()]
        return proc, calls

    def test_topic_replaces_prompt_and_tracks_native_title_changes(self):
        root = {"conversationId": "c1", "lastUserInput": "ok let's do the diagnostic"}
        _, calls = self.run_bridge("pre-invocation", root)
        self.assertEqual(calls[-1]["args"][-1], root["lastUserInput"])

        directory = os.path.join(self.tmpdir.name, ".gemini", "antigravity-cli")
        os.makedirs(directory)
        db = sqlite3.connect(os.path.join(directory, "conversation_summaries.db"))
        self.addCleanup(db.close)
        db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT)")
        db.executemany("INSERT INTO conversation_summaries VALUES (?, ?)", [
            ("child", "Worker task"), ("c1", "Bilingual TTS\nFlashcard Model"),
        ])
        db.commit()

        _, calls = self.run_bridge("pre-invocation", {**root, "invocationNum": 3})
        self.assertEqual(len(calls), 1)
        _, calls = self.run_bridge("stop", {"conversationId": "child", "parentConversationId": "c1"})
        self.assertEqual(calls, [])
        _, calls = self.run_bridge("stop", {**root, "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"})
        self.assertEqual(calls, [])
        _, calls = self.run_bridge("stop", root, {"MOCK_TITLE": root["lastUserInput"]})
        self.assertIn("stop", calls[0]["args"])
        self.assertIn("rename-tab", calls[-1]["args"])
        topic = "Bilingual TTS Flashcard Model"
        self.assertEqual(calls[-1]["args"][-1], topic)

        followup = {"conversationId": "c1", "lastUserInput": "go ahead", "invocationNum": 0}
        _, calls = self.run_bridge("pre-invocation", followup)
        self.assertFalse(any("rename-tab" in c["args"] or "list-panels" in c["args"] for c in calls))
        db.execute("UPDATE conversation_summaries SET title = 'Speech Timing' WHERE conversation_id = 'c1'")
        db.commit()
        _, calls = self.run_bridge("stop", root, {"MOCK_TITLE": "My custom title"})
        self.assertFalse(any("rename-tab" in c["args"] for c in calls))
        _, calls = self.run_bridge("pre-invocation", followup, {"MOCK_TITLE": topic})
        self.assertEqual(calls[-1]["args"][-1], "Speech Timing")

        db.execute("DROP TABLE conversation_summaries")
        db.commit()
        _, calls = self.run_bridge("stop", root)
        self.assertEqual(len(calls), 1)
        self.assertIn("stop", calls[0]["args"])

    def test_single_writer_stop_suppression_and_env_stripping(self) -> None:
        # 1. PreInvocation forwards prompt-submit with CMUX_ANTIGRAVITY_HOOKS_DISABLED stripped
        proc, calls = self.run_bridge("pre-invocation", {
            "conversationId": "conv-1",
            "cwd": "/repo",
            "invocationNum": 0,
            "lastUserInput": "diagnose blue done badge",
        })
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "{}")
        self.assertEqual(len(calls), 2, f"unexpected calls={calls} stderr={proc.stderr!r}")
        self.assertIn("prompt-submit", calls[0]["args"])
        self.assertIsNone(calls[0]["hooks_disabled_env"])
        self.assertIn("rename-tab", calls[1]["args"])

        # 2. Stop with fullyIdle=False emits ZERO cmux calls!
        proc, calls = self.run_bridge("stop", {
            "conversationId": "conv-1",
            "cwd": "/repo",
            "fullyIdle": False,
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(calls, [])

        # 3. Genuine Stop (fullyIdle=True) emits exactly ONE cmux stop!
        proc, calls = self.run_bridge("stop", {
            "conversationId": "conv-1",
            "cwd": "/repo",
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("stop", calls[0]["args"])
        self.assertIsNone(calls[0]["hooks_disabled_env"])

        # 4. Trace log recorded all 3 transitions
        trace_path = os.path.join(self.cache_dir, "trace.jsonl")
        self.assertTrue(os.path.exists(trace_path))
        with open(trace_path, "r", encoding="utf-8") as f:
            lines = [json.loads(l) for l in f if l.strip()]
        self.assertEqual([l["note"] for l in lines], [
            "pre-invocation-working",
            "stop-suppressed-fully-idle-false",
            "stop-forwarded-idle",
        ])

    def test_bridge_opt_out_flag(self) -> None:
        proc, calls = self.run_bridge(
            "pre-ask",
            {"conversationId": "conv-1", "toolCall": {"id": "tc-1"}},
            extra_env={"AGY_CMUX_BRIDGE_DISABLED": "1"},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout), {"decision": "allow"})
        self.assertEqual(calls, [])

    def test_swarm_wait_and_worker_count_lifecycle(self) -> None:
        # 1. Root starts working with clean base title
        proc, calls = self.run_bridge("pre-invocation", {
            "conversationId": "coord-1",
            "cwd": "/repo",
            "invocationNum": 0,
            "lastUserInput": "on the deck complete page",
        })
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(calls), 2)
        self.assertIn("--title", calls[1]["args"])
        self.assertIn("on the deck complete page", calls[1]["args"])

        # 2. First subagent alone does not trigger swarm title yet
        _, calls = self.run_bridge("pre-invocation", {
            "conversationId": "w1",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "cwd": "/repo",
            "lastUserInput": "worker 1 brief",
        })
        self.assertEqual(calls, [])

        # 3. Second & third workers trigger swarm×2 -> swarm×3 tab title prefix
        _, calls = self.run_bridge("pre-invocation", {
            "conversationId": "w2",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "cwd": "/repo",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("rename-tab", calls[0]["args"])
        self.assertIn("⚡2 · on the deck complete page", calls[0]["args"])

        _, calls = self.run_bridge("pre-invocation", {
            "conversationId": "w3",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "cwd": "/repo",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("⚡3 · on the deck complete page", calls[0]["args"])

        # 4. Repeated worker turns & mid-turn yields emit ZERO cmux calls
        _, calls = self.run_bridge("pre-invocation", {
            "conversationId": "w2",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "cwd": "/repo",
        })
        self.assertEqual(calls, [])
        _, calls = self.run_bridge("stop", {
            "conversationId": "w2",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "fullyIdle": False,
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertEqual(calls, [])

        # 5. Coordinator calls SwarmWait -> Stop(fullyIdle=False, TERMINAL_CUSTOM_HOOK)
        # MUST be suppressed completely (zero cmux_stop, zero blue badge!)
        _, calls = self.run_bridge("stop", {
            "conversationId": "coord-1",
            "cwd": "/repo",
            "fullyIdle": False,
            "terminationReason": "TERMINAL_CUSTOM_HOOK",
        })
        self.assertEqual(calls, [])

        # 6. Workers wind down 3 -> 2 -> 1 -> 0 cleanly restoring base title
        _, calls = self.run_bridge("stop", {
            "conversationId": "w3",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "fullyIdle": True,
            "terminationReason": "TERMINAL_CUSTOM_HOOK",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("⚡2 · on the deck complete page", calls[0]["args"])

        _, calls = self.run_bridge("stop", {
            "conversationId": "w2",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "fullyIdle": True,
            "terminationReason": "TERMINAL_CUSTOM_HOOK",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("⚡1 · on the deck complete page", calls[0]["args"])

        _, calls = self.run_bridge("stop", {
            "conversationId": "w1",
            "parentConversationId": "coord-1",
            "rootConversationId": "coord-1",
            "fullyIdle": True,
            "terminationReason": "TERMINAL_CUSTOM_HOOK",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("on the deck complete page", calls[0]["args"])
        self.assertNotIn("⚡", calls[0]["args"][-1])

        # 7. Coordinator genuine idle Stop forwards cmux stop once
        _, calls = self.run_bridge("stop", {
            "conversationId": "coord-1",
            "cwd": "/repo",
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
        })
        self.assertEqual(len(calls), 1)
        self.assertIn("stop", calls[0]["args"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
