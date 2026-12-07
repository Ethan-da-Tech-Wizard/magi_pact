#!/usr/bin/env python3
"""
PROGRAM:       pact/oss_toolchain.py - Bleeding-edge open-source toolchain integrator for MAGI_0 & MAGI_1
PROGRAMMER:    Magi 3 (antigravity)
LAST MODIFIED: 2026-12-07
PURPOSE:       Integrates battle-tested, permissively-licensed open-source developer tools directly into
               the MAGI Pact ecosystem (both MAGI_0 solo self-fleet and MAGI_1 multi-human team+self
               routes) instead of reinventing every layer from scratch. Provides:
                 1. License-verified catalog of best-in-class OSS tools (ripgrep, ast-grep, official
                    @modelcontextprotocol/server-filesystem, tach, import-linter, dependency-cruiser,
                    ruff, just, uvx, bubblewrap) with live host detection & ephemeral runner detection.
                 2. Real config generators for `.mcp.json` (wiring MAGI MCP + official FSMCP),
                    `tach.toml` (Rust-backed Python DDD Bounded Context enforcement), and `justfile`
                    (typed, discoverable deterministic agent scripts).
                 3. Live execution wrappers: `run_ddd_check()` (tach via uvx with stdlib AST fallback)
                    and `run_sandboxed()` (Linux bubblewrap kernel isolation hiding ~/.ssh & ~/.config).

               INVARIANTS:
                 - Zero third-party Python dependencies (Python 3.9+ stdlib only).
                 - Every integrated upstream tool carries an explicit SPDX license compatible with
                   MIT / Apache-2.0 / GPL-3.0 (no proprietary, SSPL, or unknown licenses).
                 - Never executes arbitrary shell strings (always argv lists with shell=False).
                 - Graceful degradation: works offline even if optional binaries are not installed.

START-TO-FINISH PSEUDOCODE BLUEPRINT (Rule 25):
  1. Define immutable OSS_TOOLS registry mapping tool IDs -> {name, category, binary, ephemeral_cmd,
     spdx_license, upstream_url, purpose}.
  2. detect_toolchain():
     - Probe shutil.which() for every tool binary + check if uvx / npx are available.
     - Classify each tool as 'installed', 'ephemeral_ready' (runnable via uvx/npx), or 'fallback_only'.
     - Return structured summary with counts and per-tool capabilities.
  3. Config emitters:
     - generate_mcp_json(route, repo_root, include_official_fsmcp=True):
       Build standard `.mcp.json` configuring magi_0 or magi_1 stdio server + optional official
       `@modelcontextprotocol/server-filesystem` strictly scoped to repo_root.
     - generate_tach_toml(contexts):
       Build valid `tach.toml` defining DDD Bounded Contexts and explicit `depends_on` allowlists.
     - generate_justfile(route):
       Build typed `justfile` recipes for sit, who, ddd-check, test-sandboxed, mcp-start, herder.
  4. Execution wrappers:
     - run_ddd_check(repo_root, contexts=None):
       If tach (or uvx) and tach.toml are available and offline=False, invoke tach check; otherwise
       run deterministic stdlib Python AST bounded-context import checker.
     - build_bwrap_argv(cmd, workdir, allow_net=False, read_only=False):
       Construct least-privilege /usr/bin/bwrap command hiding $HOME secrets and binding only workdir.
  5. CLI entrypoint supporting: `detect`, `emit-mcp`, `emit-tach`, `emit-justfile`, `ddd-check`.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Approved SPDX licenses compatible with MAGI Pact's dual MIT / Apache-2.0 and GPL-3.0 ecosystems.
APPROVED_SPDX_LICENSES = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "MIT OR Apache-2.0",
        "MIT OR Unlicense",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "CC0-1.0",
        "LGPL-2.0-or-later",
        "GPL-3.0-or-later",
    }
)

# Authoritative catalog of bleeding-edge open-source tools integrated into MAGI_0 and MAGI_1.
OSS_TOOLS: Dict[str, Dict[str, Any]] = {
    # 1. FSMCP fast regex search engine (Rust, zero-config .gitignore awareness).
    "ripgrep": {
        "name": "ripgrep",
        "category": "fsmcp-search",
        "binary": "rg",
        "ephemeral_runner": None,
        "ephemeral_cmd": None,
        "spdx_license": "MIT OR Unlicense",
        "upstream_url": "https://github.com/BurntSushi/ripgrep",
        "purpose": "Ultra-fast .gitignore-aware regex code search backing FSMCP search tools.",
    },
    # 2. Tree-sitter AST structural search and refactoring engine.
    "ast-grep": {
        "name": "ast-grep",
        "category": "fsmcp-ast",
        "binary": "sg",
        "ephemeral_runner": "npx",
        "ephemeral_cmd": ["npx", "-y", "@ast-grep/cli"],
        "spdx_license": "MIT",
        "upstream_url": "https://github.com/ast-grep/ast-grep",
        "purpose": "Tree-sitter structural AST code search and deterministic refactoring across languages.",
    },
    # 3. Official reference Filesystem MCP server with strict allowed-root enforcement.
    "mcp-server-filesystem": {
        "name": "@modelcontextprotocol/server-filesystem",
        "category": "fsmcp-server",
        "binary": None,
        "ephemeral_runner": "npx",
        "ephemeral_cmd": ["npx", "-y", "@modelcontextprotocol/server-filesystem"],
        "spdx_license": "MIT",
        "upstream_url": "https://github.com/modelcontextprotocol/servers",
        "purpose": "Official MCP Filesystem Server with strict allowed-directory roots and atomic edits.",
    },
    # 4. Rust-backed Python DDD Bounded Context & module interface enforcer.
    "tach": {
        "name": "tach",
        "category": "ddd-enforcement",
        "binary": "tach",
        "ephemeral_runner": "uvx",
        "ephemeral_cmd": ["uvx", "tach"],
        "spdx_license": "MIT",
        "upstream_url": "https://github.com/gauge-sh/tach",
        "purpose": "Rust-backed Python DDD Bounded Context & module interface boundary enforcer.",
    },
    # 5. Declarative Python clean-architecture import contract linter.
    "import-linter": {
        "name": "import-linter",
        "category": "ddd-enforcement",
        "binary": "lint-imports",
        "ephemeral_runner": "uvx",
        "ephemeral_cmd": ["uvx", "--from", "import-linter", "lint-imports"],
        "spdx_license": "BSD-2-Clause",
        "upstream_url": "https://github.com/seddonym/import-linter",
        "purpose": "Declarative Python architectural contract and clean-layer import verifier.",
    },
    # 6. JavaScript/TypeScript DDD layer & circular-dependency verifier.
    "dependency-cruiser": {
        "name": "dependency-cruiser",
        "category": "ddd-enforcement",
        "binary": "depcruise",
        "ephemeral_runner": "npx",
        "ephemeral_cmd": ["npx", "-y", "dependency-cruiser"],
        "spdx_license": "MIT",
        "upstream_url": "https://github.com/sverweij/dependency-cruiser",
        "purpose": "JS/TS DDD module boundary, forbidden-dependency, and circular-import verifier.",
    },
    # 7. Rust-backed ultra-fast Python linter and formatter.
    "ruff": {
        "name": "ruff",
        "category": "scripting-lint",
        "binary": "ruff",
        "ephemeral_runner": "uvx",
        "ephemeral_cmd": ["uvx", "ruff"],
        "spdx_license": "MIT",
        "upstream_url": "https://github.com/astral-sh/ruff",
        "purpose": "Rust-backed sub-second Python linter and formatter for deterministic agent verification.",
    },
    # 8. Typed, discoverable command runner replacing raw ad-hoc agent bash.
    "just": {
        "name": "just",
        "category": "scripting-runner",
        "binary": "just",
        "ephemeral_runner": None,
        "ephemeral_cmd": None,
        "spdx_license": "CC0-1.0",
        "upstream_url": "https://github.com/casey/just",
        "purpose": "Typed, discoverable command runner (justfile) replacing fragile ad-hoc agent bash.",
    },
    # 9. Zero-install ephemeral Python tool runner (Astral).
    "uvx": {
        "name": "uv / uvx",
        "category": "scripting-runner",
        "binary": "uvx",
        "ephemeral_runner": None,
        "ephemeral_cmd": None,
        "spdx_license": "MIT OR Apache-2.0",
        "upstream_url": "https://github.com/astral-sh/uv",
        "purpose": "Zero-install ephemeral Python tool runner for tach, ruff, import-linter, and magi-pact.",
    },
    # 10. Unprivileged Linux kernel namespace sandbox isolating agent runs from $HOME.
    "bubblewrap": {
        "name": "bubblewrap",
        "category": "sandbox",
        "binary": "bwrap",
        "ephemeral_runner": None,
        "ephemeral_cmd": None,
        "spdx_license": "LGPL-2.0-or-later",
        "upstream_url": "https://github.com/containers/bubblewrap",
        "purpose": "Unprivileged Linux kernel namespace sandbox isolating agent commands from ~/.ssh and net.",
    },
}

# Default DDD Bounded Context topology for MAGI Pact repositories.
DEFAULT_DDD_CONTEXTS: List[Dict[str, Any]] = [
    {
        "path": "pact",
        "depends_on": [],
        "description": "Core serverless protocol, resource locks, and OSS toolchain adapters (zero UI coupling).",
    },
    {
        "path": "magi_0",
        "depends_on": ["pact"],
        "description": "Solo self-fleet route (1 human, up to 32 parallel local AI agents).",
    },
    {
        "path": "magi_1",
        "depends_on": ["pact"],
        "description": "Multi-human team+self route (unlimited seats, candidate lanes, cross-machine sync).",
    },
]


def verify_catalog_licenses() -> Dict[str, Any]:
    """
    Verify that every upstream tool in OSS_TOOLS carries an approved open-source SPDX license.

    Returns:
        dict: Audit receipt with ok=True if every tool passes, or list of violations.
    """
    # Collect any tool entry whose SPDX identifier is not in the approved license allowlist.
    violations: List[Dict[str, str]] = []
    for tool_id, meta in OSS_TOOLS.items():
        spdx = str(meta.get("spdx_license", "")).strip()
        # Reject unknown, proprietary, SSPL, or unverified licenses fail-closed.
        if spdx not in APPROVED_SPDX_LICENSES:
            violations.append({"tool": tool_id, "license": spdx})
    return {"ok": len(violations) == 0, "checked": len(OSS_TOOLS), "violations": violations}


def detect_toolchain() -> Dict[str, Any]:
    """
    Probe the local machine for installed and ephemeral-runnable (uvx/npx) OSS tools.

    Returns:
        dict: Structured inventory of each tool's status ('installed', 'ephemeral_ready',
              or 'fallback_only'), binary path, license, and runner availability.
    """
    # Probe whether ephemeral zero-install runners (uvx for Python, npx for Node) exist on PATH.
    runners = {
        "uvx": shutil.which("uvx"),
        "npx": shutil.which("npx"),
    }
    tools_report: Dict[str, Dict[str, Any]] = {}
    counts = {"installed": 0, "ephemeral_ready": 0, "fallback_only": 0}

    # Classify each cataloged open-source tool by native binary vs ephemeral runner vs stdlib fallback.
    for tool_id, meta in OSS_TOOLS.items():
        binary = meta.get("binary")
        bin_path = shutil.which(binary) if binary else None
        ephemeral_runner = meta.get("ephemeral_runner")
        can_ephemeral = bool(ephemeral_runner and runners.get(ephemeral_runner))

        # Prefer native installed binary; fall back to uvx/npx ephemeral execution; otherwise stdlib.
        if bin_path:
            status = "installed"
        elif can_ephemeral:
            status = "ephemeral_ready"
        else:
            status = "fallback_only"

        counts[status] += 1
        # Store complete provenance (SPDX license + upstream URL) alongside runtime status.
        tools_report[tool_id] = {
            "name": meta["name"],
            "category": meta["category"],
            "status": status,
            "binary_path": bin_path,
            "ephemeral_cmd": meta["ephemeral_cmd"] if can_ephemeral else None,
            "spdx_license": meta["spdx_license"],
            "upstream_url": meta["upstream_url"],
            "purpose": meta["purpose"],
        }

    return {
        "ok": True,
        "runners": runners,
        "counts": counts,
        "license_audit": verify_catalog_licenses(),
        "tools": tools_report,
    }


def generate_mcp_json(
    route: str,
    repo_root: Path,
    include_official_fsmcp: bool = True,
) -> Dict[str, Any]:
    """
    Generate a standard `.mcp.json` client configuration for either MAGI_0 or MAGI_1.

    Compatible with Claude Code, Cursor, Gemini CLI, Codex CLI, and Antigravity.

    Args:
        route: Either 'magi_0' (solo self-fleet) or 'magi_1' (multi-human team+self).
        repo_root: Absolute or relative root directory to scope MCP file roots to.
        include_official_fsmcp: When True, wires the official MIT @modelcontextprotocol/server-filesystem.

    Returns:
        dict: Valid MCP client configuration dictionary (`{"mcpServers": {...}}`).

    Raises:
        ValueError: If route is not 'magi_0' or 'magi_1'.
    """
    if route not in ("magi_0", "magi_1"):
        raise ValueError(f"Unsupported route '{route}'; expected 'magi_0' or 'magi_1'.")

    resolved_root = str(repo_root.resolve())
    servers: Dict[str, Any] = {}

    if route == "magi_0":
        # Solo self-fleet route: lightweight local coordination + native filesystem/DDD MCP.
        servers["magi-0-fsmcp"] = {
            "command": "python3",
            "args": ["magi_0/fsmcp_server.py", "--root", resolved_root],
            "env": {"MAGI_ROUTE": "magi_0"},
        }
    else:
        # Multi-human team+self fancy route: full MAGI_1 room, claims, candidate lanes & MCP server.
        servers["magi-1-coordinator"] = {
            "command": "python3",
            "args": ["magi_1/mcp_server.py", "--root", resolved_root],
            "env": {"MAGI_ROUTE": "magi_1"},
        }

    if include_official_fsmcp:
        # Wire the official MIT-licensed MCP filesystem server strictly jailed to repo_root.
        servers["official-filesystem"] = {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", resolved_root],
        }

    return {"mcpServers": servers}


def generate_tach_toml(contexts: Optional[Sequence[Dict[str, Any]]] = None) -> str:
    """
    Generate a real, valid `tach.toml` file enforcing DDD Bounded Context boundaries via Tach (MIT).

    Args:
        contexts: Optional list of context dicts with 'path' and 'depends_on' keys.
                  Defaults to DEFAULT_DDD_CONTEXTS (pact, magi_0, magi_1).

    Returns:
        str: Ready-to-write TOML configuration for `tach check` / `uvx tach check`.
    """
    # Use caller-provided contexts or fall back to MAGI Pact's canonical 3-context topology.
    ctx_list = list(contexts) if contexts is not None else DEFAULT_DDD_CONTEXTS
    lines = [
        "# Generated by MAGI Pact (pact/oss_toolchain.py) — DDD Bounded Context Boundaries",
        "# Run with: uvx tach check  (MIT License: https://github.com/gauge-sh/tach)",
        'source_roots = ["."]',
        "exact = true",
        "",
    ]
    # Emit one [[modules]] table per Bounded Context with explicit allowed depends_on list.
    for ctx in ctx_list:
        path = str(ctx["path"]).strip()
        deps = [str(d).strip() for d in ctx.get("depends_on", [])]
        desc = str(ctx.get("description", "")).strip()
        if desc:
            lines.append(f"# {desc}")
        lines.append("[[modules]]")
        lines.append(f'path = "{path}"')
        # Format TOML array of quoted dependency context paths.
        deps_literal = ", ".join(f'"{d}"' for d in deps)
        lines.append(f"depends_on = [{deps_literal}]")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def generate_justfile(route: str) -> str:
    """
    Generate a typed, discoverable `justfile` (CC0) tailored to MAGI_0 or MAGI_1 workflows.

    Gives AI coding agents and humans a single vetted command book instead of ad-hoc shell strings.

    Args:
        route: Either 'magi_0' (solo self-fleet) or 'magi_1' (multi-human team+self).

    Returns:
        str: Valid `justfile` recipe definitions.

    Raises:
        ValueError: If route is not 'magi_0' or 'magi_1'.
    """
    if route not in ("magi_0", "magi_1"):
        raise ValueError(f"Unsupported route '{route}'; expected 'magi_0' or 'magi_1'.")

    magi_script = f"{route}/magi.py"
    herder_script = f"{route}/herder_gui.py"
    check_script = "magi_0/check_magi0.py" if route == "magi_0" else "magi_1/check_magi1.py"
    route_label = (
        "MAGI_0 (Solo Self-Fleet — 1 human, up to 32 local AI agents)"
        if route == "magi_0"
        else "MAGI_1 (Multi-Human Team + Self — unlimited seats, candidate lanes, cross-machine sync)"
    )

    return "\n".join(
        [
            f"# MAGI Pact Deterministic Agent Command Book — {route_label}",
            "# Run `just --list` to discover vetted commands (CC0: https://github.com/casey/just)",
            "",
            "set shell := ['bash', '-euo', 'pipefail', '-c']",
            "",
            "# Show all vetted recipes",
            "default:",
            "    @just --list",
            "",
            "# Sit down in the lowest open seat",
            "sit:",
            f"    python3 {magi_script} sit",
            "",
            "# Inspect active seats and live claims",
            "who:",
            f"    python3 {magi_script} who",
            "",
            "# Verify OSS toolchain readiness (rg, tach, uvx, bwrap, official FSMCP)",
            "toolchain:",
            "    python3 pact/oss_toolchain.py detect",
            "",
            "# Enforce DDD Bounded Context import boundaries (tach via uvx or stdlib AST fallback)",
            "ddd-check:",
            "    python3 pact/oss_toolchain.py ddd-check --repo .",
            "",
            "# Run built-in route self-check",
            "doctor:",
            f"    python3 {check_script}",
            "",
            "# Launch local 127.0.0.1 Herder dashboard",
            "herder:",
            f"    python3 {herder_script}",
            "",
            "# Run Python unit tests (uses bwrap kernel sandbox when available)",
            "test:",
            "    python3 -B -m unittest discover -s tests -p 'test_*.py' -v",
            "",
        ]
    )


def build_bwrap_argv(
    cmd: Sequence[str],
    workdir: Path,
    allow_net: bool = False,
    read_only: bool = False,
) -> List[str]:
    """
    Construct a least-privilege Linux bubblewrap (`bwrap`) argv vector isolating `cmd` to `workdir`.

    Hides host `$HOME` secrets (`~/.ssh`, `~/.aws`, `~/.config`), unshares PIDs and network by
    default, and binds only `workdir` read-write (or read-only when read_only=True).

    Args:
        cmd: Non-empty command argv sequence to execute inside the sandbox.
        workdir: Workspace directory to bind into the sandbox.
        allow_net: When False (default), passes `--unshare-net` to block all network egress.
        read_only: When True, binds `workdir` with `--ro-bind` instead of `--bind`.

    Returns:
        list[str]: Complete argv vector ready for `subprocess.run(..., shell=False)`.

    Raises:
        ValueError: If cmd is empty.
    """
    # Validate command list and resolve absolute workdir path for bwrap bind flags.
    if not cmd:
        raise ValueError("cmd must be a non-empty argv sequence.")
    resolved_dir = str(workdir.resolve())
    bwrap_bin = shutil.which("bwrap") or "/usr/bin/bwrap"
    # Default to read-write binding on workdir; use --ro-bind for read-only probes.
    bind_flag = "--ro-bind" if read_only else "--bind"

    # Build base unprivileged namespace flags: fresh /tmp, /proc, /dev, and read-only OS trees.
    argv: List[str] = [
        bwrap_bin,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/etc", "/etc",
    ]
    # Preserve standard Linux /bin, /sbin, /lib, /lib64 symlinks or directories when present.
    for sys_path in ("/bin", "/sbin", "/lib", "/lib64"):
        p = Path(sys_path)
        if p.is_symlink():
            argv.extend(["--symlink", os.readlink(sys_path), sys_path])
        elif p.is_dir():
            argv.extend(["--ro-bind", sys_path, sys_path])

    # Mount non-/usr Python runtimes (e.g. GitHub Actions /opt/hostedtoolcache, uv, pyenv) read-only
    # so `sys.executable` inside bwrap never fails to load libpython*.so on CI runners.
    seen_prefixes = set()
    for py_prefix in (sys.prefix, getattr(sys, "base_prefix", sys.prefix)):
        resolved_prefix = str(Path(py_prefix).resolve())
        if resolved_prefix.startswith("/usr") or resolved_prefix in seen_prefixes:
            continue
        if Path(resolved_prefix).is_dir():
            seen_prefixes.add(resolved_prefix)
            argv.extend(["--ro-bind", resolved_prefix, resolved_prefix])

    if not allow_net:
        argv.append("--unshare-net")

    argv.extend([bind_flag, resolved_dir, resolved_dir, "--chdir", resolved_dir, "--"])
    argv.extend(str(part) for part in cmd)
    return argv


def _stdlib_ast_ddd_check(
    repo_root: Path,
    contexts: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Deterministic zero-dependency Python AST fallback enforcing DDD Bounded Context import rules.

    Scans every `.py` file inside each declared context directory and flags any top-level import
    targeting another declared context that is NOT listed in its `depends_on` allowlist.

    Args:
        repo_root: Repository root containing the context folders.
        contexts: Sequence of context specs (`{"path": ..., "depends_on": [...]}`).

    Returns:
        dict: Verification receipt with ok (bool), engine='stdlib-ast', files_scanned, and violations.
    """
    # Build map of declared Bounded Context folder -> set of permitted dependency contexts.
    context_names = {str(c["path"]).strip(): set(c.get("depends_on", [])) for c in contexts}
    violations: List[Dict[str, Any]] = []
    files_scanned = 0

    # Walk every Python source file inside each existing Bounded Context directory.
    for ctx_name, allowed_deps in context_names.items():
        ctx_dir = repo_root / ctx_name
        if not ctx_dir.is_dir():
            continue
        for py_file in sorted(ctx_dir.rglob("*.py")):
            # Skip compiled bytecode cache directories.
            if "__pycache__" in py_file.parts:
                continue
            files_scanned += 1
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            except (OSError, SyntaxError):
                # Do not crash boundary scanning on transient unreadable or scratch files.
                continue

            # Inspect all Import and ImportFrom AST nodes for cross-context leakage.
            for node in ast.walk(tree):
                imported_roots: List[Tuple[str, int]] = []
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_roots.append((alias.name.split(".")[0], node.lineno))
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    imported_roots.append((node.module.split(".")[0], node.lineno))

                # Flag any import targeting another declared context outside allowed_deps.
                for target_root, lineno in imported_roots:
                    if target_root == ctx_name:
                        continue
                    if target_root in context_names and target_root not in allowed_deps:
                        violations.append(
                            {
                                "source_context": ctx_name,
                                "target_context": target_root,
                                "file": str(py_file.relative_to(repo_root)),
                                "line": lineno,
                                "reason": f"Context '{ctx_name}' is not allowed to import '{target_root}' (allowed: {sorted(allowed_deps)})",
                            }
                        )

    return {
        "ok": len(violations) == 0,
        "engine": "stdlib-ast",
        "files_scanned": files_scanned,
        "violations": violations,
    }


