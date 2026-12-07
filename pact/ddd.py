# ==============================================================================
# Program: ddd.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Zero-dependency stdlib Domain-Driven Design (DDD) Bounded Context
#          enforcer, Open-Source Ecosystem Interop bridge (tach, depcruise,
#          beads), and low-token deterministic preflight context generator
#          for Magi Pact.
# ==============================================================================

"""DDD Bounded Context Enforcer & Open-Source Ecosystem Interop for Magi Pact.

================================================================================
ARCHITECTURAL OVERVIEW: BOUNDED CONTEXTS + LOW-TOKEN AGENT PREFLIGHT
================================================================================
Parallel AI coding agents frequently violate module boundaries (reaching into
private internals of sibling domains) or burn thousands of prompt tokens
re-reading entire repository trees to rediscover architectural invariants.

This module solves both problems using zero third-party dependencies:

1. Declarative Bounded Context Map (`magi_contexts.json` / `.magi/contexts.json`):
   Declares each domain's owned `paths`, permitted cross-context `depends_on`,
   exposed `public_api` surface, domain `invariants`, required non-file
   `resources` (e.g. `db:billing_test`), and `ubiquitous_language` glossary.

2. Zero-Dependency Python AST Boundary Scanner (`check_python_boundaries`):
   Parses Python source files with stdlib `ast` to detect:
   - `forbidden_dependency`: Importing across bounded contexts not permitted by
     `depends_on`.
   - `non_public_api`: Importing a private module inside an allowed dependency
     when the target context declares an explicit `public_api` surface.

3. Open-Source Ecosystem Interop (`detect_external_tools`, `read_ready_beads`):
   Rather than reinventing mature MIT/BSD tools, Magi Pact detects and bridges:
   - `tach` (`tach-org/tach`, MIT): runs `["tach", "check"]` (`shell=False`,
     30s timeout) when `tach.toml` and the `tach` binary are present.
   - `depcruise` (`dependency-cruiser`, MIT): detects `.dependency-cruiser.*`
     config and `depcruise` binary for JS/TS boundary enforcement.
   - `beads` (`gastownhall/beads`, MIT): reads open, unblocked issues directly
     from `.beads/issues.jsonl` with zero subprocess overhead.

4. Low-Token Deterministic Preflight (`preflight`):
   Emits a compact (~100-150 token) JSON payload summarizing the owning
   contexts for target paths, applicable invariants, required non-file
   resources, active claims/leases (if present), and up to 5 ready beads.
"""

from __future__ import annotations

# ------------------------------------------------------------------------------
# Standard Library Imports
# ------------------------------------------------------------------------------
import argparse
import ast
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# ------------------------------------------------------------------------------
# Constants & Safety Ceilings
# ------------------------------------------------------------------------------
# Schema version expected in `magi_contexts.json`.
CONTEXT_MAP_SCHEMA_VERSION: int = 1

# Default lookup order when `map_path` is not explicitly specified.
DEFAULT_CONTEXT_MAP_CANDIDATES: Tuple[str, ...] = (
    "magi_contexts.json",
    ".magi/contexts.json",
)

# Hard 2 MiB size ceiling for reading context maps, beads JSONL, claims, or ASTs.
MAX_FILE_BYTES: int = 2 * 1024 * 1024

# Subprocess timeout (seconds) for external boundary-checking tools (e.g., tach).
EXTERNAL_TOOL_TIMEOUT_SECONDS: int = 30

# Maximum number of ready beads surfaced in low-token preflight output.
PREFLIGHT_MAX_BEADS: int = 5

# Candidate configuration filenames for `dependency-cruiser` (MIT).
DEPCRUISE_CONFIG_CANDIDATES: Tuple[str, ...] = (
    ".dependency-cruiser.js",
    ".dependency-cruiser.cjs",
    ".dependency-cruiser.json",
)

# Directory names skipped during repository Python AST traversal.
IGNORED_SCAN_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "node_modules",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    ".eggs",
}

# Valid bounded context name pattern (safe identifier, no path separators).
CONTEXT_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Closed/non-ready bead statuses excluded from ready-beads results.
NON_READY_BEAD_STATUSES: Set[str] = {
    "closed",
    "done",
    "resolved",
    "cancelled",
    "canceled",
    "in_progress",
    "blocked",
    "deferred",
    "wontfix",
}

# Terminal bead statuses considered satisfied for dependency unblocking.
CLOSED_BEAD_STATUSES: Set[str] = {
    "closed",
    "done",
    "resolved",
    "cancelled",
    "canceled",
}


