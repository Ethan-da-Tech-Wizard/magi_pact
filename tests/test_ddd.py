# ==============================================================================
# Program: test_ddd.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Comprehensive unit and temporary-repository integration tests for
#          `pact/ddd.py` (DDD Bounded Context enforcement, open-source tool
#          interop, low-token preflight, security guards, and CLI).
# ==============================================================================

"""Unit and integration tests for `pact.ddd`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pact import ddd


REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_file(base: Path, rel_path: str, content: str) -> Path:
    """Create a file at `base / rel_path`, creating parent directories as needed."""
    target = base / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


class TestExampleContextMap(unittest.TestCase):
    """Verify the shipped `magi_contexts.example.json` parses cleanly."""

    def test_example_map_loads_and_resolves(self) -> None:
        cmap = ddd.load_context_map(REPO_ROOT, map_path="magi_contexts.example.json")
        self.assertEqual(cmap["schema"], 1)
        names = [ctx["name"] for ctx in cmap["contexts"]]
        self.assertEqual(names, ["core", "billing", "orders"])

        resolved = ddd.resolve_context(cmap, "src/billing/invoice.py")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["name"], "billing")
        self.assertIn("db:billing_test", resolved["resources"])


class TestContextMapInitAndSecurity(unittest.TestCase):
    """Verify `init_context_map`, `load_context_map`, and security guards."""

    def test_init_creates_map_and_respects_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_file(root, "src/alpha/__init__.py", "")
            _write_file(root, "src/beta/__init__.py", "")

            res = ddd.init_context_map(root)
            self.assertTrue(res["ok"])
            self.assertEqual(res["path"], "magi_contexts.json")
            self.assertEqual(res["contexts_count"], 2)

            # Second init without force must fail safely.
            res_dup = ddd.init_context_map(root)
            self.assertFalse(res_dup["ok"])

            # Force overwrite succeeds.
            res_force = ddd.init_context_map(root, force=True)
            self.assertTrue(res_force["ok"])

            cmap = ddd.load_context_map(root)
            self.assertEqual([c["name"] for c in cmap["contexts"]], ["alpha", "beta"])

    def test_load_fallback_dot_magi_contexts_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_file(
                root,
                ".magi/contexts.json",
                json.dumps(
                    {
                        "schema": 1,
                        "contexts": [
                            {"name": "core", "paths": ["core"], "depends_on": []}
                        ],
                    }
                ),
            )
            cmap = ddd.load_context_map(root)
            self.assertEqual(cmap["map_path"], ".magi/contexts.json")
            self.assertEqual(len(cmap["contexts"]), 1)

    def test_rejects_symlink_and_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            outside_file = Path(outside) / "secret.json"
            outside_file.write_text('{"schema": 1, "contexts": []}', encoding="utf-8")

            link_path = root / "magi_contexts.json"
            os.symlink(outside_file, link_path)

            with self.assertRaises(ValueError):
                ddd.load_context_map(root)

            with self.assertRaises(ValueError):
                ddd.load_context_map(root, map_path="../secret.json")

    def test_enforces_2mib_size_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big = root / "magi_contexts.json"
            big.write_bytes(b" " * (ddd.MAX_FILE_BYTES + 64))
            with self.assertRaises(ValueError):
                ddd.load_context_map(root)


class TestResolveContext(unittest.TestCase):
    """Verify path-to-context resolution, specificity, and traversal rejection."""

    def setUp(self) -> None:
        self.cmap = {
            "schema": 1,
            "map_path": "magi_contexts.json",
            "contexts": [
                {"name": "billing", "paths": ["src/billing"]},
                {"name": "ledger", "paths": ["src/billing/ledger"]},
                {"name": "scripts", "paths": ["tools/*.py"]},
            ],
        }

    def test_prefix_specificity_and_no_sibling_collision(self) -> None:
        self.assertEqual(
            ddd.resolve_context(self.cmap, "src/billing/api.py")["name"], "billing"
        )
        # Nested sub-context wins over broader parent prefix.
        self.assertEqual(
            ddd.resolve_context(self.cmap, "src/billing/ledger/entry.py")["name"],
            "ledger",
        )
        # Sibling prefix `src/billing_extra` must NOT match `src/billing`.
        self.assertIsNone(ddd.resolve_context(self.cmap, "src/billing_extra/api.py"))
        # Glob pattern matches.
        self.assertEqual(
            ddd.resolve_context(self.cmap, "tools/migrate.py")["name"], "scripts"
        )

    def test_rejects_parent_traversal_in_rel_path(self) -> None:
        with self.assertRaises(ValueError):
            ddd.resolve_context(self.cmap, "../outside.py")


class TestPythonAstBoundaries(unittest.TestCase):
    """Verify stdlib AST cross-context dependency and public_api enforcement."""

    def _build_sample_repo(self, root: Path) -> dict:
        context_map_data = {
            "schema": 1,
            "contexts": [
                {
                    "name": "core",
                    "paths": ["src/core"],
                    "public_api": ["src/core/public.py"],
                    "depends_on": [],
                    "invariants": ["Core has zero outbound dependencies."],
                    "resources": [],
                    "ubiquitous_language": {},
                },
                {
                    "name": "billing",
                    "paths": ["src/billing"],
                    "public_api": ["src/billing/api.py"],
                    "depends_on": ["core"],
                    "invariants": ["Ledger entries are append-only."],
                    "resources": ["db:billing_test"],
                    "ubiquitous_language": {},
                },
                {
                    "name": "orders",
                    "paths": ["src/orders"],
                    "public_api": ["src/orders/api.py"],
                    "depends_on": ["core", "billing"],
                    "invariants": ["Orders require idempotency keys."],
                    "resources": ["db:orders_test"],
                    "ubiquitous_language": {},
                },
            ],
        }
        _write_file(root, "magi_contexts.json", json.dumps(context_map_data, indent=2))
        _write_file(root, "src/core/__init__.py", "")
        _write_file(root, "src/core/public.py", "CURRENCY = 'USD'\n")
        _write_file(root, "src/core/internal.py", "SECRET = 1\n")

        _write_file(root, "src/billing/__init__.py", "")
        _write_file(
            root,
            "src/billing/api.py",
            "from core.public import CURRENCY\n\ndef charge():\n    return CURRENCY\n",
        )
        _write_file(root, "src/billing/internal.py", "def _private_ledger():\n    return 42\n")

        _write_file(root, "src/orders/__init__.py", "")
        _write_file(
            root,
            "src/orders/api.py",
            "from billing.api import charge\nfrom core.public import CURRENCY\n",
        )
        return ddd.load_context_map(root)

    def test_clean_imports_produce_zero_violations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmap = self._build_sample_repo(root)
            violations = ddd.check_python_boundaries(root, cmap)
            self.assertEqual(violations, [])

    def test_forbidden_dependency_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmap = self._build_sample_repo(root)
            # core is NOT allowed to depend on billing.
            _write_file(
                root,
                "src/core/public.py",
                "from billing.api import charge\nCURRENCY = 'USD'\n",
            )
            violations = ddd.check_python_boundaries(root, cmap)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0]["kind"], "forbidden_dependency")
            self.assertEqual(violations[0]["source_context"], "core")
            self.assertEqual(violations[0]["target_context"], "billing")

    def test_non_public_api_violation_detected_for_absolute_and_relative_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmap = self._build_sample_repo(root)
            # orders MAY depend on billing, but ONLY via src/billing/api.py.
            _write_file(
                root,
                "src/orders/service.py",
                "from billing import internal\nfrom ..billing.internal import _private_ledger\n",
            )
            violations = ddd.check_python_boundaries(root, cmap)
            self.assertEqual(len(violations), 2)
            self.assertTrue(all(v["kind"] == "non_public_api" for v in violations))
            self.assertTrue(
                all(v["target_file"] == "src/billing/internal.py" for v in violations)
            )


class TestEcosystemInteropAndPreflight(unittest.TestCase):
    """Verify beads JSONL parsing, external tool detection, check, and preflight."""

    def test_beads_jsonl_parsing_unblocked_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            beads_lines = [
                json.dumps({"id": "bd-1", "title": "Closed blocker", "status": "closed", "priority": 1}),
                json.dumps({"id": "bd-2", "title": "Open blocker", "status": "open", "priority": 0}),
                json.dumps(
                    {
                        "id": "bd-3",
                        "title": "Blocked by bd-2",
                        "status": "open",
                        "priority": 1,
                        "dependencies": [{"depends_on_id": "bd-2", "type": "blocks"}],
                    }
                ),
                json.dumps(
                    {
                        "id": "bd-4",
                        "title": "Unblocked because bd-1 closed",
                        "status": "open",
                        "priority": 1,
                        "dependencies": [{"depends_on_id": "bd-1", "type": "blocks"}],
                    }
                ),
                json.dumps({"id": "bd-5", "title": "Already in progress", "status": "in_progress", "priority": 1}),
                "not valid json line",
            ]
            _write_file(root, ".beads/issues.jsonl", "\n".join(beads_lines) + "\n")

            ready = ddd.read_ready_beads(root)
            self.assertEqual([b["id"] for b in ready], ["bd-2", "bd-4"])

            detected = ddd.detect_external_tools(root)
            self.assertTrue(detected["beads"]["available"])
            self.assertFalse(detected["tach"]["config_found"])
            self.assertFalse(detected["depcruise"]["config_found"])

    def test_run_ddd_check_with_mocked_tach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_file(
                root,
                "magi_contexts.json",
                json.dumps(
                    {
                        "schema": 1,
                        "contexts": [{"name": "core", "paths": ["src/core"], "depends_on": []}],
                    }
                ),
            )
            _write_file(root, "tach.toml", "source_roots = ['src']\n")
            _write_file(root, ".dependency-cruiser.json", "{}\n")

            fake_proc = subprocess.CompletedProcess(
                args=["/usr/bin/tach", "check"],
                returncode=0,
                stdout="All modules validated!\n",
                stderr="",
            )
            with mock.patch("pact.ddd.shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "tach" else None):
                with mock.patch("pact.ddd.subprocess.run", return_value=fake_proc) as mock_run:
                    result = ddd.run_ddd_check(root, run_external=True)
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["contexts_count"], 1)
                    self.assertEqual(result["violations"], [])
                    self.assertEqual(result["beads_ready_count"], 0)
                    self.assertEqual(result["external_checks"][0]["tool"], "tach")
                    self.assertTrue(result["external_checks"][0]["ran"])
                    # Ensure shell=False was enforced.
                    _, kwargs = mock_run.call_args
                    self.assertFalse(kwargs.get("shell", False))
                    self.assertEqual(kwargs.get("timeout"), ddd.EXTERNAL_TOOL_TIMEOUT_SECONDS)

    def test_preflight_compact_json_and_claims_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_file(
                root,
                "magi_contexts.json",
                json.dumps(
                    {
                        "schema": 1,
                        "contexts": [
                            {
                                "name": "billing",
                                "paths": ["src/billing"],
                                "invariants": ["Ledger entries are append-only."],
                                "resources": ["db:billing_test"],
                            }
                        ],
                    }
                ),
            )
            _write_file(
                root,
                "board/claims.json",
                json.dumps(
                    {
                        "schema": 1,
                        "claims": {
                            "src/billing/api.py": {
                                "seat_id": 2,
                                "expires_at": "2099-01-01T00:00:00Z",
                            }
                        },
                    }
                ),
            )
            # Create 7 ready beads to verify preflight caps output at 5.
            beads = [
                json.dumps({"id": f"bd-{i}", "title": f"Task {i}", "status": "open", "priority": i % 3})
                for i in range(1, 8)
            ]
            _write_file(root, ".beads/issues.jsonl", "\n".join(beads) + "\n")

            pf = ddd.preflight(root, paths=["src/billing/api.py"])
            self.assertEqual(pf["contexts"], ["billing"])
            self.assertEqual(pf["invariants"], ["Ledger entries are append-only."])
            self.assertEqual(pf["resources"], ["db:billing_test"])
            self.assertEqual(len(pf["beads_ready"]), 5)
            self.assertEqual(pf["active"]["claims_count"], 1)
            self.assertEqual(pf["active"]["matching_claims"][0]["seat_id"], 2)

            # Verify compact serialized payload stays lean (~100-150 tokens).
            serialized = json.dumps(pf, separators=(",", ":"), sort_keys=True)
            self.assertLess(len(serialized), 650)


class TestCliRoundTrip(unittest.TestCase):
    """Verify `python3 -m pact.ddd {init,check,preflight} --json` end-to-end."""

    def test_cli_init_check_preflight_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_file(root, "src/core/__init__.py", "")
            _write_file(root, "src/core/mod.py", "X = 1\n")

            # 1. init --json
            p_init = subprocess.run(
                [sys.executable, "-m", "pact.ddd", "init", "--root", str(root), "--json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)
            init_payload = json.loads(p_init.stdout)
            self.assertTrue(init_payload["ok"])

            # 2. check --json
            p_check = subprocess.run(
                [sys.executable, "-m", "pact.ddd", "check", "--root", str(root), "--json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_check.returncode, 0, msg=p_check.stderr)
            check_payload = json.loads(p_check.stdout)
            self.assertTrue(check_payload["ok"])
            self.assertEqual(check_payload["contexts_count"], 1)
            self.assertEqual(check_payload["violations"], [])

            # 3. preflight --paths --json
            p_pre = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pact.ddd",
                    "preflight",
                    "--root",
                    str(root),
                    "--paths",
                    "src/core/mod.py",
                    "--json",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_pre.returncode, 0, msg=p_pre.stderr)
            pre_payload = json.loads(p_pre.stdout)
            self.assertEqual(pre_payload["contexts"], ["core"])
            self.assertEqual(pre_payload["beads_ready"], [])


if __name__ == "__main__":
    unittest.main()
