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

    def test_schema_compatibility_allows_additive_and_catches_breaking_evolution(self) -> None:
        """Backward-compatibility check allows optional additions and flags breaking changes."""
        baseline = {
            "domain_events": [
                {
                    "name": "PaymentCharged",
                    "version": "1.0",
                    "required_fields": ["account_id", "amount_cents"],
                    "field_types": {"account_id": "str", "amount_cents": "int"},
                }
            ]
        }
        # Safe additive optional field on same major version must pass.
        safe_cand = {
            "domain_events": [
                {
                    "name": "PaymentCharged",
                    "version": "1.1",
                    "required_fields": ["account_id", "amount_cents"],
                    "optional_fields": ["currency"],
                    "field_types": {"account_id": "str", "amount_cents": "int", "currency": "str"},
                }
            ]
        }
        self.assertEqual(wg.verify_schema_compatibility(baseline, safe_cand), [])

        # Removing required field + changing type without major bump must fail.
        broken_cand = {
            "domain_events": [
                {
                    "name": "PaymentCharged",
                    "version": "1.2",
                    "required_fields": ["account_id", "new_req"],
                    "field_types": {"account_id": "int"},
                }
            ]
        }
        violations = wg.verify_schema_compatibility(baseline, broken_cand)
        self.assertEqual(len(violations), 3)
        self.assertTrue(any("removed required field(s) ['amount_cents']" in v for v in violations))
        self.assertTrue(any("added required field(s) ['new_req']" in v for v in violations))
        self.assertTrue(any("changed type from 'str' to 'int'" in v for v in violations))


if __name__ == "__main__":
    unittest.main()
