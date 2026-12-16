"""Exercise actual interactive zsh resolution without starting Codex or cmux."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "shell/cmux-ports-password-mode.zsh"


class CodexLauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shell test ")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.shim = home / ".cmuxterm/cmux-cli-shims/A123-456"
        self.node = home / "nvm/bin"
        for directory, label in [(self.shim, "cmux"), (self.node, "native")]:
            directory.mkdir(parents=True)
            exe = directory / "codex"
            exe.write_text(f'#!/bin/sh\necho {label} "$@"\n')
            exe.chmod(0o700)
        self.env = dict(HOME=str(home), PATH=f"{self.node}:{self.shim}:/usr/bin:/bin",
                        CMUX_SURFACE_ID="A123-456", CMUX_WORKSPACE_ID="workspace",
                        TEST_HOOK=str(SCRIPT), TEST_NODE=str(self.node))

    def check(self, expected, before="", after="codex", interactive=True):
        cmd = before + '\nsource "$TEST_HOOK"\n' + after
        proc = subprocess.run(["/bin/zsh", "-fic" if interactive else "-fc", cmd],
                              env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), expected, proc.stderr)

    def test_nvm_shadow_and_path_change(self):
        self.check("native\ncmux resume --last\ncmux\n1", before="codex; original=$PATH", after="""
source "$TEST_HOOK"
[[ "$PATH" == "$original" ]] || exit 2
codex resume --last
path=("$TEST_NODE" $path)
for hook in $precmd_functions; do "$hook"; done
codex
print ${#${(M)precmd_functions:#_cmux_dt_prefer_codex_launcher}}
""")

    def test_opt_out_or_no_integration(self):
        self.check("native", interactive=False)
        self.check("native", before="unset CMUX_WORKSPACE_ID")
        self.check("native", before="unset CMUX_SURFACE_ID")
        self.check("native", before="export CMUX_CODEX_HOOKS_DISABLED=1")
        self.check("native", before="export CMUX_SURFACE_ID=OTHER")
        self.check("native", before='PATH="$TEST_NODE:/usr/bin:/bin"')
        self.check("native", before='chmod -x "$HOME/.cmuxterm/cmux-cli-shims/A123-456/codex"')

    def test_custom_commands(self):
        self.check("custom", before="function codex { print custom; }")
        self.check("custom", before="alias codex='print custom'", after="eval codex")


if __name__ == "__main__":
    unittest.main()