# ------------------------------------------------------------------------------
# Path Security, Containment & Bounded I/O Helpers
# ------------------------------------------------------------------------------
def _normalize_repo_root(repo_root: Path | str) -> Path:
    """Resolve and validate that `repo_root` is an existing directory."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository root is not an existing directory: '{root}'.")
    return root


def _normalize_rel_path(raw_path: str) -> str:
    """Normalize a repo-relative POSIX path and reject traversal or absolute paths.

    Inputs:
        raw_path (str): Repo-relative path string (may use `/` or `\\`, or `./`).

    Outputs:
        str: Canonical POSIX relative path with no leading `./` or trailing `/`.

    Raises:
        ValueError: If the path contains null bytes, drive letters, leading `/`,
                    or parent directory traversal (`..`).
    """
    if not isinstance(raw_path, str) or "\x00" in raw_path:
        raise ValueError(f"Invalid relative path: {raw_path!r}")

    cleaned = raw_path.replace("\\", "/").strip()
    # Strip repeated leading './' segments without altering interior dots.
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")

    if not cleaned:
        raise ValueError(f"Relative path cannot be empty: {raw_path!r}")
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise ValueError(f"Path must be relative to repository root: {raw_path!r}")

    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or ".." in parts:
        raise ValueError(f"Path cannot contain parent traversal ('..'): {raw_path!r}")
    return "/".join(parts)


def _ensure_no_symlinks_within_root(root: Path, target: Path) -> Path:
    """Verify `target` contains no symlinks under `root` and resolves inside `root`.

    This prevents symlink escapes and prefix-collision bypasses (e.g. `/repo` vs
    `/repo_evil`) by walking every intermediate segment relative to `root` and
    confirming containment via `Path.relative_to`.

    Inputs:
        root (Path): Resolved repository root directory.
        target (Path): Candidate path (absolute or relative to `root`).

    Outputs:
        Path: Resolved absolute Path guaranteed to reside inside `root`.

    Raises:
        ValueError: If `target` escapes `root` or traverses any symbolic link.
    """
    candidate = target if target.is_absolute() else (root / target)
    if candidate.is_symlink():
        raise ValueError(f"Security error: refusing symbolic link at '{candidate}'.")

    # Resolve the full path and enforce strict containment via relative_to().
    resolved = candidate.resolve()
    try:
        rel_parts = resolved.relative_to(root).parts
    except ValueError as exc:
        raise ValueError(
            f"Security error: path '{target}' escapes repository root '{root}'."
        ) from exc

    # Walk each component from root downward on the un-resolved path when possible
    # to reject intermediate directory symlinks as well.
    cursor = root
    for part in rel_parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(
                f"Security error: refusing symbolic link component at '{cursor}'."
            )

    # Also inspect the original candidate's ancestors down to root if it was
    # constructed inside root without resolving first.
    if not target.is_absolute():
        raw_cursor = root
        for part in target.parts:
            if part in ("", "."):
                continue
            if part == "..":
                raise ValueError(
                    f"Security error: parent traversal not allowed in '{target}'."
                )
            raw_cursor = raw_cursor / part
            if raw_cursor.is_symlink():
                raise ValueError(
                    f"Security error: refusing symbolic link component at '{raw_cursor}'."
                )

    return resolved


def _read_text_bounded(path: Path, max_bytes: int = MAX_FILE_BYTES) -> str:
    """Read a UTF-8 text file safely with a strict byte ceiling (anti-TOCTOU).

    Checks both `stat().st_size` prior to opening and reads at most
    `max_bytes + 1` bytes so a concurrently growing file cannot exhaust memory.
    """
    if path.is_symlink():
        raise ValueError(f"Security error: refusing symbolic link at '{path}'.")
    stat_res = path.stat()
    if stat_res.st_size > max_bytes:
        raise ValueError(
            f"File '{path}' exceeds safety cap ({stat_res.st_size} > {max_bytes} bytes)."
        )
    with path.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"File '{path}' exceeded safety cap ({max_bytes} bytes) during read.")
    return raw.decode("utf-8")


def _write_json_atomic(target: Path, payload: Dict[str, Any]) -> None:
    """Atomically write canonical JSON to `target` via mkstemp + os.replace."""
    if target.is_symlink():
        raise ValueError(f"Security error: refusing to overwrite symbolic link '{target}'.")
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".magi_ddd_", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


# ------------------------------------------------------------------------------
# Context Map Initialization, Loading & Resolution
# ------------------------------------------------------------------------------
def _starter_context_map(repo_root: Path) -> Dict[str, Any]:
    """Build a clean schema-1 starter Bounded Context map for `init`.

    If recognizable top-level Python source packages exist (e.g. `src/<pkg>` or
    top-level packages containing `__init__.py`), seeds starter context entries
    for them; otherwise emits a generic `core` + `app` starter map.
    """
    discovered: List[Tuple[str, str]] = []
    src_dir = repo_root / "src"
    scan_parent = src_dir if src_dir.is_dir() and not src_dir.is_symlink() else repo_root

    for child in sorted(scan_parent.iterdir(), key=lambda p: p.name):
        if child.is_symlink() or not child.is_dir():
            continue
        name = child.name
        if name.startswith(".") or name in IGNORED_SCAN_DIRS or name in {"tests", "docs", "scripts"}:
            continue
        if (child / "__init__.py").is_file() and CONTEXT_NAME_RE.match(name):
            rel = child.relative_to(repo_root).as_posix()
            discovered.append((name, rel))

    contexts: List[Dict[str, Any]] = []
    if discovered:
        for name, rel in discovered[:8]:
            contexts.append(
                {
                    "name": name,
                    "description": f"Bounded context for {name}.",
                    "paths": [rel],
                    "public_api": [f"{rel}/__init__.py"],
                    "depends_on": [],
                    "invariants": [],
                    "resources": [],
                    "ubiquitous_language": {},
                }
            )
    else:
        contexts = [
            {
                "name": "core",
                "description": "Shared domain primitives with zero outbound domain dependencies.",
                "paths": ["src/core"],
                "public_api": ["src/core/__init__.py"],
                "depends_on": [],
                "invariants": ["Core must not import from feature bounded contexts."],
                "resources": [],
                "ubiquitous_language": {},
            },
            {
                "name": "app",
                "description": "Application orchestration context.",
                "paths": ["src/app"],
                "public_api": ["src/app/__init__.py"],
                "depends_on": ["core"],
                "invariants": [],
                "resources": [],
                "ubiquitous_language": {},
            },
        ]

    return {
        "schema": CONTEXT_MAP_SCHEMA_VERSION,
        "contexts": contexts,
    }


def init_context_map(
    repo_root: Path | str,
    map_path: Optional[Path | str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Create a starter `magi_contexts.json` safely inside `repo_root`.

    Inputs:
        repo_root (Path | str): Repository root directory.
        map_path (Optional[Path | str]): Target map path (defaults to `magi_contexts.json`).
        force (bool): Overwrite existing file when True; refuse when False.

    Outputs:
        Dict[str, Any]: Result dictionary with `ok`, `path`, and `contexts_count`.
    """
    root = _normalize_repo_root(repo_root)
    rel_target = Path(map_path) if map_path is not None else Path(DEFAULT_CONTEXT_MAP_CANDIDATES[0])
    resolved_target = _ensure_no_symlinks_within_root(root, rel_target)

    if resolved_target.exists() and not force:
        return {
            "ok": False,
            "path": resolved_target.relative_to(root).as_posix(),
            "error": "Context map already exists (pass --force to overwrite).",
        }

    starter = _starter_context_map(root)
    _write_json_atomic(resolved_target, starter)
    return {
        "ok": True,
        "path": resolved_target.relative_to(root).as_posix(),
        "contexts_count": len(starter["contexts"]),
    }


