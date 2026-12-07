#!/usr/bin/env python3
"""
PROGRAM:       scripts/magi_setup.py - One-command Dual-Route Onboarding Wizard (MAGI_0 vs MAGI_1)
PROGRAMMER:    Magi 3 (antigravity)
LAST MODIFIED: 2026-12-07
PURPOSE:       Provides a single, zero-dependency onboarding command that bootstraps either route
               of MAGI Pact cleanly into a target project directory:
                 - `--route magi_0`: Solo Self-Fleet Route (1 human running up to 32 parallel AI
                   coding agents locally with FSMCP, DDD boundaries via tach.toml, and justfile).
                 - `--route magi_1`: Multi-Human Team + Self Fancy Route (unlimited humans + AI
                   seats across machines over Git/Syncthing/WireGuard, Herder GUI, candidate lanes,
                   official @modelcontextprotocol/server-filesystem + MAGI_1 MCP coordinator).

               INVARIANTS:
                 - Never overwrites existing user config files unless `--force` is explicitly passed.
                 - Never makes network calls or executes untrusted shell strings.
                 - Emits a structured JSON or human-readable setup receipt with exact next commands.

START-TO-FINISH PSEUDOCODE BLUEPRINT (Rule 25):
  1. Parse CLI args: --route {magi_0,magi_1}, --target <dir>, --force, --no-official-fsmcp, --json.
  2. Import pact.oss_toolchain config generators relative to repository root.
  3. Validate target directory exists (or create it safely if requested).
  4. Generate 4 route-tailored configuration artifacts in memory:
     - `.mcp.json` (MAGI route MCP server + official MIT @modelcontextprotocol/server-filesystem)
     - `tach.toml` (Rust-backed Python DDD Bounded Context boundary rules)
     - `justfile` (Typed, discoverable deterministic command book)
     - `.magi_route.json` (Route metadata recording magi_0 vs magi_1 capabilities & next steps)
  5. Write each artifact atomically, skipping pre-existing files unless --force is set.
  6. Run detect_toolchain() to surface which OSS tools are installed vs uvx/npx ephemeral-ready.
  7. Print clean setup receipt (JSON or readable summary) and exit 0.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# Ensure repository root is importable regardless of the caller's working directory.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pact import oss_toolchain

# Structured metadata describing the two official MAGI Pact routes for users and dashboards.
ROUTE_PROFILES: Dict[str, Dict[str, Any]] = {
    "magi_0": {
        "route": "magi_0",
        "title": "MAGI_0 — Solo Self-Fleet Route",
        "audience": "1 human coordinating up to 32 parallel AI coding agents on their own machine(s)",
        "features": [
            "32 first-come first-served local seats (Claude Code, Codex, Gemini CLI, local models)",
            "Filesystem MCP (FSMCP) + ripgrep/ast-grep search & claim-gated writes",
            "DDD Bounded Context enforcement via tach.toml (uvx tach check) + stdlib AST fallback",
            "Deterministic justfile command book & Linux bubblewrap (bwrap) sandbox",
        ],
        "quickstart": [
            "python3 magi_0/magi.py sit",
            "python3 pact/oss_toolchain.py detect",
            "python3 pact/oss_toolchain.py ddd-check --repo .",
        ],
    },
    "magi_1": {
        "route": "magi_1",
        "title": "MAGI_1 — Multi-Human Team + Self Fancy Route",
        "audience": "Teams of humans AND their AI coding agents collaborating across machines",
        "features": [
            "Unlimited human + AI seats across machines (Git / Syncthing / Tailscale / WireGuard)",
            "Candidate diff lanes for overlapping edits + live 127.0.0.1 Herder GUI dashboard",
            "MAGI_1 MCP coordinator + official @modelcontextprotocol/server-filesystem in .mcp.json",
            "Shared non-file resource locks, DDD Bounded Context enforcement (tach.toml), & justfile",
        ],
        "quickstart": [
            "python3 magi_1/magi.py sit",
            "python3 magi_1/herder_gui.py",
            "python3 pact/oss_toolchain.py ddd-check --repo .",
        ],
    },
}


def _write_if_allowed(path: Path, content: str, force: bool) -> str:
    """
    Write text content to path unless the file already exists and force is False.

    Args:
        path: Destination file path.
        content: UTF-8 string content to write.
        force: When True, overwrite existing files; otherwise preserve them.

    Returns:
        str: 'written' if file was created/updated, or 'skipped_existing' if preserved.
    """
    if path.exists() and not force:
        return "skipped_existing"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return "written"


# Forced-perfection Git pre-push hook script (blocks broken pushes before they ever hit GitHub CI).
PRE_PUSH_HOOK_TEMPLATE = """#!/usr/bin/env bash
# MAGI Pact Forced-Perfection Pre-Push Hook (installed by scripts/magi_setup.py --install-hooks)
# Blocks broken pushes locally instead of hoping GitHub Actions passes.
set -euo pipefail

