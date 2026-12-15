# Reliability trial for cmux 0.65.2

**Decision on December 15, 2026** — Test the sidebar and zsh reader changes first in one isolated workspace. Hold the Antigravity bridge update for existing sessions. The normal installer copies the bridge too, so running it from this working tree would deploy more than the recommended first stage.

The baseline was commit `c8d2d61`. Its sidebar, bridge, state machine, statusline and zsh hook matched the installed copies byte for byte. The candidate is in the working tree. The tests used temporary homes and did not change the installed copies.

## Evidence

| Check | Baseline | Candidate |
| --- | ---: | ---: |
| Sidebar triples whose status, label or age changed with input order | 73 / 1,944 | 0 / 1,944 |
| Missing or misdirected approvals in three ambiguous pane layouts | 3 / 3 | 0 / 3 |
| zsh recovery reader cases passed | 3 / 5 | 5 / 5 |
| Installed CLI consumer stress cases passed | 1 / 16 | 12 / 16 |
| Peak prompt depth in the 65-invocation case | 65 | 1 |
| Outstanding depth after its final stop | 64 | 0 |

Each triple was tested in six orders. Consistency does not establish which agent the user intended. The candidate keeps ambiguous approvals visible, labels them unlinked and allows a workspace jump only. A unique full-directory and CLI match can still be wrong. The existing 60-second bare-shell rule remains for panes without an unread flag.

The CLI test used the real installed hook consumer and a local Unix socket fixture that acknowledged GUI requests. It replaced asynchronous enqueue with direct delivery. The fixture checks the stored lifecycle, settlement flag and depth. It cannot verify the actual sidebar, notifications, or scheduling of the app's queue. These deliberately difficult cases are not an estimate of field reliability.

## Why turn identity mattered

The [cmux consumer at the installed revision](https://github.com/manaflow-ai/cmux/blob/12023d89f/CLI/cmux.swift#L1209-L1258) increments depth on anonymous submissions. It recognizes a repeated active turn ID. A [stop](https://github.com/manaflow-ai/cmux/blob/12023d89f/CLI/cmux.swift#L1294-L1308) normally consumes one level. Antigravity can issue many model invocations during one user turn.

The candidate shares a generated ID between the bridge and statusline until a stop or end is accepted. Repeated submissions can repair a dropped first message. An enqueue acknowledgement cannot prove the app processed the message. A delayed stop for the same conversation without an original turn ID can still be ambiguous.

| CLI scenario | Baseline | Candidate |
| --- | --- | --- |
| One invocation | Pass | Pass |
| Four invocations, background yield, two turns, statusline resume, 11 invocations, 65 invocations, dropped first submission, duplicate stop (8 cases) | Fail | Pass |
| Question under default runner ancestry | Fail | Fail |
| Mixed anonymous and tagged submissions | Fail | Fail |
| Existing anonymous depth under default and foreground settings (2 cases) | Fail | Fail |
| Foreground question, repeated submissions, synthetic offline depth reset (3 cases) | Fail | Pass |

The runner had two Codex ancestors. A question stayed at `needsInput` after an answer and a stop. The foreground control disabled subagent suppression only inside the fixture. The candidate passed that control. Global suppression settings should stay unchanged. The offline reset case changed a synthetic record in an empty temporary home. It provides no assurance that clearing live records is safe. A simulated session restart also failed to clear an existing backlog.

## Local observations and replay

A read-only snapshot matched statusline owner PIDs to 17 foreground Antigravity processes. Sixteen reported idle and one working. Foreground ownership provides evidence of presence but cannot classify a turn reliably. Ten agent kinds including a custom harness passed the synthetic structured status cases. A tool without structured data still appears as a shell.

The initial seven-surface sample contained six sessions where the statusline and bridge said idle while the cmux store said running or waiting for input. Their prompt depths ranged from 47 to 3,546. These are stored records. The rendered badges were not measured.

A later redacted sample contained 1,386 events across nine surfaces, 1,006 root prompt submissions and 64 forwarded stops. Both reducers matched the recorded phase, unread flag, worker count and swarm count at every step. A simplified depth model starting from empty stores reached zero on 0 of 64 stops for the baseline and 64 of 64 for the candidate. Two sequences started mid-turn. The other 62 gave the same contrast. A subsequent 24 events introduced no state mismatch or new completed turns.

The model assumes ordered, successful delivery from one writer and reconstructs root identity from abbreviated trace IDs. The trace contained no approvals. In 322 events the environment flag for disabling raw hooks was absent or off. This does not prove duplicate delivery. Mixed writers failed the isolated CLI test. No raw traces, prompts or session IDs are included in the repository.

## Reproduction

Run the normal README tests, plus the following from the candidate working tree on macOS with cmux 0.65.2 installed.

```sh
baseline=$(mktemp -d)
git archive c8d2d61 | tar -x -C "$baseline"
node tests/verify_sidebar.mjs "$baseline/sidebars/flight-strips.js"
node tests/verify_sidebar.mjs
TRENCH_TEST_ROOT="$baseline" python3 tests/test_recovery.py
python3 tests/test_recovery.py
python3 tests/probe_cmux.py --root "$baseline" --report-only
python3 tests/probe_cmux.py --report-only
python3 tests/replay_bridge.py --root "$baseline" ~/.cache/cmux-agy/trace.jsonl.1 ~/.cache/cmux-agy/trace.jsonl
python3 tests/replay_bridge.py ~/.cache/cmux-agy/trace.jsonl.1 ~/.cache/cmux-agy/trace.jsonl
```

The baseline is expected to fail the new assertions. Run each comparison independently. Omitting `--report-only` makes the CLI probe a strict release check which currently fails. The trace files rotate and results depend on the local workload. Replay rejects unsupported events when the redacted trace lacks enough payload information.

## Before wider rollout

1. In a separate test profile, check two identical CLI panes in one directory. Reorder them during a pending question and verify the target or the unlinked indicator. Verify the shell reclaims a crashed agent and leaves a live background job alone.
2. Require an isolated fresh Antigravity session with a single hook source. Check a long tool loop, an answered question, a background yield and an interrupted turn against actual badges and stored state.
3. Resolve the mixed-source and nested cases and test recovery on a disposable copy of legacy state before touching existing sessions. Keep the original installation available for rollback.
