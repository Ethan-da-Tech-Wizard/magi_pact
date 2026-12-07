#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - UNIT TESTS FOR EXECUTABLE DDD BOUNDED-CONTEXT AST GUARD
# ==============================================================================
# PROGRAM:       magi_1/tests/test_ddd_guard.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying ddd_guard.py:
#                valid bounded-context imports, forbidden dependency exit-2
#                feedback, undeclared dependency detection, public_api
#                encapsulation enforcement, Kahn topological cycle detection,
#                JSON output schema, graceful no_manifest behavior, and strict
#                symlink/path-traversal containment.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial unit and CLI test suite for ddd_guard.py.
# ==============================================================================

"""Unit and CLI tests for the MAGI_1 executable DDD bounded-context AST guard."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

# Ensure magi_1/ is importable regardless of working directory.
MAGI1_ROOT: Path = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import ddd_guard  # noqa: E402


# ------------------------------------------------------------------------------
# Helper Functions for Temporary DDD Project Fixtures
# ------------------------------------------------------------------------------
def _write_file(base: Path, rel_path: str, content: str) -> Path:
    """Create a UTF-8 file under base, creating parent directories as needed.

    Args:
        base: Temporary root directory.
        rel_path: POSIX-style relative file path.
        content: Text content to write.

    Returns:
        Path: Absolute path to the newly written file.
    """
    target = base / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _run_cli(args: List[str]) -> Tuple[int, str, str]:
    """Execute ddd_guard.py in a subprocess with -B and explicit UTF-8 streams.

    Args:
        args: CLI arguments to pass to ddd_guard.py.

    Returns:
        Tuple[int, str, str]: (returncode, stdout, stderr).
    """
    proc = subprocess.run(
        [sys.executable, "-B", str(MAGI1_ROOT / "ddd_guard.py"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


# ------------------------------------------------------------------------------
# DDD Guard Test Suite
# ------------------------------------------------------------------------------
class TestDddGuard(unittest.TestCase):
    """Comprehensive tests for bounded-context AST boundary verification."""

    def _build_base_project(self, root: Path, manifest: Dict[str, Any]) -> None:
        """Populate a standard multi-context Python package tree under root.

        Args:
            root: Temporary project directory.
            manifest: Manifest dictionary to serialize to ddd_contexts.json.
        """
        # Write the bounded-context manifest at the root.
        _write_file(root, "ddd_contexts.json", json.dumps(manifest, indent=2))
        # Create core context with an explicit public API and a private helper.
        _write_file(root, "src/core/__init__.py", "")
        _write_file(root, "src/core/api.py", "def get_version() -> str:\n    return '1.0'\n")
        _write_file(root, "src/core/internal.py", "SECRET_IMPL = 42\n")
        # Create auth context.
        _write_file(root, "src/auth/__init__.py", "")
        _write_file(root, "src/auth/tokens.py", "def verify() -> bool:\n    return True\n")
        # Create billing context.
        _write_file(root, "src/billing/__init__.py", "")

    def test_valid_bounded_contexts_pass_and_json_schema(self) -> None:
        """Valid cross-context public_api imports exit 0 and match the JSON schema.

        Verifies that importing a declared public_api module from an allowed
        dependency succeeds with exit code 0 and emits every required JSON field.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Declare three contexts where billing may depend on core but never auth.
            manifest = {
                "contexts": {
                    "core": {
                        "paths": ["src/core"],
                        "depends_on": [],
                        "public_api": ["src/core/api.py"],
                    },
                    "auth": {
                        "paths": ["src/auth"],
                        "depends_on": ["core"],
                    },
                    "billing": {
                        "paths": ["src/billing"],
                        "depends_on": ["core"],
                        "forbidden": ["auth"],
                    },
                }
            }
            self._build_base_project(root, manifest)
            # Billing imports only core's declared public_api module.
            _write_file(
                root,
                "src/billing/invoice.py",
                "from src.core.api import get_version\n\nVER = get_version()\n",
            )

            # Execute the CLI with --json and inspect exit code and schema.
            rc, stdout, stderr = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_OK, stderr)
            data = json.loads(stdout)
            # Validate all required top-level JSON schema fields.
            self.assertEqual(data["status"], "pass")
            self.assertTrue(data["ok"])
            self.assertEqual(data["manifest"], "ddd_contexts.json")
            self.assertEqual(data["contexts"], ["auth", "billing", "core"])
            self.assertGreaterEqual(data["files_scanned"], 6)
            self.assertEqual(data["violations"], [])
            self.assertEqual(data["cycles"], [])
            self.assertIn("PASS:", data["summary"])

    def test_forbidden_dependency_exits_two(self) -> None:
        """Importing an explicitly forbidden context returns exit code 2.

        Verifies the Claude Code Agent Teams exit-code-2 feedback pattern when
        a module imports from a context listed in its ``forbidden`` array.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Declare auth as explicitly forbidden from billing.
            manifest = {
                "contexts": {
                    "core": {"paths": ["src/core"], "depends_on": []},
                    "auth": {"paths": ["src/auth"], "depends_on": ["core"]},
                    "billing": {
                        "paths": ["src/billing"],
                        "depends_on": ["core"],
                        "forbidden": ["auth"],
                    },
                }
            }
            self._build_base_project(root, manifest)
            # Billing directly imports forbidden auth context.
            _write_file(
                root,
                "src/billing/charge.py",
                "import src.auth.tokens\n",
            )

            # Assert exit code 2 and exact forbidden_dependency attribution.
            rc, stdout, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_VIOLATION)
            data = json.loads(stdout)
            self.assertEqual(data["status"], "fail")
            self.assertFalse(data["ok"])
            kinds = [v["kind"] for v in data["violations"]]
            self.assertIn("forbidden_dependency", kinds)
            hit = data["violations"][0]
            self.assertEqual(hit["source_context"], "billing")
            self.assertEqual(hit["target_context"], "auth")

    def test_undeclared_dependency_exits_two(self) -> None:
        """Importing a context missing from depends_on returns exit code 2.

        Also verifies src/-stripped module aliases (e.g., ``from core.api``)
        resolve accurately to the owning bounded context.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Declare all three contexts with empty depends_on lists.
            manifest = {
                "contexts": {
                    "core": {"paths": ["src/core"], "depends_on": []},
                    "auth": {"paths": ["src/auth"], "depends_on": []},
                    "billing": {"paths": ["src/billing"], "depends_on": []},
                }
            }
            self._build_base_project(root, manifest)
            # Billing imports core without declaring core in depends_on (using src-stripped alias).
            _write_file(
                root,
                "src/billing/ledger.py",
                "from core.api import get_version\n",
            )

            # Confirm exit code 2 and undeclared_dependency violation kind.
            rc, stdout, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_VIOLATION)
            data = json.loads(stdout)
            kinds = [v["kind"] for v in data["violations"]]
            self.assertIn("undeclared_dependency", kinds)

    def test_public_api_violation_exits_two(self) -> None:
        """Importing an internal module outside target public_api returns exit code 2.

        Verifies encapsulation enforcement even when the cross-context edge is
        explicitly permitted in ``depends_on``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Allow billing -> core, but restrict core's public_api to api.py only.
            manifest = {
                "contexts": {
                    "core": {
                        "paths": ["src/core"],
                        "depends_on": [],
                        "public_api": ["src/core/api.py"],
                    },
                    "billing": {
                        "paths": ["src/billing"],
                        "depends_on": ["core"],
                    },
                }
            }
            self._build_base_project(root, manifest)
            # Billing is allowed to depend on core, but reaches into private internal.py.
            _write_file(
                root,
                "src/billing/hack.py",
                "from src.core import internal\n",
            )

            # Confirm exit code 2 and exact target_file reporting.
            rc, stdout, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_VIOLATION)
            data = json.loads(stdout)
            kinds = [v["kind"] for v in data["violations"]]
            self.assertIn("public_api_violation", kinds)
            self.assertEqual(data["violations"][0]["target_file"], "src/core/internal.py")

    def test_circular_context_dependency_detection_exits_two(self) -> None:
        """Kahn's topological sort catches circular bounded-context dependencies with exit 2.

        Verifies mutual depends_on cycles are reported in both ``cycles`` and
        ``violations`` with kind ``dependency_cycle``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Create a 2-node cycle: core <-> billing.
            manifest = {
                "contexts": {
                    "core": {"paths": ["src/core"], "depends_on": ["billing"]},
                    "billing": {"paths": ["src/billing"], "depends_on": ["core"]},
                }
            }
            self._build_base_project(root, manifest)
            _write_file(root, "src/billing/ok.py", "X = 1\n")

            # Confirm Kahn's algorithm detects the cycle and returns exit code 2.
            rc, stdout, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_VIOLATION)
            data = json.loads(stdout)
            self.assertFalse(data["ok"])
            self.assertTrue(len(data["cycles"]) >= 1)
            self.assertIn(["billing", "core", "billing"], data["cycles"])
            kinds = [v["kind"] for v in data["violations"]]
            self.assertIn("dependency_cycle", kinds)

    def test_graceful_no_manifest_exits_zero(self) -> None:
        """Rooms without ddd_contexts.json exit 0 and report status='no_manifest'.

        Ensures existing rooms without a DDD manifest pass cleanly without error.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Write a regular Python file with no ddd_contexts.json present.
            _write_file(root, "app.py", "print('hello')\n")

            # Confirm exit 0 and explicit no_manifest status payload.
            rc, stdout, stderr = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc, ddd_guard.EXIT_OK, stderr)
            data = json.loads(stdout)
            self.assertEqual(data["status"], "no_manifest")
            self.assertTrue(data["ok"])
            self.assertIsNone(data["manifest"])
            self.assertEqual(data["violations"], [])

    def test_invalid_manifest_and_symlink_escape_exit_one(self) -> None:
        """Missing explicit manifest, path traversal, and symlinks exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case 1: Explicit --manifest that does not exist exits 1.
            rc, stdout, _ = _run_cli(
                ["--root", str(root), "--manifest", "missing.json", "--json"]
            )
            self.assertEqual(rc, ddd_guard.EXIT_ERROR)
            self.assertEqual(json.loads(stdout)["status"], "error")

            # Case 2: Manifest declaring parent traversal ('../escape') exits 1.
            bad_manifest = {"contexts": {"bad": {"paths": ["../escape"]}}}
            _write_file(root, "ddd_contexts.json", json.dumps(bad_manifest))
            rc2, stdout2, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc2, ddd_guard.EXIT_ERROR)
            self.assertEqual(json.loads(stdout2)["status"], "error")

            # Case 3: Symlinked ddd_contexts.json exits 1 (fail-closed).
            (root / "ddd_contexts.json").unlink()
            outside = Path(tmp) / "real.json"
            outside.write_text('{"contexts": {}}', encoding="utf-8")
            try:
                os.symlink(outside, root / "ddd_contexts.json")
            except OSError:
                self.skipTest("Symlink creation not permitted in this environment.")
            rc3, stdout3, _ = _run_cli(["--root", str(root), "--json"])
            self.assertEqual(rc3, ddd_guard.EXIT_ERROR)
            self.assertEqual(json.loads(stdout3)["status"], "error")


if __name__ == "__main__":
    unittest.main()
