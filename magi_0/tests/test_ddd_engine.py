#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - DDD BOUNDED CONTEXT & ACL ENGINE TEST SUITE
# ==============================================================================
# PROGRAM:       magi_0/tests/test_ddd_engine.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying magi_0/ddd_engine.py:
#                manifest loading and scaffolding, glob and context resolution,
#                write-access enforcement (path traversal, global/local protected
#                globs, ACL entrypoints, allowed_deps), Python AST and JS/TS regex
#                cross-context import auditing, and CLI subcommands.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 0  Initial unit tests for ddd_engine.py.
# ==============================================================================

"""Deterministic unit tests for the MAGI_0 DDD bounded context & ACL engine."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

# Ensure magi_0 root is importable regardless of test runner working directory.
MAGI0_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI0_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI0_ROOT))

import ddd_engine  # noqa: E402


def _run_cli(argv: List[str]) -> Tuple[int, str, str]:
    """Invoke ddd_engine.main() while capturing stdout and stderr.

    Args:
        argv: CLI argument list.

    Returns:
        Tuple[int, str, str]: ``(exit_code, stdout, stderr)``.
    """
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        rc = ddd_engine.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class TestDDDEngine(unittest.TestCase):
    """Unit tests covering DDD config loading, write guards, import audit, and CLI."""

    def setUp(self) -> None:
        """Create an isolated temporary repository directory and sample config.

        Provides four realistic bounded contexts (shared, billing, identity,
        reporting) with explicit allowed_deps, ACL entrypoints, and both global
        and context-local protected globs.
        """
        # Step 1: Allocate a clean temporary workspace for every test method.
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        # Step 2: Build an in-memory multi-context DDD manifest for assertions.
        self.sample_config: Dict[str, Any] = {
            "version": 1,
            "global_protected_globs": [
                ".env",
                ".env.*",
                "*.pem",
                "*.key",
                "id_rsa",
                ".aws/*",
                ".ssh/*",
            ],
            "contexts": {
                "shared": {
                    "paths": ["src/shared/**"],
                    "allowed_deps": [],
                    "acl_entrypoints": ["src/shared/api.py", "src/shared/api.ts"],
                    "protected_globs": [],
                },
                "billing": {
                    "paths": ["src/billing/**"],
                    "allowed_deps": ["shared"],
                    "acl_entrypoints": ["src/billing/acl.py", "src/billing/acl.ts"],
                    "protected_globs": ["ledger_master.json"],
                },
                "identity": {
                    "paths": ["src/identity/**"],
                    "allowed_deps": ["shared"],
                    "acl_entrypoints": ["src/identity/acl.py"],
                    "protected_globs": [],
                },
                "reporting": {
                    "paths": ["src/reporting/**"],
                    "allowed_deps": ["billing", "shared"],
                    "acl_entrypoints": [],
                    "protected_globs": [],
                },
            },
        }

    def tearDown(self) -> None:
        """Remove temporary test workspace."""
        self.tmp.cleanup()

    def test_load_default_config_when_missing(self) -> None:
        """Verify load_ddd_config returns clean defaults when magi_ddd.json is absent.

        Ensures repositories without an explicit manifest still receive global
        secret/PII glob protection without inventing spurious contexts.
        """
        # Load config from an empty temporary repo directory.
        cfg = ddd_engine.load_ddd_config(self.repo)
        # Context map must be empty while default secret globs remain active.
        self.assertEqual(cfg["contexts"], {})
        self.assertIn(".env", cfg["global_protected_globs"])
        self.assertIn("*.pem", cfg["global_protected_globs"])

    def test_init_and_load_manifest(self) -> None:
        """Verify init_ddd_config scaffolds magi_ddd.json and protects against overwrite.

        Confirms that `init` creates a valid starter manifest and refuses to
        clobber an existing manifest unless `force=True` is explicitly set.
        """
        # Step 1: Scaffold starter manifest and verify file creation.
        written = ddd_engine.init_ddd_config(self.repo)
        self.assertTrue(written.is_file())

        # Step 2: Second init without force must fail closed.
        with self.assertRaises(FileExistsError):
            ddd_engine.init_ddd_config(self.repo, force=False)

        # Step 3: Loading the scaffolded manifest must produce valid contexts.
        cfg = ddd_engine.load_ddd_config(self.repo)
        self.assertIn("billing", cfg["contexts"])
        self.assertIn("shared", cfg["contexts"])

    def test_load_config_rejects_symlink_and_invalid_json(self) -> None:
        """Verify load_ddd_config fails closed on symlinked or malformed manifests.

        Protects against symlink redirection attacks and truncated config files.
        """
        # Step 1: Point magi_ddd.json to a symlink and verify refusal.
        target = self.repo / "other.json"
        target.write_text("{}", encoding="utf-8")
        link = self.repo / ddd_engine.DDD_CONFIG_FILENAME
        link.symlink_to(target)

        with self.assertRaises(ValueError):
            ddd_engine.load_ddd_config(self.repo)

        # Step 2: Replace symlink with malformed JSON and confirm ValueError.
        link.unlink()
        link.write_text("{not-valid-json", encoding="utf-8")
        with self.assertRaises(ValueError):
            ddd_engine.load_ddd_config(self.repo)

    def test_resolve_context_matches_and_specificity(self) -> None:
        """Verify resolve_context maps nested paths and handles unscoped/invalid paths.

        Checks recursive glob matching (`**`), ACL entrypoint resolution,
        unscoped docs paths, and traversal rejection.
        """
        # Nested module under src/billing/** resolves to billing.
        self.assertEqual(
            ddd_engine.resolve_context("src/billing/invoices/calc.py", self.sample_config),
            "billing",
        )
        # Explicit ACL file under src/shared/** resolves to shared.
        self.assertEqual(
            ddd_engine.resolve_context("src/shared/api.py", self.sample_config),
            "shared",
        )
        # Unscoped and traversal paths must return None.
        self.assertIsNone(ddd_engine.resolve_context("docs/readme.md", self.sample_config))
        self.assertIsNone(ddd_engine.resolve_context("../escape.py", self.sample_config))

    def test_check_write_access_blocks_traversal_and_protected_globs(self) -> None:
        """Verify check_write_access rejects traversal, absolute paths, and secret globs."""
        # Step 1: Path traversal and unsafe paths must be denied.
        unsafe_paths = [
            "../outside.py",
            "src/billing/../../etc/passwd",
            "/etc/shadow",
            "src/billing/bad\x00.py",
            "",
        ]
        for bad in unsafe_paths:
            ok, reason = ddd_engine.check_write_access(bad, self.sample_config)
            self.assertFalse(ok, f"Expected deny for unsafe path {bad!r}: {reason}")

        # Step 2: Global protected secret/PII globs must be denied everywhere.
        secret_paths = [
            ".env",
            "src/billing/.env",
            "config/.env.production",
            "certs/tls.pem",
            "keys/signing.key",
            ".ssh/id_rsa",
            ".aws/credentials",
        ]
        for secret in secret_paths:
            ok, reason = ddd_engine.check_write_access(secret, self.sample_config)
            self.assertFalse(ok, f"Expected deny for secret path {secret!r}: {reason}")

        # Step 3: Context-local protected globs must also be denied.
        ok, _ = ddd_engine.check_write_access(
            "src/billing/ledger_master.json",
            self.sample_config,
            caller_context="billing",
        )
        self.assertFalse(ok)

    def test_check_write_access_enforces_context_isolation_and_acl(self) -> None:
        """Verify intra-context, allowed_deps, ACL entrypoint, and cross-context rules."""
        # Same-context write is allowed.
        ok, _ = ddd_engine.check_write_access(
            "src/billing/service.py", self.sample_config, caller_context="billing"
        )
        self.assertTrue(ok)

        # Cross-context write to disallowed context internal file is denied.
        ok, _ = ddd_engine.check_write_access(
            "src/identity/internal.py", self.sample_config, caller_context="billing"
        )
        self.assertFalse(ok)

        # Cross-context write to target ACL entrypoint is allowed.
        ok, _ = ddd_engine.check_write_access(
            "src/identity/acl.py", self.sample_config, caller_context="billing"
        )
        self.assertTrue(ok)

        # Cross-context write to allowed_deps context is allowed.
        ok, _ = ddd_engine.check_write_access(
            "src/shared/types.py", self.sample_config, caller_context="billing"
        )
        self.assertTrue(ok)

        # Unscoped path write from a bound caller_context is denied.
        ok, _ = ddd_engine.check_write_access(
            "scripts/unscoped.py", self.sample_config, caller_context="billing"
        )
        self.assertFalse(ok)

    def test_audit_repo_imports_python_ast_violations(self) -> None:
        """Verify Python AST import audit catches disallowed_dependency and acl_bypass.

        Builds a minimal multi-context Python package tree and verifies that:
          - Allowed ACL imports pass cleanly.
          - Internal imports into an allowed context trigger ``acl_bypass``.
          - Absolute and relative imports to unapproved contexts trigger
            ``disallowed_dependency``.
        """
        # Step 1: Create minimal Python context modules on disk.
        files = {
            "src/shared/api.py": "def helper():\n    return 1\n",
            "src/shared/internal.py": "SECRET_IMPL = 42\n",
            "src/identity/acl.py": "def get_user():\n    return 'u'\n",
            "src/identity/models.py": "class User:\n    pass\n",
            "src/billing/service.py": (
                "from src.shared import api\n"
                "from src.shared import internal\n"
                "from src.identity import models\n"
                "from ..identity import acl\n"
            ),
        }
        for rel, body in files.items():
            full = self.repo / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(body, encoding="utf-8")

        violations = ddd_engine.audit_repo_imports(self.repo, self.sample_config)
        rules_by_target = {(v["target_path"], v["rule"]) for v in violations}

        # Importing src/shared/api.py is allowed (shared is in allowed_deps & is ACL).
        self.assertNotIn(("src/shared/api.py", "acl_bypass"), rules_by_target)
        self.assertNotIn(("src/shared/api.py", "disallowed_dependency"), rules_by_target)

        # Importing src/shared/internal.py bypasses shared's acl_entrypoints.
        self.assertIn(("src/shared/internal.py", "acl_bypass"), rules_by_target)

        # Importing identity modules violates billing's allowed_deps.
        self.assertIn(("src/identity/models.py", "disallowed_dependency"), rules_by_target)
        self.assertIn(("src/identity/acl.py", "disallowed_dependency"), rules_by_target)

    def test_audit_repo_imports_js_ts_regex_violations(self) -> None:
        """Verify JS/TS regex import audit catches cross-context and ACL bypasses.

        Verifies both ES module ``import ... from`` syntax and CommonJS
        ``require(...)`` calls against configured ACL entrypoints.
        """
        # Step 1: Create minimal TypeScript context modules on disk.
        files = {
            "src/shared/api.ts": "export const ok = true;\n",
            "src/shared/private.ts": "export const hidden = 1;\n",
            "src/billing/acl.ts": "export const bill = () => 1;\n",
            "src/billing/internal.ts": "export const raw = 2;\n",
            "src/reporting/view.ts": (
                "import { ok } from '../shared/api';\n"
                "import { hidden } from '../shared/private';\n"
                "const raw = require('../billing/internal');\n"
                "const okBill = require('../billing/acl');\n"
            ),
        }
        for rel, body in files.items():
            full = self.repo / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(body, encoding="utf-8")

        violations = ddd_engine.audit_repo_imports(self.repo, self.sample_config)
        rules_by_target = {(v["target_path"], v["rule"]) for v in violations}

        # Valid ACL imports must not trigger violations.
        self.assertNotIn(("src/shared/api.ts", "acl_bypass"), rules_by_target)
        self.assertNotIn(("src/billing/acl.ts", "acl_bypass"), rules_by_target)

        # Internal imports bypassing ACL entrypoints must be flagged.
        self.assertIn(("src/shared/private.ts", "acl_bypass"), rules_by_target)
        self.assertIn(("src/billing/internal.ts", "acl_bypass"), rules_by_target)

    def test_cli_init_context_and_check_json(self) -> None:
        """Verify CLI subcommands init, context, and check emit valid JSON and codes."""
        # Step 1: Scaffold manifest via CLI.
        rc, out, _ = _run_cli(["init", "--repo", str(self.repo)])
        self.assertEqual(rc, 0)
        self.assertIn("Scaffolded", out)

        # Step 2: Query context via CLI --json.
        rc, out, _ = _run_cli(
            ["context", "src/billing/calc.py", "--repo", str(self.repo), "--json"]
        )
        self.assertEqual(rc, 0)
        ctx_data = json.loads(out)
        self.assertEqual(ctx_data["context"], "billing")
        self.assertTrue(ctx_data["write_allowed"])

        # Step 3: Protected glob returns exit code 1.
        rc, out, _ = _run_cli(["context", ".env", "--repo", str(self.repo), "--json"])
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out)["write_allowed"])

        # Step 4: Clean repo passes `check --json`.
        rc, out, _ = _run_cli(["check", "--repo", str(self.repo), "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])


if __name__ == "__main__":
    unittest.main()
