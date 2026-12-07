#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - DECLARATIVE SANDBOXED SCRIPT RUNNER TEST SUITE
# ==============================================================================
# PROGRAM:       magi_0/tests/test_script_runner.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying magi_0/script_runner.py:
#                manifest scaffolding and validation, raw shell string rejection,
#                argument allowlist enforcement, comms/STOP emergency latch on
#                mutating recipes, OSS tool detection, bwrap sandbox execution
#                and fallback/fail-closed behavior, bounded receipts, and CLI.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 0  Initial unit tests for script_runner.py.
# ==============================================================================

"""Deterministic unit tests for the MAGI_0 declarative sandboxed script runner."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

# Ensure magi_0 root is importable regardless of test runner working directory.
MAGI0_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI0_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI0_ROOT))

import script_runner  # noqa: E402


def _run_cli(argv: List[str]) -> Tuple[int, str, str]:
    """Invoke script_runner.main() while capturing stdout and stderr.

    Args:
        argv: CLI argument list.

    Returns:
        Tuple[int, str, str]: ``(exit_code, stdout, stderr)``.
    """
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        rc = script_runner.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class TestScriptRunner(unittest.TestCase):
    """Unit tests covering script_runner manifest validation, security, bwrap, and CLI."""

    def setUp(self) -> None:
        """Create an isolated temporary repository directory for each test."""
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)

    def tearDown(self) -> None:
        """Remove temporary test directory."""
        self.tmp.cleanup()

    def test_init_and_load_starter_manifest(self) -> None:
        """Verify init_scripts_config writes test, lint, and status starter recipes.

        Also checks that re-initializing without ``force=True`` raises
        ``FileExistsError`` so user customizations are never clobbered.
        """
        # Step 1: Scaffold starter manifest and confirm file exists.
        written = script_runner.init_scripts_config(self.repo)
        self.assertTrue(written.is_file())

        # Step 2: Second init without force must fail closed.
        with self.assertRaises(FileExistsError):
            script_runner.init_scripts_config(self.repo, force=False)

        # Step 3: Load manifest and verify canonical starter recipes.
        recipes = script_runner.load_scripts_config(self.repo)
        self.assertIn("test", recipes)
        self.assertIn("lint", recipes)
        self.assertIn("status", recipes)
        self.assertTrue(recipes["test"]["read_only"])

    def test_validate_recipe_rejects_raw_shell_strings_and_bad_schema(self) -> None:
        """Verify validate_recipe strictly refuses raw shell strings and bad modes.

        Guarantees that ``shell=False`` invariants cannot be bypassed via
        malformed manifest definitions.
        """
        # Step 1: Raw shell strings must never be accepted.
        with self.assertRaises(ValueError):
            script_runner.validate_recipe("bad_shell", {"cmd": "echo hello && rm -rf /"})

        # Step 2: Empty command list must be rejected.
        with self.assertRaises(ValueError):
            script_runner.validate_recipe("empty_cmd", {"cmd": []})

        # Step 3: Invalid sandbox mode must be rejected.
        with self.assertRaises(ValueError):
            script_runner.validate_recipe(
                "bad_sandbox", {"cmd": ["python3", "-V"], "sandbox": "docker"}
            )

        # Step 4: Non-positive timeout must be rejected.
        with self.assertRaises(ValueError):
            script_runner.validate_recipe(
                "bad_timeout", {"cmd": ["python3", "-V"], "timeout_sec": 0}
            )

    def test_run_recipe_emits_structured_receipt_and_enforces_allowed_args(self) -> None:
        """Verify run_recipe returns a full receipt and enforces allowed_args.

        Checks every required JSON receipt field (recipe, exit_code, duration_ms,
        sandbox_used, stdout, stderr, command_sha256, ok) and verifies that
        unapproved extra flags are refused before subprocess creation.
        """
        # Define a deterministic read-only echo recipe with two allowed flags.
        recipes: Dict[str, Dict[str, Any]] = {
            "echo_args": {
                "cmd": [sys.executable, "-c", "import sys; print(' '.join(sys.argv[1:]))"],
                "description": "Echo approved CLI flags.",
                "timeout_sec": 10,
                "read_only": True,
                "sandbox": "none",
                "allowed_args": ["--alpha", "--beta"],
            }
        }

        # Step 1: Approved extra argument succeeds and populates all receipt fields.
        receipt = script_runner.run_recipe(
            "echo_args", self.repo, recipes=recipes, extra_args=["--alpha"]
        )
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["exit_code"], 0)
        self.assertEqual(receipt["recipe"], "echo_args")
        self.assertFalse(receipt["sandbox_used"])
        self.assertIn("--alpha", receipt["stdout"])
        self.assertEqual(len(receipt["command_sha256"]), 64)
        self.assertIsInstance(receipt["duration_ms"], int)

        # Step 2: Unapproved extra argument is denied before subprocess execution.
        denied = script_runner.run_recipe(
            "echo_args", self.repo, recipes=recipes, extra_args=["--evil"]
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["exit_code"], -1)
        self.assertIn("unapproved argument", denied["stderr"].lower())

    def test_stop_latch_blocks_mutating_but_allows_read_only(self) -> None:
        """Verify comms/STOP refuses non-read-only recipes while allowing read-only ones.

        Mirrors MAGI_0's fleet-wide emergency brake contract so mutating scripts
        never run while ``comms/STOP`` is engaged.
        """
        # Step 1: Engage the emergency brake in the isolated repo.
        stop_file = self.repo / "comms" / "STOP"
        stop_file.parent.mkdir(parents=True, exist_ok=True)
        stop_file.write_text("STOP\n", encoding="utf-8")

        # Step 2: Define one mutating recipe and one read-only recipe.
        recipes: Dict[str, Dict[str, Any]] = {
            "mutate": {
                "cmd": [sys.executable, "-c", "print('mutated')"],
                "description": "Mutating task.",
                "timeout_sec": 10,
                "read_only": False,
                "sandbox": "none",
                "allowed_args": [],
            },
            "inspect": {
                "cmd": [sys.executable, "-c", "print('readonly_ok')"],
                "description": "Read-only inspection.",
                "timeout_sec": 10,
                "read_only": True,
                "sandbox": "none",
                "allowed_args": [],
            },
        }

        # Mutating recipe must be blocked while comms/STOP is present.
        blocked = script_runner.run_recipe("mutate", self.repo, recipes=recipes)
        self.assertFalse(blocked["ok"])
        self.assertIn("comms/STOP", blocked["stderr"])

        # Read-only recipe remains permitted even when comms/STOP is active.
        allowed = script_runner.run_recipe("inspect", self.repo, recipes=recipes)
        self.assertTrue(allowed["ok"])
        self.assertIn("readonly_ok", allowed["stdout"])

    def test_sandbox_auto_fallback_and_bwrap_fail_closed(self) -> None:
        """Verify sandbox=auto falls back and sandbox=bwrap fails closed without bwrap.

        Mocks ``probe_bwrap`` to simulate environments lacking user namespaces
        or bubblewrap binaries.
        """
        # Prepare one auto-fallback recipe and one strict bwrap recipe.
        recipes: Dict[str, Dict[str, Any]] = {
            "auto_task": {
                "cmd": [sys.executable, "-c", "print('auto_ok')"],
                "description": "Auto sandbox task.",
                "timeout_sec": 10,
                "read_only": True,
                "sandbox": "auto",
                "allowed_args": [],
            },
            "strict_bwrap": {
                "cmd": [sys.executable, "-c", "print('strict_ok')"],
                "description": "Strict bwrap task.",
                "timeout_sec": 10,
                "read_only": True,
                "sandbox": "bwrap",
                "allowed_args": [],
            },
        }

        # Simulate an environment where bwrap is absent or blocked by kernel policy.
        with mock.patch.object(script_runner, "probe_bwrap", return_value=(False, None)):
            auto_rcpt = script_runner.run_recipe("auto_task", self.repo, recipes=recipes)
            self.assertTrue(auto_rcpt["ok"])
            self.assertFalse(auto_rcpt["sandbox_used"])
            self.assertIn("auto_ok", auto_rcpt["stdout"])

            strict_rcpt = script_runner.run_recipe("strict_bwrap", self.repo, recipes=recipes)
            self.assertFalse(strict_rcpt["ok"])
            self.assertFalse(strict_rcpt["sandbox_used"])
            self.assertIn("bwrap", strict_rcpt["stderr"].lower())

    def test_live_bwrap_sandbox_when_available(self) -> None:
        """Verify live bwrap sandboxing executes and enforces read-only binds when present.

        Runs an actual ``bwrap`` invocation when the host kernel supports it,
        confirming both successful read-only execution and write refusal.
        """
        # Skip gracefully on kernels that disallow unprivileged user namespaces.
        bwrap_ok, _ = script_runner.probe_bwrap()
        if not bwrap_ok:
            self.skipTest("bwrap is not functional in this kernel environment")

        # Define one benign read-only print and one illegal write attempt.
        recipes: Dict[str, Dict[str, Any]] = {
            "ro_check": {
                "cmd": [sys.executable, "-c", "print('inside_bwrap')"],
                "description": "Read-only sandboxed check.",
                "timeout_sec": 15,
                "read_only": True,
                "sandbox": "bwrap",
                "allowed_args": [],
            },
            "ro_write_attempt": {
                "cmd": [
                    sys.executable,
                    "-c",
                    "open('should_fail.txt', 'w').write('x')",
                ],
                "description": "Verify read-only bind rejects writes.",
                "timeout_sec": 15,
                "read_only": True,
                "sandbox": "bwrap",
                "allowed_args": [],
            },
        }

        # Read-only print succeeds inside bwrap.
        ok_rcpt = script_runner.run_recipe("ro_check", self.repo, recipes=recipes)
        self.assertTrue(ok_rcpt["ok"], ok_rcpt["stderr"])
        self.assertTrue(ok_rcpt["sandbox_used"])
        self.assertIn("inside_bwrap", ok_rcpt["stdout"])

        # Attempting to write to a read-only bound repo fails inside bwrap.
        fail_rcpt = script_runner.run_recipe("ro_write_attempt", self.repo, recipes=recipes)
        self.assertFalse(fail_rcpt["ok"])
        self.assertTrue(fail_rcpt["sandbox_used"])
        self.assertFalse((self.repo / "should_fail.txt").exists())

    def test_output_truncation_and_timeout(self) -> None:
        """Verify receipt stdout/stderr caps and timeout enforcement.

        Ensures oversized streams are deterministically bounded and runaway
        subprocesses are terminated with a structured failure receipt.
        """
        # Step 1: Verify bounded truncation helper respects MAX_OUTPUT_CHARS.
        huge = "A" * (script_runner.MAX_OUTPUT_CHARS + 500)
        bounded = script_runner._truncate_output(huge)
        self.assertLessEqual(len(bounded), script_runner.MAX_OUTPUT_CHARS)
        self.assertTrue(bounded.endswith(script_runner.TRUNCATION_MARKER))

        # Step 2: Verify short timeout terminates a sleeping command cleanly.
        recipes = {
            "slow": {
                "cmd": [sys.executable, "-c", "import time; time.sleep(5)"],
                "description": "Slow command for timeout test.",
                "timeout_sec": 0.2,
                "read_only": True,
                "sandbox": "none",
                "allowed_args": [],
            }
        }
        rcpt = script_runner.run_recipe("slow", self.repo, recipes=recipes)
        self.assertFalse(rcpt["ok"])
        self.assertEqual(rcpt["exit_code"], -1)
        self.assertIn("TimeoutExpired", rcpt["stderr"])

    def test_detect_oss_tools_and_cli_commands(self) -> None:
        """Verify detect_oss_tools() and CLI init/list/run/tools --json endpoints.

        Confirms that all five open-source CLI tools are probed and that every
        CLI subcommand emits parseable JSON when ``--json`` is requested.
        """
        # Step 1: Direct API tool detection covers all 5 OSS tools.
        tools = script_runner.detect_oss_tools()
        for tool_name in ("bwrap", "rg", "uv", "git", "jq"):
            self.assertIn(tool_name, tools)
            self.assertIn("available", tools[tool_name])
        self.assertIn("functional", tools["bwrap"])

        # Step 2: CLI `tools --json` emits valid JSON.
        rc, out, _ = _run_cli(["tools", "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("bwrap", json.loads(out))

        # Step 3: CLI `init` + `list --json` + `run --json`.
        rc, _, _ = _run_cli(["init", "--repo", str(self.repo)])
        self.assertEqual(rc, 0)

        rc, out, _ = _run_cli(["list", "--repo", str(self.repo), "--json"])
        self.assertEqual(rc, 0)
        listed = json.loads(out)
        self.assertIn("test", listed)

        # Add a fast deterministic recipe and execute via CLI `run --json`.
        listed["ping"] = {
            "cmd": [sys.executable, "-c", "print('pong')"],
            "description": "Ping test.",
            "timeout_sec": 10,
            "read_only": True,
            "sandbox": "none",
            "allowed_args": [],
        }
        (self.repo / script_runner.SCRIPTS_CONFIG_FILENAME).write_text(
            json.dumps(listed, indent=2), encoding="utf-8"
        )
        rc, out, _ = _run_cli(["run", "ping", "--repo", str(self.repo), "--json"])
        self.assertEqual(rc, 0)
        rcpt = json.loads(out)
        self.assertTrue(rcpt["ok"])
        self.assertIn("pong", rcpt["stdout"])


if __name__ == "__main__":
    unittest.main()
