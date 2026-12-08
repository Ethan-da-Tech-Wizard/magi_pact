#!/usr/bin/env python3
"""
enki_cross_os_guard.py — Pre-Push Cross-OS Portability & macOS Symlink-TMPDIR Guard.

Purpose:
    Tests that pass on Arch Linux can still break on macOS or Windows CI runners
    because:
      1. macOS symlinks ``/var -> /private/var``, so ``tempfile.TemporaryDirectory()``
         returns an unresolved ``/var/folders/...`` path while ``Path.resolve()``
         returns ``/private/var/folders/...`` — crashing ``path.relative_to(root)``!
      2. Windows uses backslashes (``\\``), so ``str(path.relative_to(root))``
         fails equality checks expecting POSIX ``a/b.py`` paths.
      3. Windows lacks POSIX-only stdlib modules (``fcntl``, ``termios``, ``pwd``,
         ``grp``, ``resource``, ``pty``); unconditional top-level imports crash CI.
      4. Hardcoded ``/home/<user>`` paths break on every other computer and runner.

    This pure-stdlib guard runs locally BEFORE ``git push`` (and is wired into
    ``scripts/magi_github_push_gate.py pre-push``) so ALL agents (cloud, local,
    and background daemons) catch Cross-OS traps in <0.3s on Linux!

Compatibility:
    - Python 3.9+ pure standard library.
    - Works in MAGI_0 (TWU_LLC), MAGI_1 (magi_pact), and any Git repository.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# POSIX-only stdlib modules that raise ModuleNotFoundError on Windows runners.
POSIX_ONLY_MODULES: set[str] = {"fcntl", "termios", "pwd", "grp", "resource", "pty"}

# Hardcoded user-home prefix pattern that breaks portability across boxes/CI.
HARDCODED_HOME_RE = re.compile(r"""(['"])(?:/home/[a-zA-Z0-9_.-]+|/Users/[a-zA-Z0-9_.-]+)""")


def list_changed_python_files(repo_root: Path) -> list[Path]:
    """
    Return changed/untracked Python files relative to ``origin/main`` (or ``HEAD~1``)
    so pre-push checks focus surgically on what the agent is about to push.
    """
    candidates: set[str] = set()
    cmds = (
        ["git", "diff", "--name-only", "origin/main..HEAD"],
        ["git", "diff", "--name-only", "HEAD"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    )
    for cmd in cmds:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    cleaned = line.strip()
                    if cleaned.endswith(".py"):
                        candidates.add(cleaned)
        except (OSError, subprocess.SubprocessError):
            continue

    paths = [repo_root / rel for rel in sorted(candidates) if (repo_root / rel).is_file()]
    return paths


def scan_python_file(path: Path, repo_root: Path) -> list[dict[str, Any]]:
    """
    Statically scan a single Python file for Cross-OS portability traps:
      - Unconditional top-level POSIX-only imports (breaks Windows CI).
      - Hardcoded ``/home/<user>`` or ``/Users/<user>`` string literals.
      - ``str(x.relative_to(y))`` without ``.as_posix()`` (breaks Windows path tests).
    """
    issues: list[dict[str, Any]] = []
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return issues

    rel_name = path.resolve().relative_to(repo_root.resolve()).as_posix()

    # Check 1: AST scan for unconditional top-level POSIX-only imports.
    try:
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod in POSIX_ONLY_MODULES:
                        issues.append(
                            {
                                "file": rel_name,
                                "line": node.lineno,
                                "code": "POSIX_ONLY_IMPORT",
                                "message": f"Unconditional top-level 'import {root_mod}' breaks Windows; wrap in try/except ImportError.",
                            }
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".")[0]
                if root_mod in POSIX_ONLY_MODULES:
                    issues.append(
                        {
                            "file": rel_name,
                            "line": node.lineno,
                            "code": "POSIX_ONLY_IMPORT",
                            "message": f"Unconditional top-level 'from {root_mod} import ...' breaks Windows; wrap in try/except ImportError.",
                        }
                    )
    except SyntaxError as exc:
        issues.append(
            {
                "file": rel_name,
                "line": exc.lineno or 1,
                "code": "SYNTAX_ERROR",
                "message": f"SyntaxError: {exc.msg}",
            }
        )
        return issues

    # Check 2 & 3: Line-level checks for hardcoded home paths and str(relative_to()).
    for idx, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if HARDCODED_HOME_RE.search(line) and "HARDCODED_HOME_RE" not in line and "test_" not in path.name:
            issues.append(
                {
                    "file": rel_name,
                    "line": idx,
                    "code": "HARDCODED_HOME_PATH",
                    "message": "Hardcoded /home/<user> or /Users/<user> path breaks other computers and CI runners.",
                }
            )
        if "str(" in line and ".relative_to(" in line and ".as_posix()" not in line and "test_" not in path.name and "``" not in line:
            issues.append(
                {
                    "file": rel_name,
                    "line": idx,
                    "code": "WIN_BACKSLASH_RELATIVE_TO",
                    "message": "Use .resolve().relative_to(root.resolve()).as_posix() instead of str(...relative_to(...)) for macOS/Windows safety.",
                }
            )

    return issues


def run_symlink_tmpdir_tests(
    repo_root: Path,
    test_files: Sequence[Path],
    timeout: int = 45,
) -> dict[str, Any]:
    """
    Simulate macOS's ``/var -> /private/var`` symlinked TMPDIR right on Linux!

    Creates ``<base>/real_tmp`` and a symlink ``<base>/symlink_tmp -> real_tmp``,
    then executes the target unittest files with ``TMPDIR=<base>/symlink_tmp``.
    Any code that mixes ``Path.resolve()`` with unresolved ``TemporaryDirectory()``
    fails immediately right here instead of failing later on GitHub macOS runners.
    """
    if not test_files:
        return {"ok": True, "ran": 0, "summary": "no changed test files to simulate", "errors": []}

    errors: list[str] = []
    ran = 0
    with tempfile.TemporaryDirectory(prefix="enki_macos_sim_") as base:
        base_path = Path(base).resolve()
        real_tmp = base_path / "private_var_tmp"
        real_tmp.mkdir()
        link_tmp = base_path / "var_tmp_link"
        try:
            link_tmp.symlink_to(real_tmp, target_is_directory=True)
        except OSError:
            # Windows without symlink privileges: gracefully skip symlink creation.
            return {"ok": True, "ran": 0, "summary": "symlink simulation unavailable on this OS", "errors": []}

        env = dict(os.environ)
        env["TMPDIR"] = str(link_tmp)
        env["TEMP"] = str(link_tmp)
        env["TMP"] = str(link_tmp)

        for tf in test_files:
            rel = tf.resolve().relative_to(repo_root.resolve()).as_posix()
            ran += 1
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "unittest", "-q", rel],
                cwd=str(repo_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
                errors.append(f"macOS symlink-TMPDIR test failed ({rel}): {' | '.join(tail)}")

    return {
        "ok": len(errors) == 0,
        "ran": ran,
        "summary": f"{ran} test file(s) passed under simulated macOS symlink TMPDIR" if not errors else f"{len(errors)}/{ran} failed under symlink TMPDIR",
        "errors": errors,
    }


def evaluate_cross_os_guard(
    repo_root: Path,
    explicit_files: Sequence[Path] | None = None,
    run_symlink_sim: bool = True,
) -> dict[str, Any]:
    """Run both static Cross-OS trap scanning and live macOS symlink-TMPDIR simulation."""
    resolved_root = repo_root.resolve()
    files = list(explicit_files) if explicit_files is not None else list_changed_python_files(resolved_root)

    static_issues: list[dict[str, Any]] = []
    for path in files:
        if path.is_file() and path.suffix == ".py":
            static_issues.extend(scan_python_file(path, resolved_root))

    test_files = [p for p in files if p.name.startswith("test_") and p.suffix == ".py"]
    sim_res = (
        run_symlink_tmpdir_tests(resolved_root, test_files)
        if run_symlink_sim
        else {"ok": True, "ran": 0, "summary": "skipped", "errors": []}
    )

    errors: list[str] = [
        f"{iss['file']}:{iss['line']} [{iss['code']}] {iss['message']}" for iss in static_issues
    ]
    errors.extend(sim_res.get("errors", []))
    ok = len(errors) == 0

    summary = (
        f"clean ({len(files)} file(s) scanned; {sim_res['summary']})"
        if ok
        else f"{len(errors)} cross-OS portability issue(s) found"
    )
    return {
        "ok": ok,
        "summary": summary,
        "files_scanned": len(files),
        "static_issues": static_issues,
        "symlink_sim": sim_res,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for enki_cross_os_guard."""
    parser = argparse.ArgumentParser(
        prog="enki_cross_os_guard.py",
        description="Catch macOS /var->/private/var symlink traps & Windows portability bugs locally before push.",
    )
    parser.add_argument("--repo", default=".", help="Target Git repository path.")
    parser.add_argument("--files", nargs="*", default=None, help="Optional explicit Python files to check.")
    parser.add_argument("--no-symlink-sim", action="store_true", help="Skip symlinked-TMPDIR test execution.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI entrypoint."""
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo).expanduser().resolve()
    explicit = [Path(f).expanduser().resolve() for f in args.files] if args.files else None
    result = evaluate_cross_os_guard(
        repo_root=repo_root,
        explicit_files=explicit,
        run_symlink_sim=not args.no_symlink_sim,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        badge = "PASS" if result["ok"] else "FAIL"
        print(f"[{badge}] enki_cross_os_guard ({result['summary']})")
        for err in result["errors"]:
            print(f"  ERROR: {err}")
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