def _normalize_string_list(raw: Any, field_name: str, normalize_paths: bool = False) -> List[str]:
    """Validate and deduplicate a list of strings from a context definition."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"Context field '{field_name}' must be a list of strings.")
    result: List[str] = []
    seen: Set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"Context field '{field_name}' contains an invalid item: {item!r}")
        val = _normalize_rel_path(item) if normalize_paths else item.strip()
        if val not in seen:
            seen.add(val)
            result.append(val)
    return result


def _normalize_context_entry(raw_ctx: Dict[str, Any], fallback_name: Optional[str] = None) -> Dict[str, Any]:
    """Validate and normalize a single Bounded Context entry."""
    if not isinstance(raw_ctx, dict):
        raise ValueError("Each context entry must be a JSON object.")

    name = raw_ctx.get("name", fallback_name)
    if not isinstance(name, str) or not CONTEXT_NAME_RE.match(name.strip()):
        raise ValueError(
            f"Invalid context name {name!r}. Must match {CONTEXT_NAME_RE.pattern}."
        )
    name = name.strip()

    description = raw_ctx.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"Context '{name}' description must be a string.")

    paths = _normalize_string_list(raw_ctx.get("paths", []), "paths", normalize_paths=True)
    public_api = _normalize_string_list(
        raw_ctx.get("public_api", []), "public_api", normalize_paths=True
    )
    depends_on = _normalize_string_list(raw_ctx.get("depends_on", []), "depends_on")
    invariants = _normalize_string_list(raw_ctx.get("invariants", []), "invariants")
    resources = _normalize_string_list(raw_ctx.get("resources", []), "resources")

    raw_lang = raw_ctx.get("ubiquitous_language", {})
    if raw_lang is None:
        raw_lang = {}
    if not isinstance(raw_lang, dict):
        raise ValueError(f"Context '{name}' ubiquitous_language must be a JSON object.")
    ubiquitous_language: Dict[str, str] = {}
    for term, definition in raw_lang.items():
        if not isinstance(term, str) or not isinstance(definition, str):
            raise ValueError(
                f"Context '{name}' ubiquitous_language keys and values must be strings."
            )
        ubiquitous_language[term.strip()] = definition.strip()

    return {
        "name": name,
        "description": description.strip(),
        "paths": paths,
        "public_api": public_api,
        "depends_on": depends_on,
        "invariants": invariants,
        "resources": resources,
        "ubiquitous_language": ubiquitous_language,
    }


def _find_context_map_path(root: Path, map_path: Optional[Path | str] = None) -> Path:
    """Locate and validate the Bounded Context map file inside `root`."""
    if map_path is not None:
        resolved = _ensure_no_symlinks_within_root(root, Path(map_path))
        if not resolved.is_file():
            raise FileNotFoundError(f"Context map not found at '{resolved}'.")
        return resolved

    for candidate_rel in DEFAULT_CONTEXT_MAP_CANDIDATES:
        candidate = root / candidate_rel
        if candidate.is_symlink():
            raise ValueError(
                f"Security error: refusing symbolic link context map at '{candidate}'."
            )
        if candidate.is_file():
            return _ensure_no_symlinks_within_root(root, Path(candidate_rel))

    raise FileNotFoundError(
        f"No Bounded Context map found under '{root}'. "
        f"Expected one of: {', '.join(DEFAULT_CONTEXT_MAP_CANDIDATES)}."
    )


def load_context_map(
    repo_root: Path | str,
    map_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Load and validate `magi_contexts.json` (or `.magi/contexts.json`).

    Enforces strict repository containment, symlink rejection, a 2 MiB size cap,
    and schema-1 validation.

    Inputs:
        repo_root (Path | str): Repository root directory.
        map_path (Optional[Path | str]): Explicit map path inside `repo_root`.

    Outputs:
        Dict[str, Any]: Normalized context map with keys `schema`, `map_path`,
                        and `contexts` (list of normalized context dicts).
    """
    root = _normalize_repo_root(repo_root)
    resolved_map = _find_context_map_path(root, map_path=map_path)
    raw_text = _read_text_bounded(resolved_map, max_bytes=MAX_FILE_BYTES)

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in context map '{resolved_map}': {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("Context map root must be a JSON object.")

    schema = data.get("schema")
    if schema != CONTEXT_MAP_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported context map schema {schema!r}; expected {CONTEXT_MAP_SCHEMA_VERSION}."
        )

    raw_contexts = data.get("contexts")
    contexts: List[Dict[str, Any]] = []
    seen_names: Set[str] = set()

    if isinstance(raw_contexts, list):
        for entry in raw_contexts:
            ctx = _normalize_context_entry(entry)
            if ctx["name"] in seen_names:
                raise ValueError(f"Duplicate bounded context name: '{ctx['name']}'.")
            seen_names.add(ctx["name"])
            contexts.append(ctx)
    elif isinstance(raw_contexts, dict):
        # Gracefully accept dict-keyed-by-name maps and normalize to canonical list.
        for key, entry in raw_contexts.items():
            ctx = _normalize_context_entry(entry, fallback_name=str(key))
            if ctx["name"] in seen_names:
                raise ValueError(f"Duplicate bounded context name: '{ctx['name']}'.")
            seen_names.add(ctx["name"])
            contexts.append(ctx)
    else:
        raise ValueError("Context map 'contexts' must be a list of context objects.")

    return {
        "schema": CONTEXT_MAP_SCHEMA_VERSION,
        "map_path": resolved_map.relative_to(root).as_posix(),
        "contexts": contexts,
    }


