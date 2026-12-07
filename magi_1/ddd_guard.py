#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - EXECUTABLE DDD BOUNDED-CONTEXT AST GUARD
# ==============================================================================
# PROGRAM:       magi_1/ddd_guard.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Zero-dependency Python 3.9+ stdlib AST boundary verifier
#                inspired by MIT tach-org/tach and BSD import-linter. Reads a
#                ddd_contexts.json manifest and enforces declared cross-context
#                dependencies, forbidden edges, public_api encapsulation, and
#                acyclic context graphs (Kahn's topological sort) with exit-code
#                2 boundary-violation feedback and strict symlink containment.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial executable DDD bounded-context AST guard with
#                       Kahn cycle detection, public_api checks, and JSON CLI.
# ==============================================================================

"""Executable Domain-Driven Design (DDD) bounded-context AST guard.

Manifest Schema (``ddd_contexts.json``)
---------------------------------------
.. code-block:: json

    {
      "contexts": {
        "core": {
          "paths": ["src/core"],
          "depends_on": [],
          "public_api": ["src/core/api.py"]
        },
        "billing": {
          "paths": ["src/billing"],
          "depends_on": ["core"],
          "forbidden": ["auth"]
        }
      }
    }

Exit Codes
----------
- ``0``: All DDD boundaries passed, or no default ``ddd_contexts.json`` exists
  (reports ``status: "no_manifest"``).
- ``2``: One or more DDD boundary violations or context dependency cycles were
  detected (Claude Code Agent Teams exit-code-2 feedback pattern).
- ``1``: Invalid CLI arguments, missing explicit manifest, invalid JSON/schema,
  or path containment / symlink-chain security violation.
"""

from __future__ import annotations

import argparse
import ast
import heapq
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# ------------------------------------------------------------------------------
# Constants & Security Rules
# ------------------------------------------------------------------------------
# Default manifest filename looked up inside the target root directory.
DEFAULT_MANIFEST_NAME: str = "ddd_contexts.json"

# Standard exit codes following the exit-code-2 boundary-feedback convention.
EXIT_OK: int = 0
EXIT_ERROR: int = 1
EXIT_VIOLATION: int = 2

# Maximum bytes read per source or manifest file (2 MiB OOM guard).
MAX_READ_BYTES: int = 2 * 1024 * 1024

# Directories skipped when walking Python source files inside the target root.
SKIP_DIRS: Set[str] = {
    ".git",
    ".magi_local",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
}

# Common source-root prefixes used as secondary import-resolution aliases.
SOURCE_ROOT_PREFIXES: Tuple[str, ...] = ("src/", "lib/")

# Pattern matching Windows drive-letter prefixes (e.g., "C:" or "D:/foo").
WINDOWS_DRIVE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")


# ------------------------------------------------------------------------------
# Path Containment & Symlink-Chain Security Guards
# ------------------------------------------------------------------------------
def validate_root_dir(root_dir: Path) -> Path:
    """Validate that the target root directory exists and is not a symlink.

    Args:
        root_dir: Candidate project or room root directory.

    Returns:
        Path: Canonical resolved root directory path.

    Raises:
        ValueError: If root_dir is a symlink, missing, or not a directory.
    """
    # Refuse symlinks at the root boundary so analysis cannot be redirected.
    if root_dir.is_symlink():
        raise ValueError("Security error: target root directory cannot be a symlink.")
    resolved = root_dir.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"Target root directory does not exist or is not a directory: {root_dir}")
    return resolved


