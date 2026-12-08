#!/usr/bin/env python3
# ==============================================================================
# MAGI_PACT — WORKTREE-SCOPED DDD & VERSIONED INTERFACE CONTRACT GATE
# ==============================================================================
# MODULE:        pact/worktree_gate.py
# LICENSE:       MIT (pure Python 3 stdlib, zero external dependencies)
# PURPOSE:       Closes the cross-module invariant gap in parallel Git worktree
#                multi-agent coding (inspired directly by community feedback on
#                DEV.to):
#                  1. Worktree Bounded-Context Scope Check: verifies every file
#                     touched in a linked worktree belongs to the seat's allowed
#                     DDD bounded-context path prefixes.
#                  2. Versioned Interface Contract Verifier: parses target Python
#                     modules via stdlib `ast` and verifies every declared
#                     exported symbol (`functions` with required parameter names,
#                     `classes`, and versioned `domain_events` schemas) remains
#                     intact before merge — preventing Agent A from silently
#                     breaking Agent B's contract even on disjoint files!
#                  3. Cross-Platform CI Safe: zero POSIX-only imports (`fcntl`
#                     not used), runs identically on Ubuntu, macOS, and Windows.
# ==============================================================================
"""Worktree-scoped DDD & versioned interface contract gate (pure stdlib)."""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECEIPT_SCHEMA = "magi_pact.worktree_gate.v1"


# ------------------------------------------------------------------------------
# Git Worktree Diff Discovery (Cross-Platform)
# ------------------------------------------------------------------------------


def list_changed_files(repo_root: Path, base_ref: str = "HEAD") -> list[str]:
    """Return sorted POSIX relative paths of modified/untracked files in a worktree."""
    changed: set[str] = set()
    cmds = (
        ["git", "-C", str(repo_root), "diff", "--name-only", base_ref],
        ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard"],
    )
    for cmd in cmds:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                clean = line.strip().replace("\\", "/")
                if clean:
                    changed.add(clean)
    return sorted(changed)


# ------------------------------------------------------------------------------
# 1. Bounded-Context Path Scope Guard
# ------------------------------------------------------------------------------


def check_worktree_scope(
    changed_files: Sequence[str],
    allowed_prefixes: Sequence[str],
) -> list[str]:
    """Verify every changed file falls within at least one allowed DDD prefix.

    Returns a list of scope violation strings (empty list = 0 violations).
    """
    norm_prefixes = [p.strip().replace("\\", "/").rstrip("/") for p in allowed_prefixes if p.strip()]
    if not norm_prefixes:
        return []
    violations: list[str] = []
    for rel in changed_files:
        norm = rel.strip().replace("\\", "/")
        if not any(norm == pref or norm.startswith(pref + "/") for pref in norm_prefixes):
            violations.append(
                f"Scope violation: '{norm}' is outside allowed bounded contexts {norm_prefixes}"
            )
    return violations


# ------------------------------------------------------------------------------
# 2. Versioned Interface Contract & Domain-Event Schema Verifier (AST-Backed)
# ------------------------------------------------------------------------------


def _extract_module_symbols(py_path: Path) -> tuple[dict[str, list[str]], set[str]]:
    """Parse a Python file via stdlib AST and extract top-level functions and classes.

    Returns ``(functions_to_arg_names, class_names)``.
    """
    tree = ast.parse(py_path.read_text(encoding="utf-8", errors="replace"), filename=str(py_path))
    funcs: dict[str, list[str]] = {}
    classes: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs]
            funcs[node.name] = args
        elif isinstance(node, ast.ClassDef):
            classes.add(node.name)
    return funcs, classes


def verify_interface_contracts(
    repo_root: Path,
    contract_manifest: dict[str, Any],
) -> list[str]:
    """Verify all versioned exported symbols & domain-event schemas in ``contract_manifest``.

    Expected manifest shape:
      {
        "schema_version": "1.0",
        "contracts": [
          {
            "module": "pact/foo.py",
            "version": "1.0",
            "functions": {"my_func": ["arg1", "arg2"]},
            "classes": ["MyRecord"]
          }
        ],
        "domain_events": [
          {"name": "worktree.merged", "version": "1.0", "required_fields": ["seat", "sha"]}
        ]
      }
    """
    violations: list[str] = []
    root = repo_root.resolve()

    if not contract_manifest.get("schema_version"):
        violations.append("Contract manifest missing required top-level 'schema_version'.")

    for item in contract_manifest.get("contracts") or []:
        mod_rel = str(item.get("module") or "").strip().replace("\\", "/")
        ver = str(item.get("version") or "unversioned")
        if not mod_rel:
            violations.append("Contract entry missing 'module' path.")
            continue
        mod_path = (root / mod_rel).resolve()
        if not mod_path.is_file():
            violations.append(f"Contract v{ver} broken: module '{mod_rel}' not found.")
            continue
        try:
            funcs, classes = _extract_module_symbols(mod_path)
        except SyntaxError as exc:
            violations.append(f"Contract v{ver} broken: SyntaxError in '{mod_rel}' line {exc.lineno}.")
            continue

        # Verify every promised function and its required parameter names exist.
        for fn_name, req_args in (item.get("functions") or {}).items():
            if fn_name not in funcs:
                violations.append(f"Contract v{ver} broken: missing function '{fn_name}' in '{mod_rel}'.")
                continue
            missing_args = [a for a in req_args if a not in funcs[fn_name]]
            if missing_args:
                violations.append(
                    f"Contract v{ver} broken: '{mod_rel}:{fn_name}' missing required args {missing_args} "
                    f"(found {funcs[fn_name]})."
                )

        # Verify every promised class exists.
        for cls_name in item.get("classes") or []:
            if cls_name not in classes:
                violations.append(f"Contract v{ver} broken: missing class '{cls_name}' in '{mod_rel}'.")

    # Verify domain-event schemas declare a version and non-empty required_fields.
    for ev in contract_manifest.get("domain_events") or []:
        ev_name = str(ev.get("name") or "").strip()
        ev_ver = str(ev.get("version") or "").strip()
        req_fields = ev.get("required_fields") or []
        if not ev_name or not ev_ver or not isinstance(req_fields, list) or not req_fields:
            violations.append(
                f"Invalid domain_event schema entry: {ev!r} (requires name, version, non-empty required_fields)."
            )

    return violations