def _match_path_pattern(rel_path: str, pattern: str) -> Optional[Tuple[int, int]]:
    """Return a specificity score `(tier, length)` if `rel_path` matches `pattern`.

    Matching tiers (higher wins):
      - Tier 3: Exact file path match (`rel_path == pattern`).
      - Tier 2: Directory prefix match (`rel_path.startswith(pattern + "/")`).
      - Tier 1: Glob match via `fnmatch.fnmatch` (supports `*`, `?`, `**`).
    """
    if rel_path == pattern:
        return (3, len(pattern))

    has_glob = any(ch in pattern for ch in ("*", "?", "["))
    if not has_glob:
        if rel_path.startswith(pattern + "/"):
            return (2, len(pattern))
        return None

    # Handle `prefix/**` patterns cleanly so both nested and direct files match.
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        if rel_path == prefix or rel_path.startswith(prefix + "/"):
            return (1, len(prefix))

    if fnmatch.fnmatch(rel_path, pattern):
        concrete_prefix = re.split(r"[*?\[\]]", pattern, maxsplit=1)[0].rstrip("/")
        return (1, len(concrete_prefix))
    return None


def resolve_context(
    context_map: Dict[str, Any],
    rel_path: str,
) -> Optional[Dict[str, Any]]:
    """Map a repository-relative path to its owning Bounded Context.

    When nested contexts overlap (e.g., `src/billing/ledger` inside `src/billing`),
    the most specific matching path rule wins deterministically.

    Inputs:
        context_map (Dict[str, Any]): Loaded context map from `load_context_map()`.
        rel_path (str): Repo-relative file or directory path.

    Outputs:
        Optional[Dict[str, Any]]: Owning context dictionary, or `None` if unowned.
    """
    normalized = _normalize_rel_path(rel_path)
    best_score: Optional[Tuple[int, int]] = None
    best_ctx: Optional[Dict[str, Any]] = None

    for ctx in context_map.get("contexts", []):
        for pattern in ctx.get("paths", []):
            score = _match_path_pattern(normalized, pattern)
            if score is not None and (best_score is None or score > best_score):
                best_score = score
                best_ctx = ctx

    return best_ctx


# ------------------------------------------------------------------------------
# Zero-Dependency Python AST Boundary Scanner
# ------------------------------------------------------------------------------
def _iter_python_files(root: Path) -> List[Path]:
    """Walk `root` for non-symlink `.py` files, skipping ignored directories."""
    py_files: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_dir = Path(dirpath)
        # Prune ignored directories and symbolic-link directories in-place.
        pruned: List[str] = []
        for dname in sorted(dirnames):
            if dname in IGNORED_SCAN_DIRS:
                continue
            child_dir = current_dir / dname
            if child_dir.is_symlink():
                continue
            pruned.append(dname)
        dirnames[:] = pruned

        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            fpath = current_dir / fname
            if fpath.is_symlink():
                continue
            try:
                resolved = fpath.resolve()
                resolved.relative_to(root)
            except ValueError:
                continue
            py_files.append(resolved)

    return py_files


def _build_python_module_index(root: Path, py_files: List[Path]) -> Dict[str, str]:
    """Map dotted Python module names to repo-relative `.py` file paths.

    Supports both flat layouts (`billing/api.py` -> `billing.api`) and `src/`
    layouts (`src/billing/api.py` -> both `src.billing.api` and `billing.api`).
    """
    index: Dict[str, str] = {}
    src_aliases: Dict[str, str] = {}

    for fpath in py_files:
        rel = fpath.relative_to(root).as_posix()
        parts = list(fpath.relative_to(root).parts)
        if not parts:
            continue

        if parts[-1] == "__init__.py":
            mod_parts = parts[:-1]
        else:
            mod_parts = parts[:-1] + [parts[-1][:-3]]

        if not mod_parts:
            continue

        full_mod = ".".join(mod_parts)
        index[full_mod] = rel

        # Register stripped `src.` alias for standard Python `src/` layouts.
        if mod_parts[0] == "src" and len(mod_parts) >= 2:
            short_mod = ".".join(mod_parts[1:])
            src_aliases.setdefault(short_mod, rel)

    # Apply `src/` aliases only when they do not collide with a root-level module.
    for mod_name, rel in src_aliases.items():
        index.setdefault(mod_name, rel)

    return index


def _package_parts_for_file(rel_path: str) -> List[str]:
    """Return the dotted package parts of a repo-relative Python file."""
    parts = rel_path.split("/")
    if not parts:
        return []
    # Both `pkg/__init__.py` and `pkg/mod.py` belong to package `pkg`.
    return parts[:-1]


def _resolve_module_to_rel_path(module_name: str, module_index: Dict[str, str]) -> Optional[str]:
    """Resolve a dotted module string (or its deepest matching prefix) to a repo file."""
    if not module_name:
        return None
    if module_name in module_index:
        return module_index[module_name]
    parts = module_name.split(".")
    for idx in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:idx])
        if prefix in module_index:
            return module_index[prefix]
    return None