def assert_no_symlink_in_chain(path: Path, root: Path) -> Path:
    """Verify lexical containment inside root and reject any symlink in the chain.

    Args:
        path: Candidate file or directory path inside ``root``.
        root: Canonical non-symlink root directory.

    Returns:
        Path: Normalized path guaranteed to remain inside ``root``.

    Raises:
        ValueError: If any component is a symlink or escapes ``root``.
    """
    # Step 1: Reject symlinked roots immediately.
    if root.is_symlink():
        raise ValueError("Security error: root directory cannot be a symlink.")
    root_resolved = root.resolve()

    # Step 2: Verify lexical containment without dereferencing symlinks.
    norm_root = os.path.normpath(os.path.abspath(str(root)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    if norm_target != norm_root and not norm_target.startswith(norm_root + os.sep):
        raise ValueError(f"Security error: path '{path}' escapes target root.")

    # Step 3: Walk every relative component from root and fail closed on symlinks.
    rel = Path(norm_target).relative_to(Path(norm_root))
    if ".." in rel.parts:
        raise ValueError(f"Security error: path '{path}' contains parent traversal.")
    current = Path(norm_root)
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Security error: symlink detected in path chain: {part}")

    # Step 4: Confirm the resolved parent stays strictly inside resolved root.
    safe_path = Path(norm_target)
    if safe_path != Path(norm_root):
        try:
            safe_path.parent.resolve().relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("Security error: resolved parent escapes target root.") from exc
    return safe_path


def normalize_manifest_rel_path(raw_path: str, root: Path) -> str:
    """Validate and normalize a relative path declared inside ddd_contexts.json.

    Args:
        raw_path: Relative POSIX or OS path string from the manifest.
        root: Canonical target root directory.

    Returns:
        str: Clean POSIX relative path without leading/trailing slashes.

    Raises:
        ValueError: If the path is empty, absolute, traverses '..', or hits a symlink.
    """
    # Step 1: Reject non-strings and embedded null bytes.
    if not isinstance(raw_path, str):
        raise ValueError("Manifest path entries must be strings.")
    if "\x00" in raw_path:
        raise ValueError("Security error: manifest path cannot contain null bytes.")

    # Step 2: Reject empty strings, '.', absolute paths, and Windows drive prefixes.
    cleaned = raw_path.replace("\\", "/").strip().strip("/")
    if not cleaned or cleaned == ".":
        raise ValueError("Invalid manifest path: cannot be empty or '.'.")
    if raw_path.replace("\\", "/").strip().startswith("/") or WINDOWS_DRIVE_RE.match(cleaned):
        raise ValueError(f"Security error: manifest path must be relative: {raw_path!r}")

    candidate = Path(cleaned)
    if candidate.is_absolute() or ".." in candidate.parts or "." in candidate.parts:
        raise ValueError(f"Security error: invalid relative manifest path: {raw_path!r}")

    # Step 3: Enforce symlink-chain rejection and root containment.
    safe_full = assert_no_symlink_in_chain(root / candidate, root)
    rel = safe_full.relative_to(root)
    return rel.as_posix()


# ------------------------------------------------------------------------------
# Manifest Loading & Schema Validation
# ------------------------------------------------------------------------------
def load_manifest(
    root: Path, manifest_path: Optional[Path] = None
) -> Tuple[Optional[Path], Optional[Dict[str, Dict[str, List[str]]]]]:
    """Load and validate a ``ddd_contexts.json`` bounded-context manifest.

    Args:
        root: Canonical target root directory.
        manifest_path: Optional explicit manifest path (must exist if provided).

    Returns:
        Tuple[Optional[Path], Optional[Dict[str, Dict[str, List[str]]]]]:
            ``(resolved_manifest_path, normalized_contexts)`` or ``(None, None)``
            when no explicit manifest was supplied and the default file is absent.

    Raises:
        ValueError: If the manifest is missing (when explicit), symlinked,
            escapes root, exceeds size limits, or fails schema validation.
    """
    # Step 1: Resolve target manifest path with strict containment.
    if manifest_path is not None:
        candidate = manifest_path if manifest_path.is_absolute() else (root / manifest_path)
        safe_manifest = assert_no_symlink_in_chain(candidate, root)
        if not safe_manifest.exists() or not safe_manifest.is_file():
            raise ValueError(f"Manifest file not found: {manifest_path}")
    else:
        candidate = root / DEFAULT_MANIFEST_NAME
        safe_manifest = assert_no_symlink_in_chain(candidate, root)
        if not safe_manifest.exists():
            return None, None
        if not safe_manifest.is_file():
            raise ValueError(f"Default manifest path is not a regular file: {candidate}")

    # Step 2: Read bounded bytes and parse JSON safely.
    try:
        if safe_manifest.stat().st_size > MAX_READ_BYTES:
            raise ValueError("Manifest file exceeds 2 MiB safety limit.")
        raw_data = json.loads(safe_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse manifest JSON: {exc}") from exc

    # Step 3: Validate top-level 'contexts' object and normalize each context entry.
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("contexts"), dict):
        raise ValueError("Manifest must be a JSON object containing a 'contexts' dictionary.")

    raw_contexts: Dict[str, Any] = raw_data["contexts"]
    contexts: Dict[str, Dict[str, List[str]]] = {}
    for ctx_name, ctx_spec in raw_contexts.items():
        if not isinstance(ctx_name, str) or not ctx_name.strip():
            raise ValueError("Context names must be non-empty strings.")
        if not isinstance(ctx_spec, dict):
            raise ValueError(f"Context '{ctx_name}' definition must be a JSON object.")

        # Validate required 'paths' list.
        raw_paths = ctx_spec.get("paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ValueError(f"Context '{ctx_name}' must declare a non-empty 'paths' list.")
        norm_paths = [normalize_manifest_rel_path(p, root) for p in raw_paths]

        # Validate optional 'depends_on', 'forbidden', and 'public_api' lists.
        depends_on = _validate_str_list(ctx_spec.get("depends_on", []), ctx_name, "depends_on")
        forbidden = _validate_str_list(ctx_spec.get("forbidden", []), ctx_name, "forbidden")
        raw_public = ctx_spec.get("public_api", [])
        if not isinstance(raw_public, list):
            raise ValueError(f"Context '{ctx_name}' field 'public_api' must be a list.")
        public_api = [normalize_manifest_rel_path(p, root) for p in raw_public]

        contexts[ctx_name] = {
            "paths": norm_paths,
            "depends_on": depends_on,
            "forbidden": forbidden,
            "public_api": public_api,
        }

    # Step 4: Verify all referenced context names exist in the manifest.
    known_contexts = set(contexts.keys())
    for ctx_name, spec in contexts.items():
        for dep in spec["depends_on"]:
            if dep not in known_contexts:
                raise ValueError(
                    f"Context '{ctx_name}' depends_on unknown context '{dep}'."
                )
        for forb in spec["forbidden"]:
            if forb not in known_contexts:
                raise ValueError(
                    f"Context '{ctx_name}' lists unknown forbidden context '{forb}'."
                )

    return safe_manifest, contexts


def _validate_str_list(value: Any, ctx_name: str, field_name: str) -> List[str]:
    """Validate that a manifest field is a list of non-empty strings.

    Args:
        value: Candidate JSON value.
        ctx_name: Owning context name for error messages.
        field_name: Manifest field name for error messages.

    Returns:
        List[str]: Validated list of stripped strings.

    Raises:
        ValueError: If value is not a list of non-empty strings.
    """
    if not isinstance(value, list):
        raise ValueError(f"Context '{ctx_name}' field '{field_name}' must be a list.")
    cleaned: List[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"Context '{ctx_name}' field '{field_name}' entries must be non-empty strings."
            )
        cleaned.append(item.strip())
    return cleaned


# ------------------------------------------------------------------------------
# Intra-Repo Module Indexing & Context Resolution
# ------------------------------------------------------------------------------
def collect_python_files(root: Path) -> List[str]:
    """Walk root without following symlinks and return sorted relative .py paths.

    Args:
        root: Canonical target root directory.

    Returns:
        List[str]: Sorted POSIX relative paths to regular ``.py`` files.
    """
    py_files: List[str] = []
    # Walk with followlinks=False so symlinked directories are never traversed.
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current_dir = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        # Prune skipped directories and any symlinked subdirectories.
        dirnames[:] = [
            dname
            for dname in dirnames
            if dname not in SKIP_DIRS and not (current_dir / dname).is_symlink()
        ]
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            file_path = current_dir / fname
            if file_path.is_symlink() or not file_path.is_file():
                continue
            rel = file_path.relative_to(root).as_posix()
            py_files.append(rel)
    py_files.sort()
    return py_files


def _path_matches_prefix(rel_path: str, prefix: str) -> bool:
    """Return True if rel_path equals prefix or resides underneath prefix.

    Args:
        rel_path: Normalized POSIX relative file path.
        prefix: Normalized POSIX relative file or directory prefix.

    Returns:
        bool: True on exact match or strict subdirectory containment.
    """
    return rel_path == prefix or rel_path.startswith(prefix + "/")


def resolve_file_context(
    rel_path: str, contexts: Dict[str, Dict[str, List[str]]]
) -> Optional[str]:
    """Map a repository-relative Python file path to its most specific context.

    Longest-prefix matching ensures nested sub-contexts take precedence over
    broader parent paths when multiple contexts are declared.

    Args:
        rel_path: Normalized POSIX relative path (e.g., ``src/core/api.py``).
        contexts: Normalized contexts dictionary from the manifest.

    Returns:
        Optional[str]: Matching bounded context name, or None if unmanaged.
    """
    best_ctx: Optional[str] = None
    best_len: int = -1
    for ctx_name, spec in contexts.items():
        for prefix in spec["paths"]:
            if _path_matches_prefix(rel_path, prefix) and len(prefix) > best_len:
                best_ctx = ctx_name
                best_len = len(prefix)
    return best_ctx


def build_module_index(py_files: List[str]) -> Dict[str, str]:
    """Build a mapping from dotted Python module names to relative file paths.

    Registers canonical repo-root dotted names (e.g., ``src.core.api``) and
    secondary ``src/`` or ``lib/`` stripped aliases (e.g., ``core.api``) so
    both full-path and src-layout imports resolve deterministically.

    Args:
        py_files: Sorted list of relative POSIX ``.py`` file paths.

    Returns:
        Dict[str, str]: Mapping of dotted module name to relative POSIX file path.
    """
    index: Dict[str, str] = {}
    aliases: Dict[str, str] = {}

    for rel in py_files:
        # Convert POSIX path to canonical dotted module name.
        canonical = _rel_path_to_module(rel)
        if canonical:
            index[canonical] = rel

        # Register secondary aliases when files live under common src/ or lib/ roots.
        for prefix in SOURCE_ROOT_PREFIXES:
            if rel.startswith(prefix):
                trimmed = rel[len(prefix) :]
                alias = _rel_path_to_module(trimmed)
                if alias and alias not in aliases:
                    aliases[alias] = rel

    # Merge secondary aliases only where they do not shadow canonical top-level modules.
    for alias, rel in aliases.items():
        if alias not in index:
            index[alias] = rel
    return index


def _rel_path_to_module(rel_path: str) -> str:
    """Convert a relative POSIX Python file path to its dotted module name.

    Args:
        rel_path: Relative POSIX path ending in ``.py``.

    Returns:
        str: Dotted module name (empty string for root ``__init__.py``).
    """
    without_ext = rel_path[:-3] if rel_path.endswith(".py") else rel_path
    parts = [p for p in without_ext.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _package_parts_for_file(rel_path: str) -> List[str]:
    """Return the enclosing package path segments for a relative Python file.

    Args:
        rel_path: Relative POSIX path to a Python source file.

    Returns:
        List[str]: Package path segments used to resolve relative imports.
    """
    parts = rel_path.split("/")
    # Both pkg/__init__.py and pkg/mod.py have enclosing package parts ['pkg'].
    return parts[:-1]


def _resolve_relative_base(rel_path: str, level: int, module: Optional[str]) -> Optional[str]:
    """Resolve a relative ``from ... import ...`` target to a repo-relative module.

    Args:
        rel_path: Relative POSIX path of the importing file.
        level: Number of leading dots in the relative import (>= 1).
        module: Optional module suffix after the leading dots.

    Returns:
        Optional[str]: Resolved dotted module name, or None if it escapes root.
    """
    pkg_parts = _package_parts_for_file(rel_path)
    # level=1 stays in current package; level=2 ascends one parent package, etc.
    ascend = level - 1
    if ascend > len(pkg_parts):
        return None
    base_parts = pkg_parts[: len(pkg_parts) - ascend]
    if module:
        base_parts.extend(seg for seg in module.split(".") if seg)
    return ".".join(base_parts)


def _lookup_module_path(module_name: str, module_index: Dict[str, str]) -> Optional[str]:
    """Resolve a dotted module name to a repository-relative file path.

    Args:
        module_name: Dotted module name (e.g., ``src.core.api``).
        module_index: Prebuilt mapping from dotted names to relative file paths.

    Returns:
        Optional[str]: Matched relative POSIX path, or None for external imports.
    """
    if not module_name:
        return None
    if module_name in module_index:
        return module_index[module_name]
    # Walk upward in case an import targets a package whose submodule is external/namespace.
    parts = module_name.split(".")
    while len(parts) > 1:
        parts.pop()
        prefix = ".".join(parts)
        if prefix in module_index:
            return module_index[prefix]
    return None


def extract_imported_targets(
    source_rel: str, tree: ast.AST, module_index: Dict[str, str]
) -> List[Tuple[int, str, str]]:
    """Extract all resolved intra-repo import targets from a parsed Python AST.

    Args:
        source_rel: Relative POSIX path of the source file being inspected.
        tree: Parsed AST for ``source_rel``.
        module_index: Mapping from dotted module names to repo-relative paths.

    Returns:
        List[Tuple[int, str, str]]: List of ``(line_no, raw_import, target_rel_path)``.
    """
    targets: List[Tuple[int, str, str]] = []

    for node in ast.walk(tree):
        # Case 1: Plain `import a.b, c.d` statements.
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _lookup_module_path(alias.name, module_index)
                if resolved is not None:
                    targets.append((node.lineno, alias.name, resolved))

        # Case 2: `from x.y import z` and relative `from . import z` statements.
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base_mod = _resolve_relative_base(source_rel, node.level, node.module)
                if base_mod is None:
                    continue
            else:
                base_mod = node.module or ""

            for alias in node.names:
                if alias.name == "*":
                    resolved = _lookup_module_path(base_mod, module_index)
                    if resolved is not None:
                        targets.append((node.lineno, f"{base_mod}.*", resolved))
                    continue

                # Prefer resolving `base_mod.alias` when alias is itself a submodule.
                candidate_sub = f"{base_mod}.{alias.name}" if base_mod else alias.name
                if candidate_sub in module_index:
                    targets.append((node.lineno, candidate_sub, module_index[candidate_sub]))
                    continue

                # Otherwise resolve the enclosing module `base_mod`.
                resolved = _lookup_module_path(base_mod, module_index)
                if resolved is not None:
                    display = f"{base_mod}.{alias.name}" if base_mod else alias.name
                    targets.append((node.lineno, display, resolved))

    return targets


# ------------------------------------------------------------------------------
# Cycle Detection (Kahn's Topological Sort)
# ------------------------------------------------------------------------------
def detect_context_cycles(
    context_names: Set[str], edges: Set[Tuple[str, str]]
) -> List[List[str]]:
    """Detect dependency cycles across bounded contexts using Kahn's algorithm.

    First runs Kahn's topological sort to identify whether the directed context
    graph contains any cycles. When nodes remain unvisited (in-degree > 0),
    extracts deterministic elementary cycle paths for actionable reporting.

    Args:
        context_names: Set of all declared bounded context names.
        edges: Set of directed ``(source_context, target_context)`` edges.

    Returns:
        List[List[str]]: Sorted list of cycle paths (each ending with its start
            node, e.g., ``["a", "b", "a"]``), or an empty list if acyclic.
    """
    # Step 1: Build adjacency list and in-degree counts ignoring self-loops.
    adj: Dict[str, List[str]] = {name: [] for name in context_names}
    in_degree: Dict[str, int] = {name: 0 for name in context_names}
    for src, dst in sorted(edges):
        if src == dst or src not in context_names or dst not in context_names:
            continue
        adj[src].append(dst)
        in_degree[dst] += 1

    # Step 2: Run Kahn's topological sort using a min-heap for deterministic order.
    heap: List[str] = [name for name, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    visited: Set[str] = set()
    while heap:
        node = heapq.heappop(heap)
        visited.add(node)
        for neighbor in adj[node]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                heapq.heappush(heap, neighbor)

    # Acyclic graph when Kahn's sort visits every context node.
    remaining = sorted(context_names - visited)
    if not remaining:
        return []

    # Step 3: Extract deterministic cycle paths among remaining nodes.
    remaining_set = set(remaining)
    cycles: List[List[str]] = []
    seen_canonical: Set[Tuple[str, ...]] = set()

    for start in remaining:
        # Bounded DFS from each remaining node to find simple cycles.
        stack: List[Tuple[str, List[str]]] = [(start, [start])]
        while stack:
            curr, path = stack.pop()
            for nxt in reversed(adj[curr]):
                if nxt not in remaining_set:
                    continue
                if nxt == start:
                    # Canonicalize cycle rotation so A->B->A is reported once.
                    min_idx = min(range(len(path)), key=lambda idx: path[idx])
                    rotated = path[min_idx:] + path[:min_idx]
                    canon_key = tuple(rotated)
                    if canon_key not in seen_canonical:
                        seen_canonical.add(canon_key)
                        cycles.append(rotated + [rotated[0]])
                elif nxt not in path:
                    stack.append((nxt, path + [nxt]))

    cycles.sort()
    return cycles


# ------------------------------------------------------------------------------
# Core DDD Boundary Evaluator
# ------------------------------------------------------------------------------
def is_public_api_target(target_rel: str, public_api_paths: List[str]) -> bool:
    """Return True if target_rel is exposed by the destination context's public_api.

    Args:
        target_rel: Normalized POSIX relative path of the imported module.
        public_api_paths: Declared ``public_api`` paths for the destination context.

    Returns:
        bool: True if ``public_api_paths`` is empty or ``target_rel`` matches one.
    """
    if not public_api_paths:
        return True
    for pub_entry in public_api_paths:
        if _path_matches_prefix(target_rel, pub_entry):
            return True
    return False


def evaluate_ddd_boundaries(
    root_dir: Path, manifest_path: Optional[Path] = None
) -> Tuple[int, Dict[str, Any]]:
    """Run full AST bounded-context boundary verification on a target root.

    Args:
        root_dir: Project or room root directory to inspect.
        manifest_path: Optional explicit path to ``ddd_contexts.json``.

    Returns:
        Tuple[int, Dict[str, Any]]: ``(exit_code, structured_report)``.
    """
    # Step 1: Validate root and load/validate the bounded-context manifest.
    resolved_root = validate_root_dir(root_dir)
    resolved_manifest, contexts = load_manifest(resolved_root, manifest_path)

    # Gracefully report no_manifest (exit 0) when default manifest is absent.
    if resolved_manifest is None or contexts is None:
        return (
            EXIT_OK,
            {
                "status": "no_manifest",
                "ok": True,
                "root": str(resolved_root),
                "manifest": None,
                "contexts": [],
                "files_scanned": 0,
                "violations": [],
                "cycles": [],
                "summary": "No ddd_contexts.json manifest configured.",
            },
        )

    # Step 2: Index all Python source files inside the validated root.
    py_files = collect_python_files(resolved_root)
    module_index = build_module_index(py_files)

    violations: List[Dict[str, Any]] = []
    graph_edges: Set[Tuple[str, str]] = set()
    files_scanned: int = 0

    # Seed the context graph with declared depends_on edges for cycle detection.
    for ctx_name, spec in contexts.items():
        for dep in spec["depends_on"]:
            graph_edges.add((ctx_name, dep))

    # Step 3: Parse each Python file belonging to a bounded context via AST.
    for rel_path in py_files:
        src_ctx = resolve_file_context(rel_path, contexts)
        if src_ctx is None:
            continue
        files_scanned += 1
        full_path = assert_no_symlink_in_chain(resolved_root / rel_path, resolved_root)
        try:
            if full_path.stat().st_size > MAX_READ_BYTES:
                continue
            source_text = full_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source_text, filename=rel_path)
        except SyntaxError as exc:
            violations.append(
                {
                    "kind": "syntax_error",
                    "source_file": rel_path,
                    "line": exc.lineno or 1,
                    "source_context": src_ctx,
                    "target_context": src_ctx,
                    "target_file": rel_path,
                    "import": "",
                    "message": f"SyntaxError while parsing {rel_path}: {exc.msg}",
                }
            )
            continue

        src_spec = contexts[src_ctx]
        allowed_deps = set(src_spec["depends_on"])
        forbidden_deps = set(src_spec["forbidden"])

        # Step 4: Inspect every resolved intra-repo import against boundary rules.
        for line_no, raw_import, target_rel in extract_imported_targets(
            rel_path, tree, module_index
        ):
            dst_ctx = resolve_file_context(target_rel, contexts)
            if dst_ctx is None or dst_ctx == src_ctx:
                continue

            graph_edges.add((src_ctx, dst_ctx))

            # Rule A: Explicitly forbidden cross-context dependency.
            if dst_ctx in forbidden_deps:
                violations.append(
                    {
                        "kind": "forbidden_dependency",
                        "source_file": rel_path,
                        "line": line_no,
                        "source_context": src_ctx,
                        "target_context": dst_ctx,
                        "target_file": target_rel,
                        "import": raw_import,
                        "message": (
                            f"{rel_path}:{line_no} ({src_ctx}) imports forbidden "
                            f"context '{dst_ctx}' via '{raw_import}' ({target_rel})."
                        ),
                    }
                )
                continue

            # Rule B: Undeclared cross-context dependency (missing from depends_on).
            if dst_ctx not in allowed_deps:
                violations.append(
                    {
                        "kind": "undeclared_dependency",
                        "source_file": rel_path,
                        "line": line_no,
                        "source_context": src_ctx,
                        "target_context": dst_ctx,
                        "target_file": target_rel,
                        "import": raw_import,
                        "message": (
                            f"{rel_path}:{line_no} ({src_ctx}) imports undeclared "
                            f"dependency '{dst_ctx}' via '{raw_import}' ({target_rel})."
                        ),
                    }
                )
                continue

            # Rule C: Encapsulation violation when target declares public_api.
            dst_public_api = contexts[dst_ctx]["public_api"]
            if dst_public_api and not is_public_api_target(target_rel, dst_public_api):
                violations.append(
                    {
                        "kind": "public_api_violation",
                        "source_file": rel_path,
                        "line": line_no,
                        "source_context": src_ctx,
                        "target_context": dst_ctx,
                        "target_file": target_rel,
                        "import": raw_import,
                        "message": (
                            f"{rel_path}:{line_no} ({src_ctx}) imports private module "
                            f"'{target_rel}' of '{dst_ctx}' outside public_api "
                            f"{dst_public_api}."
                        ),
                    }
                )

    # Step 5: Detect cross-context dependency cycles via Kahn's topological sort.
    cycles = detect_context_cycles(set(contexts.keys()), graph_edges)
    for cycle in cycles:
        cycle_str = " -> ".join(cycle)
        violations.append(
            {
                "kind": "dependency_cycle",
                "source_file": resolved_manifest.relative_to(resolved_root).as_posix(),
                "line": 1,
                "source_context": cycle[0],
                "target_context": cycle[-2] if len(cycle) >= 2 else cycle[0],
                "target_file": "",
                "import": "",
                "message": f"Circular bounded-context dependency detected: {cycle_str}",
            }
        )

    passed = len(violations) == 0
    report: Dict[str, Any] = {
        "status": "pass" if passed else "fail",
        "ok": passed,
        "root": str(resolved_root),
        "manifest": resolved_manifest.relative_to(resolved_root).as_posix(),
        "contexts": sorted(contexts.keys()),
        "files_scanned": files_scanned,
        "violations": violations,
        "cycles": cycles,
        "summary": (
            f"PASS: {files_scanned} files scanned across {len(contexts)} contexts."
            if passed
            else f"FAIL: {len(violations)} DDD boundary violation(s) detected."
        ),
    }
    return (EXIT_OK if passed else EXIT_VIOLATION), report


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    """Parse CLI arguments, run the DDD boundary guard, and print output.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        int: 0 on pass/no_manifest, 2 on DDD violation, 1 on invalid manifest/path.
    """
    parser = argparse.ArgumentParser(
        description="Executable DDD bounded-context AST guard (stdlib-only)."
    )
    parser.add_argument(
        "--root",
        type=Path,
        required=True,
        help="Target project or room root directory to audit.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional path to ddd_contexts.json (defaults to <root>/ddd_contexts.json).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report on stdout.",
    )
    args = parser.parse_args(argv)

    try:
        exit_code, report = evaluate_ddd_boundaries(args.root, args.manifest)
    except ValueError as exc:
        err_report = {
            "status": "error",
            "ok": False,
            "error": str(exc),
            "violations": [],
            "cycles": [],
        }
        if args.json:
            print(json.dumps(err_report, indent=2, sort_keys=True))
        else:
            print(f"[ERROR] DDD Guard: {exc}", file=sys.stderr)
        return EXIT_ERROR

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        if report["status"] == "no_manifest":
            print(f"[PASS] DDD Guard: {report['summary']}")
        elif report["ok"]:
            print(f"[PASS] DDD Guard: {report['summary']}")
        else:
            print(f"[FAIL] DDD Guard: {report['summary']}")
            for item in report["violations"]:
                print(f"       - [{item['kind']}] {item['message']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
