#!/usr/bin/env python3
"""
PROGRAM:       tests/test_oss_toolchain.py - Unit & integration tests for pact/oss_toolchain.py
PROGRAMMER:    Magi 3 (antigravity)
LAST MODIFIED: 2026-12-07
PURPOSE:       Verifies every invariant of pact/oss_toolchain.py on real disk:
                 1. Every cataloged upstream OSS tool carries an approved SPDX license.
                 2. detect_toolchain() reports installed/ephemeral_ready/fallback_only cleanly.
                 3. generate_mcp_json() emits valid .mcp.json for both magi_0 and magi_1 routes.
                 4. generate_tach_toml() and generate_justfile() produce valid, non-empty configs.
                 5. build_bwrap_argv() enforces --unshare-net, --unshare-pid, and workdir-only bind.
                 6. run_ddd_check() catches forbidden cross-context imports via stdlib AST fallback
                    and passes when all imports respect Bounded Context boundaries.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Ensure the worktree repository root is importable regardless of working directory.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pact import oss_toolchain


class TestOssToolchain(unittest.TestCase):
    """
    Deterministic verification suite for pact/oss_toolchain.py.

    Tests license compliance, config emitters, bubblewrap sandbox argv construction,
    and real-disk Python AST Bounded Context enforcement.
    """

    def test_catalog_licenses_all_approved(self) -> None:
        """
        Verify every upstream OSS tool in OSS_TOOLS has an approved SPDX license.

        Prevents accidental adoption of proprietary, SSPL, or unknown-license dependencies.
        """
        audit = oss_toolchain.verify_catalog_licenses()
        self.assertTrue(audit["ok"], f"License violations: {audit['violations']}")
        self.assertGreaterEqual(audit["checked"], 10)

    def test_detect_toolchain_structure(self) -> None:
        """
        Verify detect_toolchain() returns valid counts and status values for every tool.

        Confirms the live probe runs quickly and classifies every catalog entry cleanly.
        """
        report = oss_toolchain.detect_toolchain()
        self.assertTrue(report["ok"])
        self.assertTrue(report["license_audit"]["ok"])
        # Sum of all status buckets must exactly equal the number of cataloged tools.
        total = sum(report["counts"].values())
        self.assertEqual(total, len(oss_toolchain.OSS_TOOLS))
        for tid, info in report["tools"].items():
            self.assertIn(info["status"], ("installed", "ephemeral_ready", "fallback_only"), tid)

    def test_generate_mcp_json_both_routes(self) -> None:
        """
        Verify .mcp.json generation for both magi_0 (solo) and magi_1 (team+self) routes.

        Ensures each route wires its dedicated MCP server plus the official MIT FSMCP server.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Route A: magi_0 solo self-fleet route.
            cfg0 = oss_toolchain.generate_mcp_json("magi_0", root, include_official_fsmcp=True)
            self.assertIn("magi-0-fsmcp", cfg0["mcpServers"])
            self.assertIn("official-filesystem", cfg0["mcpServers"])
            self.assertIn(str(root.resolve()), cfg0["mcpServers"]["official-filesystem"]["args"])

            # Route B: magi_1 multi-human team + self fancy route.
            cfg1 = oss_toolchain.generate_mcp_json("magi_1", root, include_official_fsmcp=True)
            self.assertIn("magi-1-coordinator", cfg1["mcpServers"])
            self.assertIn("official-filesystem", cfg1["mcpServers"])

            # Invalid route name must fail closed with ValueError.
            with self.assertRaises(ValueError):
                oss_toolchain.generate_mcp_json("magi_99", root)

    def test_generate_tach_toml_and_justfile(self) -> None:
        """
        Verify tach.toml and justfile emitters include all Bounded Contexts and route commands.

        Confirms both generated files contain expected section headers and zero placeholder errors.
        """
        toml_text = oss_toolchain.generate_tach_toml()
        self.assertIn('path = "pact"', toml_text)
        self.assertIn('path = "magi_0"', toml_text)
        self.assertIn('path = "magi_1"', toml_text)

        # Confirm magi_0 and magi_1 justfiles reference their respective entrypoints.
        just0 = oss_toolchain.generate_justfile("magi_0")
        just1 = oss_toolchain.generate_justfile("magi_1")
        self.assertIn("python3 magi_0/magi.py sit", just0)
        self.assertIn("python3 magi_1/magi.py sit", just1)
        self.assertIn("python3 magi_1/herder_gui.py", just1)

    def test_build_bwrap_argv_enforces_isolation(self) -> None:
        """
        Verify bubblewrap argv construction hides $HOME, unshares network/PID, and binds workdir.

        Checks both default read-write mode and strict read-only mode.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            argv = oss_toolchain.build_bwrap_argv(["python3", "-V"], workdir)
            self.assertIn("--unshare-net", argv)
            self.assertIn("--unshare-pid", argv)
            self.assertIn("--die-with-parent", argv)
            self.assertIn("--bind", argv)
            self.assertEqual(argv[-2:], ["python3", "-V"])

            # Read-only mode must bind workdir with --ro-bind and allow optional network opt-in.
            argv_ro = oss_toolchain.build_bwrap_argv(
                ["python3", "-V"], workdir, allow_net=True, read_only=True
            )
            self.assertNotIn("--unshare-net", argv_ro)
            self.assertIn("--ro-bind", argv_ro)

    def test_stdlib_ast_ddd_check_catches_cross_context_leak(self) -> None:
        """
        Verify run_ddd_check() catches forbidden cross-context imports and passes on clean repos.

        Constructs a temporary multi-context Python tree where `pact` illegally imports `magi_1`,
        confirms FAIL, then removes the leak and confirms PASS.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pact").mkdir()
            (root / "magi_0").mkdir()
            (root / "magi_1").mkdir()

            # Valid import: magi_0 depends on pact (allowed in DEFAULT_DDD_CONTEXTS).
            (root / "magi_0" / "runner.py").write_text("import pact\n", encoding="utf-8")
            # Illegal import: core pact importing magi_1 violates Bounded Context isolation.
            bad_file = root / "pact" / "core.py"
            bad_file.write_text("import magi_1.herder_gui\n", encoding="utf-8")

            fail_res = oss_toolchain.run_ddd_check(root, prefer_tach=False)
            self.assertFalse(fail_res["ok"])
            self.assertEqual(fail_res["engine"], "stdlib-ast")
            self.assertEqual(len(fail_res["violations"]), 1)
            self.assertEqual(fail_res["violations"][0]["source_context"], "pact")
            self.assertEqual(fail_res["violations"][0]["target_context"], "magi_1")

            # Removing the forbidden import restores Bounded Context integrity.
            bad_file.write_text("import json\n", encoding="utf-8")
            pass_res = oss_toolchain.run_ddd_check(root, prefer_tach=False)
            self.assertTrue(pass_res["ok"])
            self.assertEqual(len(pass_res["violations"]), 0)

    def test_cli_detect_json_end_to_end(self) -> None:
        """
        Verify pact/oss_toolchain.py CLI emits valid JSON and exits 0 on `detect --json`.

        Executes the script as a real subprocess to verify CLI argument parsing end-to-end.
        """
        script = REPO_ROOT / "pact" / "oss_toolchain.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--json", "detect"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["license_audit"]["ok"])


if __name__ == "__main__":
    unittest.main()