def _extract_import_targets(
    tree: ast.AST,
    source_rel: str,
    module_index: Dict[str, str],
) -> List[Tuple[int, str, str]]:
    """Extract `(line, import_name, target_rel_path)` tuples for local imports."""
    pkg_parts = _package_parts_for_file(source_rel)
    targets: List[Tuple[int, str, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            line = getattr(node, "lineno", 1)
            for alias in node.names:
                resolved = _resolve_module_to_rel_path(alias.name, module_index)
                if resolved is not None:
                    targets.append((line, alias.name, resolved))

        elif isinstance(node, ast.ImportFrom):
            line = getattr(node, "lineno", 1)
            level = int(getattr(node, "level", 0) or 0)
            mod = node.module or ""

            if level > 0:
                up = level - 1
                if up > len(pkg_parts):
                    continue
                base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else list(pkg_parts)
                if mod:
                    base_mod = ".".join(base_parts + mod.split("."))
                else:
                    base_mod = ".".join(base_parts)
            else:
                base_mod = mod

            if not base_mod:
                continue

            for alias in node.names:
                if alias.name == "*":
                    resolved = _resolve_module_to_rel_path(base_mod, module_index)
                    if resolved is not None:
                        targets.append((line, f"{base_mod}.*", resolved))
                    continue

                # Prefer resolving `base_mod.alias` first to catch `from pkg import private_mod`.
                sub_mod = f"{base_mod}.{alias.name}"
                if sub_mod in module_index:
                    targets.append((line, sub_mod, module_index[sub_mod]))
                    continue

                resolved = _resolve_module_to_rel_path(base_mod, module_index)
                if resolved is not None:
                    targets.append((line, f"{base_mod}.{alias.name}", resolved))

    return targets


def _is_public_api_target(target_ctx: Dict[str, Any], target_rel: str) -> bool:
    """Return True if `target_rel` is permitted by `target_ctx['public_api']`.

    When `public_api` is empty, all modules inside an allowed dependency context
    are considered accessible.
    """
    public_patterns = target_ctx.get("public_api", [])
    if not public_patterns:
        return True
    for pattern in public_patterns:
        if _match_path_pattern(target_rel, pattern) is not None:
            return True
    return False


def check_python_boundaries(
    repo_root: Path | str,
    context_map: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Scan Python AST imports across declared Bounded Contexts for violations.

    Flags two violation kinds:
      - `forbidden_dependency`: `source_context` imports from `target_context`
        which is not listed in `source_context["depends_on"]`.
      - `non_public_api`: `target_context` is in `depends_on` and declares a
        non-empty `public_api`, but the imported file is outside `public_api`.

    Inputs:
        repo_root (Path | str): Repository root directory.
        context_map (Dict[str, Any]): Loaded Bounded Context map.

    Outputs:
        List[Dict[str, Any]]: Deterministically sorted list of violation dicts.
    """
    root = _normalize_repo_root(repo_root)
    py_files = _iter_python_files(root)
    module_index = _build_python_module_index(root, py_files)

    violations: List[Dict[str, Any]] = []
    seen_keys: Set[Tuple[str, int, str, str]] = set()

    for fpath in py_files:
        source_rel = fpath.relative_to(root).as_posix()
        source_ctx = resolve_context(context_map, source_rel)
        if source_ctx is None:
            continue

        try:
            source_text = _read_text_bounded(fpath, max_bytes=MAX_FILE_BYTES)
            tree = ast.parse(source_text, filename=source_rel)
        except (OSError, UnicodeDecodeError, ValueError, SyntaxError):
            continue

        allowed_deps = set(source_ctx.get("depends_on", []))

        for line, import_name, target_rel in _extract_import_targets(
            tree, source_rel, module_index
        ):
            target_ctx = resolve_context(context_map, target_rel)
            if target_ctx is None or target_ctx["name"] == source_ctx["name"]:
                continue

            if target_ctx["name"] not in allowed_deps:
                kind = "forbidden_dependency"
                message = (
                    f"Context '{source_ctx['name']}' cannot import from "
                    f"'{target_ctx['name']}' (allowed depends_on: "
                    f"{sorted(allowed_deps)})."
                )
            elif not _is_public_api_target(target_ctx, target_rel):
                kind = "non_public_api"
                message = (
                    f"Import '{target_rel}' reaches into private internals of "
                    f"context '{target_ctx['name']}' (public_api: "
                    f"{target_ctx.get('public_api', [])})."
                )
            else:
                continue

            dedup_key = (source_rel, line, target_rel, kind)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            violations.append(
                {
                    "kind": kind,
                    "source_file": source_rel,
                    "line": line,
                    "source_context": source_ctx["name"],
                    "target_context": target_ctx["name"],
                    "target_file": target_rel,
                    "import_name": import_name,
                    "message": message,
                }
            )

    violations.sort(
        key=lambda item: (
            item["source_file"],
            item["line"],
            item["target_file"],
            item["kind"],
        )
    )
    return violations


# ------------------------------------------------------------------------------
# Open-Source Ecosystem Interop (tach, depcruise, beads)
# ------------------------------------------------------------------------------
def detect_external_tools(repo_root: Path | str) -> Dict[str, Any]:
    """Detect MIT/BSD open-source ecosystem tools configured in `repo_root`.

    Never raises if a tool or config file is absent. Checks:
      - `tach` (`tach-org/tach`, MIT): `tach.toml` + `shutil.which("tach")`.
      - `depcruise` (`dependency-cruiser`, MIT): `.dependency-cruiser.{js,cjs,json}`
        + `shutil.which("depcruise")`.
      - `beads` (`gastownhall/beads`, MIT): `.beads/issues.jsonl` (parsed in-process).
    """
    root = _normalize_repo_root(repo_root)

    # 1. tach (Python architectural boundary enforcer, MIT)
    tach_cfg = root / "tach.toml"
    tach_cfg_found = (not tach_cfg.is_symlink()) and tach_cfg.is_file()
    tach_bin = shutil.which("tach")

    # 2. depcruise / dependency-cruiser (JS/TS boundary enforcer, MIT)
    depcruise_cfg_rel: Optional[str] = None
    for candidate_name in DEPCRUISE_CONFIG_CANDIDATES:
        candidate = root / candidate_name
        if (not candidate.is_symlink()) and candidate.is_file():
            depcruise_cfg_rel = candidate_name
            break
    depcruise_bin = shutil.which("depcruise")

    # 3. beads (git-backed issue tracker JSONL, MIT)
    beads_dir = root / ".beads"
    beads_file = beads_dir / "issues.jsonl"
    beads_found = (
        (not beads_dir.is_symlink())
        and (not beads_file.is_symlink())
        and beads_file.is_file()
    )

    return {
        "tach": {
            "config_found": tach_cfg_found,
            "config_path": "tach.toml" if tach_cfg_found else None,
            "binary_found": tach_bin is not None,
            "binary_path": tach_bin,
            "available": bool(tach_cfg_found and tach_bin is not None),
        },
        "depcruise": {
            "config_found": depcruise_cfg_rel is not None,
            "config_path": depcruise_cfg_rel,
            "binary_found": depcruise_bin is not None,
            "binary_path": depcruise_bin,
            "available": bool(depcruise_cfg_rel is not None and depcruise_bin is not None),
        },
        "beads": {
            "config_found": beads_found,
            "config_path": ".beads/issues.jsonl" if beads_found else None,
            "available": beads_found,
        },
    }


def _extract_blocker_ids(issue: Dict[str, Any]) -> List[str]:
    """Extract blocking dependency issue IDs from a beads JSONL issue object."""
    blockers: List[str] = []

    # Standard beads `dependencies` array: [{"depends_on_id": "...", "type": "blocks"}]
    deps = issue.get("dependencies")
    if isinstance(deps, list):
        for dep in deps:
            if isinstance(dep, str) and dep.strip():
                blockers.append(dep.strip())
            elif isinstance(dep, dict):
                dep_type = str(dep.get("type", "blocks")).strip().lower()
                if dep_type in ("", "blocks", "blocked_by", "parent-child", "depends_on"):
                    dep_id = dep.get("depends_on_id") or dep.get("id")
                    if isinstance(dep_id, str) and dep_id.strip():
                        blockers.append(dep_id.strip())

    # Alternative flat `blocked_by` list of issue IDs.
    blocked_by = issue.get("blocked_by")
    if isinstance(blocked_by, list):
        for item in blocked_by:
            if isinstance(item, str) and item.strip():
                blockers.append(item.strip())

    return blockers


def read_ready_beads(
    repo_root: Path | str,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Read open, unblocked issues directly from `.beads/issues.jsonl`.

    Zero subprocess overhead: parses the JSONL ledger in-process with strict
    symlink/containment checks and a 2 MiB size ceiling.

    Inputs:
        repo_root (Path | str): Repository root directory.
        limit (Optional[int]): Optional max number of ready beads to return.

    Outputs:
        List[Dict[str, Any]]: Sorted list of compact ready-bead records.
    """
    root = _normalize_repo_root(repo_root)
    rel_beads = Path(".beads") / "issues.jsonl"
    raw_beads = root / rel_beads
    if not raw_beads.exists() and not raw_beads.is_symlink():
        return []

    resolved_beads = _ensure_no_symlinks_within_root(root, rel_beads)
    if not resolved_beads.is_file():
        return []

    content = _read_text_bounded(resolved_beads, max_bytes=MAX_FILE_BYTES)
    issues_by_id: Dict[str, Dict[str, Any]] = {}
    ordered_issues: List[Dict[str, Any]] = []

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        issue_id = str(obj.get("id", "")).strip()
        if not issue_id:
            continue
        issues_by_id[issue_id] = obj
        ordered_issues.append(obj)

    # Deduplicate by latest line per ID (JSONL append-log semantics).
    latest_issues = list(issues_by_id.values())

    ready: List[Dict[str, Any]] = []
    for issue in latest_issues:
        status = str(issue.get("status", "open")).strip().lower()
        if status in NON_READY_BEAD_STATUSES:
            continue

        # An issue is blocked if any referenced blocker is not in a closed state.
        is_blocked = False
        for blocker_id in _extract_blocker_ids(issue):
            blocker = issues_by_id.get(blocker_id)
            if blocker is None:
                is_blocked = True
                break
            blocker_status = str(blocker.get("status", "open")).strip().lower()
            if blocker_status not in CLOSED_BEAD_STATUSES:
                is_blocked = True
                break
        if is_blocked:
            continue

        raw_priority = issue.get("priority", 2)
        try:
            priority = int(raw_priority)
        except (TypeError, ValueError):
            priority = 2

        ready.append(
            {
                "id": str(issue.get("id", "")).strip(),
                "title": str(issue.get("title", "")).strip(),
                "priority": priority,
            }
        )

    ready.sort(key=lambda item: (item["priority"], item["id"]))
    if limit is not None and limit >= 0:
        return ready[:limit]
    return ready


def _run_tach_check(repo_root: Path, tach_binary: str) -> Dict[str, Any]:
    """Execute `["tach", "check"]` safely (`shell=False`, 30s timeout)."""
    try:
        proc = subprocess.run(
            [tach_binary, "check"],
            cwd=str(repo_root),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=EXTERNAL_TOOL_TIMEOUT_SECONDS,
            check=False,
        )
        output_lines = [
            ln.strip()
            for ln in (proc.stdout + "\n" + proc.stderr).splitlines()
            if ln.strip()
        ]
        summary = output_lines[0][:200] if output_lines else ("ok" if proc.returncode == 0 else "failed")
        return {
            "tool": "tach",
            "ran": True,
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "summary": summary,
        }
    except subprocess.TimeoutExpired:
        return {
            "tool": "tach",
            "ran": True,
            "ok": False,
            "returncode": 124,
            "summary": f"tach check timed out after {EXTERNAL_TOOL_TIMEOUT_SECONDS}s.",
        }
    except OSError as exc:
        return {
            "tool": "tach",
            "ran": False,
            "ok": False,
            "returncode": 1,
            "summary": str(exc),
        }


# ------------------------------------------------------------------------------
# Unified DDD Check & Low-Token Deterministic Preflight
# ------------------------------------------------------------------------------
def run_ddd_check(
    repo_root: Path | str,
    map_path: Optional[Path | str] = None,
    run_external: bool = True,
) -> Dict[str, Any]:
    """Run AST boundary checks plus optional external enforcers (`tach`).

    Inputs:
        repo_root (Path | str): Repository root directory.
        map_path (Optional[Path | str]): Optional explicit path to context map.
        run_external (bool): When True, run available external tools (e.g. `tach`).

    Outputs:
        Dict[str, Any]: Minimal structured dictionary:
                        `{ok, contexts_count, violations, external_checks, beads_ready_count}`.
    """
    root = _normalize_repo_root(repo_root)
    context_map = load_context_map(root, map_path=map_path)
    violations = check_python_boundaries(root, context_map)
    detected = detect_external_tools(root)
    ready_beads = read_ready_beads(root)

    external_checks: List[Dict[str, Any]] = []
    if run_external and detected["tach"]["available"]:
        external_checks.append(_run_tach_check(root, str(detected["tach"]["binary_path"])))
    elif detected["tach"]["config_found"]:
        external_checks.append(
            {
                "tool": "tach",
                "ran": False,
                "ok": True,
                "summary": "tach.toml found; binary not invoked."
                if not run_external
                else "tach.toml found; install `tach` to enable external checks.",
            }
        )

    if detected["depcruise"]["config_found"]:
        external_checks.append(
            {
                "tool": "depcruise",
                "ran": False,
                "ok": True,
                "summary": "depcruise config detected"
                + (" (binary available)" if detected["depcruise"]["binary_found"] else " (binary not found)"),
            }
        )

    external_ok = all(item.get("ok", True) for item in external_checks if item.get("ran"))
    return {
        "ok": (len(violations) == 0) and external_ok,
        "contexts_count": len(context_map["contexts"]),
        "violations": violations,
        "external_checks": external_checks,
        "beads_ready_count": len(ready_beads),
    }


def _summarize_active_claims(root: Path, target_paths: List[str]) -> Dict[str, Any]:
    """Read active non-expired advisory claims from `board/claims.json` if present."""
    claims_rel = Path("board") / "claims.json"
    raw_claims = root / claims_rel
    if not raw_claims.exists() and not raw_claims.is_symlink():
        return {"count": 0, "matching": []}

    try:
        resolved = _ensure_no_symlinks_within_root(root, claims_rel)
        if not resolved.is_file():
            return {"count": 0, "matching": []}
        data = json.loads(_read_text_bounded(resolved, max_bytes=MAX_FILE_BYTES))
    except (OSError, ValueError, json.JSONDecodeError):
        return {"count": 0, "matching": []}

    raw_map = data.get("claims", {}) if isinstance(data, dict) else {}
    if not isinstance(raw_map, dict):
        return {"count": 0, "matching": []}

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    active_count = 0
    matching: List[Dict[str, Any]] = []
    target_set = set(target_paths)

    for claimed_path, rec in sorted(raw_map.items()):
        if not isinstance(rec, dict):
            continue
        expires_at = str(rec.get("expires_at", ""))
        if expires_at and expires_at < now_iso:
            continue
        active_count += 1
        if target_set and claimed_path in target_set:
            matching.append(
                {
                    "path": claimed_path,
                    "seat_id": rec.get("seat_id"),
                }
            )

    return {"count": active_count, "matching": matching}


def _summarize_active_resources(root: Path) -> Dict[str, Any]:
    """Read active logical leases from `pact.resources` if state exists (read-only)."""
    try:
        from pact.resources import ResourceCoordinator, resolve_default_state_path

        state_path = resolve_default_state_path(root)
        if not state_path.is_file() or state_path.is_symlink():
            return {"active_leases": []}
        coord = ResourceCoordinator(state_path=state_path, repo_root=root)
        listed = coord.list_state()
        return {
            "active_leases": sorted(listed.get("leases", {}).keys()),
        }
    except Exception:
        return {"active_leases": []}


def preflight(
    repo_root: Path | str,
    paths: Optional[Iterable[str]] = None,
    map_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Generate a low-token deterministic preflight context payload (~100-150 tokens).

    Returns owning bounded contexts for `paths`, applicable domain invariants,
    required non-file resources, active claims/leases summary (only when
    present), and up to 5 ready beads from `.beads/issues.jsonl`.

    Inputs:
        repo_root (Path | str): Repository root directory.
        paths (Optional[Iterable[str]]): Repo-relative file paths to inspect.
        map_path (Optional[Path | str]): Optional explicit context map path.

    Outputs:
        Dict[str, Any]: Compact, deterministic preflight dictionary.
    """
    root = _normalize_repo_root(repo_root)
    normalized_paths: List[str] = []
    if paths is not None:
        for raw_p in paths:
            if not raw_p or not str(raw_p).strip():
                continue
            normalized_paths.append(_normalize_rel_path(str(raw_p)))

    # Load context map if present (explicit map_path errors propagate immediately).
    context_map: Optional[Dict[str, Any]] = None
    if map_path is not None:
        context_map = load_context_map(root, map_path=map_path)
    else:
        try:
            context_map = load_context_map(root)
        except FileNotFoundError:
            context_map = None

    matched_contexts: List[Dict[str, Any]] = []
    matched_names: Set[str] = set()
    unowned_paths: List[str] = []

    if context_map is not None:
        if normalized_paths:
            for rel_p in normalized_paths:
                ctx = resolve_context(context_map, rel_p)
                if ctx is None:
                    unowned_paths.append(rel_p)
                elif ctx["name"] not in matched_names:
                    matched_names.add(ctx["name"])
                    matched_contexts.append(ctx)
        else:
            matched_contexts = list(context_map.get("contexts", []))
            matched_names = {c["name"] for c in matched_contexts}

    # Deduplicate invariants and required non-file resources in deterministic order.
    invariants: List[str] = []
    seen_inv: Set[str] = set()
    resources: List[str] = []
    seen_res: Set[str] = set()

    for ctx in sorted(matched_contexts, key=lambda c: c["name"]):
        for inv in ctx.get("invariants", []):
            if inv not in seen_inv:
                seen_inv.add(inv)
                invariants.append(inv)
        for res in ctx.get("resources", []):
            if res not in seen_res:
                seen_res.add(res)
                resources.append(res)

    ready_beads = read_ready_beads(root, limit=PREFLIGHT_MAX_BEADS)
    claims_summary = _summarize_active_claims(root, normalized_paths)
    resources_summary = _summarize_active_resources(root)

    payload: Dict[str, Any] = {
        "contexts": sorted(matched_names),
        "invariants": invariants,
        "resources": resources,
        "beads_ready": ready_beads,
    }
    if unowned_paths:
        payload["unowned_paths"] = unowned_paths
    if claims_summary["count"] > 0 or resources_summary["active_leases"]:
        payload["active"] = {
            "claims_count": claims_summary["count"],
            "matching_claims": claims_summary["matching"],
            "resource_leases": resources_summary["active_leases"],
        }

    return payload


# ------------------------------------------------------------------------------
# Standalone CLI (`python3 -m pact.ddd`)
# ------------------------------------------------------------------------------
def _parse_paths_arg(raw_paths: Optional[List[str]]) -> List[str]:
    """Flatten whitespace-separated and comma-separated `--paths` CLI arguments."""
    if not raw_paths:
        return []
    parsed: List[str] = []
    for item in raw_paths:
        for piece in item.split(","):
            cleaned = piece.strip()
            if cleaned:
                parsed.append(cleaned)
    return parsed


def _emit(payload: Dict[str, Any], as_json: bool, human_lines: List[str]) -> None:
    """Emit either canonical compact JSON or human-readable summary lines."""
    if as_json:
        print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    else:
        for line in human_lines:
            print(line)


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint for `python3 -m pact.ddd {init,check,preflight}`."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root",
        type=Path,
        default=argparse.SUPPRESS,
        help="Repository root directory (default: current working directory).",
    )
    common.add_argument(
        "--map",
        dest="map_path",
        type=Path,
        default=argparse.SUPPRESS,
        help="Explicit context map path relative to --root (default: magi_contexts.json).",
    )
    common.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit compact machine-readable JSON output.",
    )

    parser = argparse.ArgumentParser(
        prog="python3 -m pact.ddd",
        description="Magi Pact DDD Bounded Context enforcer & ecosystem interop.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser(
        "init",
        parents=[common],
        help="Initialize a starter magi_contexts.json in the repository.",
    )
    p_init.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing context map if present.",
    )

    # check
    p_check = sub.add_parser(
        "check",
        parents=[common],
        help="Check Python AST cross-context boundaries and available external enforcers.",
    )
    p_check.add_argument(
        "--no-external",
        action="store_true",
        help="Skip invoking external boundary tools such as tach.",
    )

    # preflight
    p_pre = sub.add_parser(
        "preflight",
        parents=[common],
        help="Emit a low-token deterministic preflight context summary.",
    )
    p_pre.add_argument(
        "--paths",
        nargs="*",
        default=None,
        help="Repo-relative paths to resolve (space or comma separated).",
    )

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    root = getattr(args, "root", Path.cwd())
    map_path = getattr(args, "map_path", None)
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.command == "init":
            res = init_context_map(root, map_path=map_path, force=bool(args.force))
            if res["ok"]:
                _emit(
                    res,
                    as_json,
                    [f"Initialized context map at {res['path']} ({res['contexts_count']} contexts)."],
                )
                return 0
            _emit(res, as_json, [f"Error: {res.get('error', 'init failed')}"])
            return 1

        if args.command == "check":
            res = run_ddd_check(
                root,
                map_path=map_path,
                run_external=not bool(args.no_external),
            )
            lines = [
                f"DDD Check: {'PASS' if res['ok'] else 'FAIL'} "
                f"(contexts={res['contexts_count']}, violations={len(res['violations'])}, "
                f"beads_ready={res['beads_ready_count']})"
            ]
            for viol in res["violations"]:
                lines.append(
                    f"  - [{viol['kind']}] {viol['source_file']}:{viol['line']} "
                    f"({viol['source_context']} -> {viol['target_context']}): {viol['message']}"
                )
            _emit(res, as_json, lines)
            return 0 if res["ok"] else 1

        if args.command == "preflight":
            target_paths = _parse_paths_arg(args.paths)
            res = preflight(root, paths=target_paths or None, map_path=map_path)
            lines = [
                f"Contexts: {', '.join(res['contexts']) or '(none)'}",
                f"Invariants ({len(res['invariants'])}):",
                *[f"  - {inv}" for inv in res["invariants"]],
                f"Resources: {', '.join(res['resources']) or '(none)'}",
                f"Ready beads ({len(res['beads_ready'])}):",
                *[f"  - [{b['id']}] (P{b['priority']}) {b['title']}" for b in res["beads_ready"]],
            ]
            _emit(res, as_json, lines)
            return 0

    except (ValueError, FileNotFoundError, OSError) as exc:
        err_payload = {"ok": False, "error": str(exc)}
        _emit(err_payload, as_json, [f"Error: {exc}"])
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
