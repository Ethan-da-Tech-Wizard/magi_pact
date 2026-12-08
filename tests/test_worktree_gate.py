#!/usr/bin/env python3
# ==============================================================================
# UNIT TESTS FOR pact/worktree_gate.py
# ==============================================================================
"""Cross-platform stdlib unit tests for pact/worktree_gate.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pact import worktree_gate as wg


class TestWorktreeContractGate(unittest.TestCase):
    """Verify DDD path scoping and versioned AST interface contract enforcement."""

    def test_scope_guard_blocks_out_of_context_edits(self) -> None:
        """Flag files edited outside a seat's declared bounded-context prefixes."""
        ok = wg.check_worktree_scope(["pact/worktree_gate.py", "tests/test_worktree_gate.py"], ["pact", "tests"])
        self.assertEqual(ok, [])

        bad = wg.check_worktree_scope(["pact/worktree_gate.py", "magi_1/magi.py"], ["pact", "tests"])
        self.assertEqual(len(bad), 1)
        self.assertIn("magi_1/magi.py", bad[0])

    def test_versioned_contract_verifier_catches_renamed_arg_and_missing_class(self) -> None:
        """Detect breaking signature changes across parallel worktree modules."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "domain").mkdir()
            (root / "domain" / "billing.py").write_text(
                "class Invoice:\n    pass\n\n"
                "def charge(account_id: str, amount_cents: int) -> bool:\n    return True\n",
                encoding="utf-8",
            )
            manifest = {
                "schema_version": "1.0",
                "contracts": [
                    {
                        "module": "domain/billing.py",
                        "version": "1.0",
                        "functions": {"charge": ["account_id", "amount_cents"]},
                        "classes": ["Invoice"],
                    }
                ],
                "domain_events": [
                    {"name": "billing.charged", "version": "1.0", "required_fields": ["account_id", "amount_cents"]}
                ],
            }
            self.assertEqual(wg.verify_interface_contracts(root, manifest), [])

            # Simulate Agent A silently renaming `amount_cents` -> `total` (cross-module break!).
            (root / "domain" / "billing.py").write_text(
                "def charge(account_id: str, total: int) -> bool:\n    return True\n",
                encoding="utf-8",
            )
            violations = wg.verify_interface_contracts(root, manifest)
            self.assertEqual(len(violations), 2)
            self.assertTrue(any("missing required args ['amount_cents']" in v for v in violations))
            self.assertTrue(any("missing class 'Invoice'" in v for v in violations))


if __name__ == "__main__":
    unittest.main()