# 1. Block unresolved Git merge conflict markers in tracked files.
if git grep -nE '^(<<<<<<<|=======|>>>>>>>)' -- . ':!*.md' >/dev/null 2>&1; then
  echo "[MAGI pre-push] BLOCKED: unresolved merge conflict markers detected." >&2
  exit 1
fi

# 2. Enforce DDD Bounded Context boundaries via pact/oss_toolchain.py (if present).
if [ -f "pact/oss_toolchain.py" ]; then
  echo "[MAGI pre-push] Running DDD Bounded Context check..."
  python3 pact/oss_toolchain.py ddd-check --repo .
fi

# 3. Run repository unit tests before allowing push.
if [ -d "tests" ]; then
  echo "[MAGI pre-push] Running unit tests..."
  python3 -B -m unittest discover -s tests -p 'test_*.py' -q
fi

echo "[MAGI pre-push] All local perfection gates PASSED."
"""


def install_pre_push_hook(target_dir: Path, force: bool = False) -> str:
    """
    Install an executable forced-perfection `.git/hooks/pre-push` hook in target_dir.

    Supports both standard repositories (`.git` directory) and linked git worktrees
    (`.git` file pointing to `gitdir: ...`) by resolving the real hooks path safely.

    Args:
        target_dir: Target git repository or worktree directory.
        force: When True, overwrite an existing pre-push hook; otherwise preserve it.

    Returns:
        str: 'installed', 'skipped_existing', or 'no_git_repo'.
    """
    git_entry = target_dir / ".git"
    if not git_entry.exists():
        return "no_git_repo"
    # Resolve the real hooks directory (works for both normal repos and sibling worktrees).
    if git_entry.is_dir():
        hooks_dir = git_entry / "hooks"
    else:
        raw = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw.startswith("gitdir:"):
            return "no_git_repo"
        gitdir = Path(raw[len("gitdir:") :].strip())
        if not gitdir.is_absolute():
            gitdir = (target_dir / gitdir).resolve()
        # For worktrees, commondir points to the shared .git/hooks directory.
        commondir_file = gitdir / "commondir"
        if commondir_file.is_file():
            common = (gitdir / commondir_file.read_text(encoding="utf-8").strip()).resolve()
            hooks_dir = common / "hooks"
        else:
            hooks_dir = gitdir / "hooks"

    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-push"
    if hook_path.exists() and not force:
        return "skipped_existing"
    hook_path.write_text(PRE_PUSH_HOOK_TEMPLATE, encoding="utf-8")
    # Ensure the hook is executable by the owner so Git invokes it automatically.
    hook_path.chmod(0o755)
    return "installed"


def bootstrap_route(
    route: str,
    target_dir: Path,
    force: bool = False,
    include_official_fsmcp: bool = True,
    install_hooks: bool = False,
) -> Dict[str, Any]:
    """
    Bootstrap a target directory with route-specific MCP, DDD, and scripting configurations.

    Args:
        route: Either 'magi_0' (solo self-fleet) or 'magi_1' (multi-human team+self).
        target_dir: Directory where `.mcp.json`, `tach.toml`, `justfile`, and `.magi_route.json`
                    will be created.
        force: If True, overwrite existing configuration files.
        include_official_fsmcp: If True, include `@modelcontextprotocol/server-filesystem` in `.mcp.json`.

    Returns:
        dict: Structured receipt listing generated files, statuses, route profile, and OSS toolchain summary.

    Raises:
        ValueError: If route is not 'magi_0' or 'magi_1'.
    """
    if route not in ROUTE_PROFILES:
        raise ValueError(f"Unsupported route '{route}'; expected 'magi_0' or 'magi_1'.")

    target_dir = target_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    # Generate every route-specific artifact using pact.oss_toolchain builders.
    mcp_payload = oss_toolchain.generate_mcp_json(
        route=route,
        repo_root=target_dir,
        include_official_fsmcp=include_official_fsmcp,
    )
    tach_text = oss_toolchain.generate_tach_toml()
    just_text = oss_toolchain.generate_justfile(route)
    route_meta = {
        **ROUTE_PROFILES[route],
        "target_dir": str(target_dir),
        "official_fsmcp_enabled": include_official_fsmcp,
    }

    # Write artifacts safely without clobbering existing files unless --force was requested.
    files_status = {
        ".mcp.json": _write_if_allowed(
            target_dir / ".mcp.json", json.dumps(mcp_payload, indent=2) + "\n", force
        ),
        "tach.toml": _write_if_allowed(target_dir / "tach.toml", tach_text, force),
        "justfile": _write_if_allowed(target_dir / "justfile", just_text, force),
        ".magi_route.json": _write_if_allowed(
            target_dir / ".magi_route.json", json.dumps(route_meta, indent=2) + "\n", force
        ),
    }

    hook_status = install_pre_push_hook(target_dir, force=force) if install_hooks else "not_requested"
    toolchain = oss_toolchain.detect_toolchain()
    return {
        "ok": True,
        "route": route,
        "title": ROUTE_PROFILES[route]["title"],
        "target_dir": str(target_dir),
        "files": files_status,
        "pre_push_hook": hook_status,
        "toolchain_counts": toolchain["counts"],
        "quickstart": ROUTE_PROFILES[route]["quickstart"],
    }


def build_parser() -> argparse.ArgumentParser:
    """
    Build the CLI argument parser for scripts/magi_setup.py.

    Returns:
        argparse.ArgumentParser: Configured argument parser.
    """
    parser = argparse.ArgumentParser(
        prog="magi_setup.py",
        description="One-command Dual-Route Onboarding Wizard for MAGI_0 (solo) and MAGI_1 (team+self).",
    )
    parser.add_argument(
        "--route",
        choices=("magi_0", "magi_1"),
        required=True,
        help="Choose 'magi_0' (solo self-fleet) or 'magi_1' (multi-human team + self fancy route).",
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=Path("."),
        help="Target project directory to configure (default: current directory).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing .mcp.json / tach.toml / justfile if already present.",
    )
    parser.add_argument(
        "--no-official-fsmcp",
        action="store_true",
        help="Omit @modelcontextprotocol/server-filesystem from generated .mcp.json.",
    )
    parser.add_argument(
        "--install-hooks",
        action="store_true",
        help="Install forced-perfection .git/hooks/pre-push gate (conflict markers + DDD + tests).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """
    CLI entry point for scripts/magi_setup.py.

    Args:
        argv: Optional CLI argument list (defaults to sys.argv[1:]).

    Returns:
        int: 0 on success, 1 on error.
    """
    args = build_parser().parse_args(argv)
    try:
        receipt = bootstrap_route(
            route=args.route,
            target_dir=args.target,
            force=args.force,
            include_official_fsmcp=not args.no_official_fsmcp,
            install_hooks=args.install_hooks,
        )
    except Exception as exc:
        err = {"ok": False, "error": str(exc)}
        print(json.dumps(err, indent=2) if args.json else f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(receipt, indent=2))
    else:
        print(f"Configured: {receipt['title']}")
        print(f"Directory : {receipt['target_dir']}")
        print("Files:")
        for fname, status in receipt["files"].items():
            print(f"  - {fname:18s} : {status}")
        tc = receipt["toolchain_counts"]
        print(
            f"OSS Tools : installed={tc['installed']} | ephemeral_ready={tc['ephemeral_ready']} | "
            f"fallback_only={tc['fallback_only']}"
        )
        print("Next steps:")
        for cmd in receipt["quickstart"]:
            print(f"  $ {cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
