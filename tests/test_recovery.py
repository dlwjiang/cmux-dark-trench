"""Shell boundary and retry tests with no connection to cmux."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sidebars/lib"))
from turn_identity import deliver


class TestRecovery(unittest.TestCase):
    def test_real_zsh_precmd_reader(self):
        # Exercise the actual reader, including zsh EOF behavior, without
        # registering interactive hooks or connecting to a real terminal.
        root = Path(os.environ.get("TRENCH_TEST_ROOT", ROOT))
        src = (root / "shell/cmux-ports-password-mode.zsh").read_text()
        func = src[src.index("  _cmux_dt_reclaim_dead_agy()"):src.index("  _cmux_dt_report_tty_and_kick()")]
        bridge = runpy.run_path(str(root / "sidebars/agy-cmux-bridge.py"))
        for phase, newline, expected in [
            ("working", False, True), ("blocked", False, True), ("idle", True, True),
            ("ended", True, False), ("ended", False, False),
        ]:
            with self.subTest(phase=phase, newline=newline), tempfile.TemporaryDirectory() as td:
                marker = Path(td) / "called"
                fake = Path(td) / "bridge"
                fake.write_text('#!/bin/sh\necho "$1" > "$MARKER"\n')
                fake.chmod(0o700)
                state = Path(td) / "state"
                self.assertTrue(bridge["write_json_atomic"](str(state), {"phase": phase}))
                if newline:
                    with state.open("a") as out:
                        out.write("\n")
                subprocess.run(["zsh", "-f", "-c", func + "\n_cmux_dt_reclaim_dead_agy"],
                               env=dict(_CMUX_DT_AGY_BRIDGE=str(fake), _CMUX_DT_AGY_STOP_FILE=str(state),
                                        MARKER=str(marker), PATH="/bin:/usr/bin", HOME=td), check=True)
                for _ in range(100 if expected else 10):
                    if marker.exists() and marker.stat().st_size:
                        break
                    time.sleep(0.01)
                self.assertEqual(marker.read_text().strip() if marker.exists() else "",
                                 "shell-reclaim" if expected else "")

    def test_turn_id_across_retries(self):
        cache, sent = {}, []

        def emit(event, conv="A", ok=True):
            def send(payload):
                sent.append(payload)
                return ok

            return deliver(["hooks", "enqueue", "antigravity", event], {"conversationId": conv},
                           "cache", "surface", lambda key: json.loads(cache.get(key, "{}")),
                           lambda key, doc: cache.update({key: json.dumps(doc)}) or True, send)

        self.assertFalse(emit("prompt-submit", ok=False))
        token = sent[-1]["turn_id"]
        emit("prompt-submit")
        emit("notification")
        self.assertFalse(emit("stop", ok=False))
        emit("prompt-submit")
        emit("stop")
        emit("stop")
        self.assertEqual({msg["turn_id"] for msg in sent}, {token})
        emit("prompt-submit")
        new = sent[-1]["turn_id"]
        self.assertNotEqual(new, token)
        emit("prompt-submit", "B")
        self.assertNotIn(sent[-1]["turn_id"], (new, token))
        emit("stop", "A")
        self.assertEqual(sent[-1]["turn_id"], new)


if __name__ == "__main__":
    unittest.main()
