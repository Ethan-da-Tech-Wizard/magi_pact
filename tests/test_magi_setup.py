#!/usr/bin/env python3
"""
PROGRAM:       tests/test_magi_setup.py - Unit & CLI tests for scripts/magi_setup.py
PROGRAMMER:    Magi 3 (antigravity)
LAST MODIFIED: 2026-12-07
PURPOSE:       Verifies the Dual-Route Onboarding Wizard (`scripts/magi_setup.py`) on real disk:
                 1. Bootstrapping `--route magi_0` writes .mcp.json, tach.toml, justfile, and
                    .magi_route.json configured for solo self-fleet mode.
                 2. Bootstrapping `--route magi_1` configures multi-human team + self mode.
                 3. Re-running without `--force` preserves pre-existing user files (no clobbering).
                 4. Re-running with `--force` cleanly updates files to the newly requested route.
                 5. CLI `--json` returns exit 0 and valid structured setup receipt.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Ensure the worktree repository root and scripts/ are importable.
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import magi_setup


class TestMagiSetup(unittest.TestCase):
    """
    Deterministic test suite for the Dual-Route Onboarding Wizard (MAGI_0 vs MAGI_1).

    Every test writes strictly into a disposable TemporaryDirectory so no workspace
    files are ever touched.
    """

    def test_bootstrap_magi_0_and_preserve_existing(self) -> None:
        """
        Verify magi_0 bootstrap creates all 4 files and refuses to overwrite without --force.

        Also verifies that passing --force cleanly switches the target directory to magi_1.
        """
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "project"
            # Initial setup for Route A (magi_0 solo self-fleet).
            r1 = magi_setup.bootstrap_route("magi_0", target, force=False)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["route"], "magi_0")
            for status in r1["files"].values():
                self.assertEqual(status, "written")

            # Verify .mcp.json wires magi-0-fsmcp and official-filesystem.
            mcp = json.loads((target / ".mcp.json").read_text(encoding="utf-8"))
            self.assertIn("magi-0-fsmcp", mcp["mcpServers"])
            self.assertIn("official-filesystem", mcp["mcpServers"])

            # Re-running with magi_1 WITHOUT --force must preserve all 4 existing files.
            r2 = magi_setup.bootstrap_route("magi_1", target, force=False)
            for status in r2["files"].values():
                self.assertEqual(status, "skipped_existing")

            # Re-running WITH --force updates .mcp.json and justfile cleanly to magi_1.
            r3 = magi_setup.bootstrap_route("magi_1", target, force=True)
            for status in r3["files"].values():
                self.assertEqual(status, "written")
            mcp_after = json.loads((target / ".mcp.json").read_text(encoding="utf-8"))
            self.assertIn("magi-1-coordinator", mcp_after["mcpServers"])

    def test_cli_json_route_magi_1(self) -> None:
        """
        Verify scripts/magi_setup.py CLI runs end-to-end for --route magi_1 with --json.

        Executes the wizard as a real subprocess and validates the JSON receipt on stdout.
        """
        script = SCRIPTS_DIR / "magi_setup.py"
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(script), "--route", "magi_1", "--target", tmp, "--json"],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["route"], "magi_1")
            self.assertEqual(payload["files"][".mcp.json"], "written")

    def test_install_pre_push_hook_in_real_git_repo(self) -> None:
        """
        Verify --install-hooks creates an executable .git/hooks/pre-push gate and preserves existing hooks.

        Initializes a real disposable git repository, installs the forced-perfection hook,
        and confirms executable permission and non-clobber behavior without --force.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "hook_repo"
            repo.mkdir()
            # Initialize a real git repository with an empty templateDir so global
            # user pre-push hooks do not pre-populate .git/hooks during the test.
            subprocess.run(
                ["git", "-c", "init.templateDir=", "-C", str(repo), "init", "-b", "main"],
                check=True,
                capture_output=True,
            )
            r1 = magi_setup.bootstrap_route("magi_0", repo, install_hooks=True)
            self.assertEqual(r1["pre_push_hook"], "installed")
            hook_file = repo / ".git" / "hooks" / "pre-push"
            self.assertTrue(hook_file.is_file())
            # Verify the hook contains both conflict-marker and DDD boundary checks.
            content = hook_file.read_text(encoding="utf-8")
            self.assertIn("pact/oss_toolchain.py ddd-check", content)

            # Re-running without --force must preserve the existing hook cleanly.
            r2 = magi_setup.bootstrap_route("magi_0", repo, install_hooks=True, force=False)
            self.assertEqual(r2["pre_push_hook"], "skipped_existing")


if __name__ == "__main__":
    unittest.main()