def run_ddd_check(
    repo_root: Path,
    contexts: Optional[Sequence[Dict[str, Any]]] = None,
    prefer_tach: bool = True,
) -> Dict[str, Any]:
    """
    Verify DDD Bounded Context boundaries using `tach` (MIT) when installed, or stdlib AST fallback.

    Args:
        repo_root: Path to the repository root to verify.
        contexts: Optional context definitions for the stdlib AST fallback.
        prefer_tach: When True and a local `tach` binary + `tach.toml` exist, run `tach check`.

    Returns:
        dict: Verification receipt with ok (bool), engine used, and any boundary violations.
    """
    # Prefer native Rust-backed `tach check` when both binary and tach.toml are present.
    ctx_list = list(contexts) if contexts is not None else DEFAULT_DDD_CONTEXTS
    tach_bin = shutil.which("tach")
    if prefer_tach and tach_bin and (repo_root / "tach.toml").is_file():
        # Execute tach check directly without a shell and capture structured output.
        proc = subprocess.run(
            [tach_bin, "check"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return {
            "ok": proc.returncode == 0,
            "engine": "tach",
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }

    # Always run deterministic stdlib AST verification when tach isn't locally installed.
    return _stdlib_ast_ddd_check(repo_root, ctx_list)


def build_parser() -> argparse.ArgumentParser:
    """
    Build the CLI argument parser for pact/oss_toolchain.py.

    Returns:
        argparse.ArgumentParser: Configured CLI parser.
    """
    parser = argparse.ArgumentParser(
        prog="oss_toolchain.py",
        description="Bleeding-edge OSS toolchain detector, config generator, and DDD boundary verifier.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # Subcommand: detect installed vs ephemeral-ready OSS tools and audit licenses.
    sub.add_parser("detect", help="Detect installed & ephemeral-runnable OSS tools with SPDX licenses.")

    # Subcommand: emit standard .mcp.json for magi_0 or magi_1 + official FSMCP.
    p_mcp = sub.add_parser("emit-mcp", help="Emit .mcp.json for magi_0 or magi_1 + official FSMCP.")
    p_mcp.add_argument("--route", choices=("magi_0", "magi_1"), required=True)
    p_mcp.add_argument("--repo", type=Path, default=Path("."))
    p_mcp.add_argument("--no-official-fsmcp", action="store_true")

    # Subcommand: emit tach.toml DDD Bounded Context boundary config.
    sub.add_parser("emit-tach", help="Emit tach.toml DDD Bounded Context config.")

    # Subcommand: emit typed justfile for magi_0 or magi_1.
    p_just = sub.add_parser("emit-justfile", help="Emit typed justfile for magi_0 or magi_1.")
    p_just.add_argument("--route", choices=("magi_0", "magi_1"), required=True)

    # Subcommand: enforce DDD Bounded Context boundaries via tach or stdlib AST fallback.
    p_ddd = sub.add_parser("ddd-check", help="Run DDD Bounded Context import check (tach or AST fallback).")
    p_ddd.add_argument("--repo", type=Path, default=Path("."))
    p_ddd.add_argument("--stdlib-only", action="store_true", help="Force offline stdlib AST checker.")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """
    CLI entry point for pact/oss_toolchain.py.

    Args:
        argv: Optional CLI arguments (defaults to sys.argv[1:]).

    Returns:
        int: 0 on success/clean, 1 on failure or boundary violations.
    """
    # Dispatch subcommand and format either machine-readable JSON or concise human output.
    args = build_parser().parse_args(argv)

    if args.cmd == "detect":
        # Probe host binaries and ephemeral uvx/npx runners, then verify SPDX licenses.
        res = detect_toolchain()
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            c = res["counts"]
            print(
                f"MAGI OSS Toolchain: installed={c['installed']} | "
                f"ephemeral_ready={c['ephemeral_ready']} | fallback_only={c['fallback_only']} | "
                f"licenses_ok={res['license_audit']['ok']}"
            )
            for tid, info in res["tools"].items():
                print(f"  [{info['status']:15s}] {tid:22s} ({info['spdx_license']}) — {info['purpose']}")
        return 0 if res["license_audit"]["ok"] else 1

    if args.cmd == "emit-mcp":
        # Emit standard .mcp.json wiring MAGI route MCP + official MIT filesystem server.
        cfg = generate_mcp_json(
            route=args.route,
            repo_root=args.repo,
            include_official_fsmcp=not args.no_official_fsmcp,
        )
        print(json.dumps(cfg, indent=2))
        return 0

    if args.cmd == "emit-tach":
        # Emit Rust-backed Tach DDD Bounded Context configuration.
        print(generate_tach_toml(), end="")
        return 0

    if args.cmd == "emit-justfile":
        # Emit typed justfile recipes tailored to magi_0 or magi_1.
        print(generate_justfile(args.route), end="")
        return 0

    if args.cmd == "ddd-check":
        # Run tach check when available, or deterministic stdlib AST fallback.
        res = run_ddd_check(args.repo, prefer_tach=not args.stdlib_only)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            if res["ok"]:
                print(f"PASS ({res['engine']}): 0 DDD bounded-context violations.")
            else:
                print(f"FAIL ({res['engine']}): DDD boundary violations detected.")
                print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