def _major_version(version_str: str) -> str:
    """Extract the major version token (e.g. '1.2' -> '1', 'v2.0' -> '2')."""
    cleaned = version_str.strip().lstrip("vV")
    return cleaned.split(".")[0] if cleaned else ""


def verify_schema_compatibility(
    baseline_manifest: dict[str, Any],
    candidate_manifest: dict[str, Any],
) -> list[str]:
    """
    Validate backward-compatibility of versioned ``domain_events`` between a
    baseline contract manifest and a candidate manifest (inspired by DEV.to DDD
    community feedback).

    Rules enforced when major version is unchanged:
      - Deleting an existing domain event is a breaking change.
      - Removing any existing ``required_fields`` entry is a breaking change.
      - Adding a NEW ``required_fields`` entry without bumping major version is breaking.
      - Changing an existing field's type in ``field_types`` is a breaking change.
      - Adding new ``optional_fields`` on the same major version is ALLOWED.
    """
    violations: list[str] = []
    base_events = {
        str(ev.get("name") or "").strip(): ev
        for ev in (baseline_manifest.get("domain_events") or [])
        if str(ev.get("name") or "").strip()
    }
    cand_events = {
        str(ev.get("name") or "").strip(): ev
        for ev in (candidate_manifest.get("domain_events") or [])
        if str(ev.get("name") or "").strip()
    }

    for name, base_ev in base_events.items():
        if name not in cand_events:
            violations.append(f"Schema compatibility broken: domain event '{name}' was removed.")
            continue

        cand_ev = cand_events[name]
        base_ver = str(base_ev.get("version") or "").strip()
        cand_ver = str(cand_ev.get("version") or "").strip()
        # A major version bump explicitly signals an intentional breaking contract.
        if _major_version(base_ver) != _major_version(cand_ver):
            continue

        base_req = set(base_ev.get("required_fields") or [])
        cand_req = set(cand_ev.get("required_fields") or [])
        removed = sorted(base_req - cand_req)
        added = sorted(cand_req - base_req)
        if removed:
            violations.append(
                f"Schema compatibility broken ({name} v{cand_ver}): removed required field(s) {removed}."
            )
        if added:
            violations.append(
                f"Schema compatibility broken ({name} v{cand_ver}): added required field(s) {added} "
                f"without a major version bump."
            )

        base_types = base_ev.get("field_types") or {}
        cand_types = cand_ev.get("field_types") or {}
        for field, old_type in base_types.items():
            if field in cand_types and cand_types[field] != old_type:
                violations.append(
                    f"Schema compatibility broken ({name} v{cand_ver}): field '{field}' changed type "
                    f"from '{old_type}' to '{cand_types[field]}'."
                )

    return violations


# ------------------------------------------------------------------------------
# Unified Worktree Gate Evaluator & CLI
# ------------------------------------------------------------------------------


def evaluate_worktree_gate(
    repo_root: Path,
    allowed_prefixes: Sequence[str] = (),
    contract_manifest: dict[str, Any] | None = None,
    base_ref: str = "HEAD",
    baseline_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run scope + versioned contract + schema compatibility checks and emit a JSON receipt."""
    changed = list_changed_files(repo_root, base_ref=base_ref)
    scope_violations = check_worktree_scope(changed, allowed_prefixes)
    contract_violations = (
        verify_interface_contracts(repo_root, contract_manifest)
        if contract_manifest is not None
        else []
    )
    schema_violations = (
        verify_schema_compatibility(baseline_manifest, contract_manifest)
        if baseline_manifest is not None and contract_manifest is not None
        else []
    )
    all_ok = not scope_violations and not contract_violations and not schema_violations
    return {
        "schema": RECEIPT_SCHEMA,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "repo": str(repo_root.resolve()),
        "changed_files": changed,
        "scope_violations": scope_violations,
        "contract_violations": contract_violations,
        "schema_violations": schema_violations,
        "verdict": "PASS" if all_ok else "FAIL",
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``pact/worktree_gate.py``."""
    parser = argparse.ArgumentParser(
        prog="worktree_gate.py",
        description="Worktree-scoped DDD & versioned interface contract gate.",
    )
    parser.add_argument("--repo", default=".", help="Path to git worktree root.")
    parser.add_argument("--allow", action="append", default=[], help="Allowed DDD path prefix (repeatable).")
    parser.add_argument("--contracts", help="Optional JSON file declaring versioned interface contracts.")
    parser.add_argument("--baseline-contracts", help="Optional baseline JSON manifest for schema compatibility checks.")
    parser.add_argument("--base", default="HEAD", help="Git ref to diff against (default: HEAD).")
    args = parser.parse_args(argv)

    manifest = (
        json.loads(Path(args.contracts).read_text(encoding="utf-8"))
        if args.contracts
        else None
    )
    baseline = (
        json.loads(Path(args.baseline_contracts).read_text(encoding="utf-8"))
        if args.baseline_contracts
        else None
    )
    receipt = evaluate_worktree_gate(
        repo_root=Path(args.repo),
        allowed_prefixes=args.allow,
        contract_manifest=manifest,
        base_ref=args.base,
        baseline_manifest=baseline,
    )
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
