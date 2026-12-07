#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - DOMAIN-DRIVEN DESIGN BOUNDED CONTEXT & ACL ENGINE
# ==============================================================================
# PROGRAM:       magi_0/ddd_engine.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Zero-dependency Domain-Driven Design (DDD) bounded context and
#                Anti-Corruption Layer (ACL) enforcement engine for MAGI_0.
#                Loads declarative magi_ddd.json rules, resolves file contexts,
#                enforces write-access isolation and secret/PII glob blocks, and
#                audits Python (AST) and JS/TS (regex) cross-context imports.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 0  Initial DDD bounded context, ACL, and import auditor.
# ==============================================================================

"""Domain-Driven Design bounded context and Anti-Corruption Layer (ACL) engine.

Provides both an importable Python API (for fsmcp_server.py and CI gates) and a
standalone CLI for initializing, querying, and auditing repository boundaries:

    python3 ddd_engine.py init [--repo PATH] [--force]
    python3 ddd_engine.py check [--repo PATH] [--json]
    python3 ddd_engine.py context <rel_path> [--repo PATH] [--json]

All checks fail closed on path traversal, absolute paths, NUL bytes, symlinks
on configuration files, and global or context-local protected file globs.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

# ------------------------------------------------------------------------------
# Constants & Default Configuration
# ------------------------------------------------------------------------------
# Default manifest filename stored at the repository root.
DDD_CONFIG_FILENAME: str = "magi_ddd.json"

# Hard per-file read cap (2 MB) to prevent unbounded memory consumption.
MAX_READ_BYTES: int = 2 * 1024 * 1024

# Directories excluded from recursive repository import audits.
SKIP_DIRS: Set[str] = {
    ".git",
    ".magi_local",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
}

# JavaScript / TypeScript extensions supported by the regex import scanner.
JS_TS_EXTENSIONS: Set[str] = {".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"}

# Default forbidden secret and PII file globs enforced globally across all repos.
DEFAULT_GLOBAL_PROTECTED_GLOBS: List[str] = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_ed25519",
    ".aws/*",
    ".aws/**",
    ".ssh/*",
    ".ssh/**",
    "*.secret",
    "secrets.json",
]

# Clean fallback config used when a repository has no magi_ddd.json manifest yet.
DEFAULT_DDD_CONFIG: Dict[str, Any] = {
    "version": 1,
    "global_protected_globs": list(DEFAULT_GLOBAL_PROTECTED_GLOBS),
    "contexts": {},
}

# Starter manifest written by `ddd_engine.py init` to illustrate DDD boundaries.
STARTER_DDD_CONFIG: Dict[str, Any] = {
    "version": 1,
    "global_protected_globs": list(DEFAULT_GLOBAL_PROTECTED_GLOBS),
    "contexts": {
        "shared": {
            "paths": ["src/shared/**"],
            "allowed_deps": [],
            "acl_entrypoints": ["src/shared/api.py"],
            "protected_globs": [],
        },
        "billing": {
            "paths": ["src/billing/**"],
            "allowed_deps": ["shared"],
            "acl_entrypoints": ["src/billing/acl.py"],
            "protected_globs": ["*.pem", ".env"],
        },
        "identity": {
            "paths": ["src/identity/**"],
            "allowed_deps": ["shared"],
            "acl_entrypoints": ["src/identity/acl.py"],
            "protected_globs": ["*.key"],
        },
    },
}

# Regex patterns for extracting static and dynamic JS/TS module specifiers.
_JS_IMPORT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    # Matches: import ... from 'spec'  /  export ... from "spec"
    re.compile(r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""),
    # Matches: require('spec')  /  import('spec')
    re.compile(r"""\b(?:require|import)\s*\(\s*['"]([^'"]+)['"]\s*\)"""),
)


# ------------------------------------------------------------------------------
# Path Normalization & Glob Matching Helpers
# ------------------------------------------------------------------------------
def normalize_rel_path(rel_path: str) -> Tuple[Optional[str], Optional[str]]:
    """Validate and normalize a repository-relative POSIX path.

    Rejects empty paths, NUL bytes, absolute paths, Windows drive prefixes, and
    any parent-directory traversal (`..`) segments so all downstream checks
    operate on canonical POSIX strings.

    Args:
        rel_path: Raw relative path string supplied by a caller or tool.

    Returns:
        Tuple[Optional[str], Optional[str]]: (normalized_path, error_message).
    """
    if not isinstance(rel_path, str) or not rel_path.strip():
        return None, "empty path"
    if "\x00" in rel_path:
        return None, "NUL byte in path"

    # Reject Windows drive letters (e.g., C:\...) before slash normalization.
    if re.match(r"^[A-Za-z]:", rel_path):
        return None, "drive-qualified absolute path disallowed"

    # Normalize separators to POSIX forward slashes.
    cleaned = rel_path.replace("\\", "/").strip()
    if cleaned.startswith("/"):
        return None, "absolute path disallowed"

    # Split and inspect every segment for parent traversal or redundant dots.
    parts: List[str] = []
    for segment in cleaned.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            return None, "path traversal ('..') disallowed"
        parts.append(segment)

    if not parts:
        return None, "path resolves to repository root"

    return "/".join(parts), None


def _strip_leading_dot_slash(pattern: str) -> str:
    """Normalize slashes and strip leading ``./`` or ``/`` without touching dotfiles.

    Unlike ``str.lstrip('./')``, which would strip the leading dot from hidden
    filenames such as ``.env`` or ``.ssh/*``, this helper removes only explicit
    ``./`` prefixes and leading slashes.

    Args:
        pattern: Raw glob pattern string.

    Returns:
        str: Normalized glob pattern preserving leading dots on dotfiles.
    """
    cleaned = pattern.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _glob_to_regex(pattern: str, anchored_start: bool = True) -> re.Pattern[str]:
    """Translate a POSIX glob pattern supporting `**`, `*`, and `?` into regex.

    Args:
        pattern: Glob pattern using POSIX forward slashes.
        anchored_start: Whether to anchor the match at the start of the string.

    Returns:
        re.Pattern[str]: Compiled case-sensitive regular expression.
    """
    norm_pat = _strip_leading_dot_slash(pattern)
    regex_parts: List[str] = ["^" if anchored_start else "(?:^|/)"]
    idx = 0
    length = len(norm_pat)

    while idx < length:
        ch = norm_pat[idx]
        if ch == "*":
            # Handle recursive double-star glob syntax (`**` and `/**/`).
            if idx + 1 < length and norm_pat[idx + 1] == "*":
                if idx + 2 < length and norm_pat[idx + 2] == "/":
                    regex_parts.append("(?:.*/)?")
                    idx += 3
                    continue
                regex_parts.append(".*")
                idx += 2
                continue
            regex_parts.append("[^/]*")
            idx += 1
        elif ch == "?":
            regex_parts.append("[^/]")
            idx += 1
        else:
            regex_parts.append(re.escape(ch))
            idx += 1

    regex_parts.append("$")
    return re.compile("".join(regex_parts))


def _match_context_glob(norm_path: str, pattern: str) -> bool:
    """Match a normalized repository path against a root-anchored context glob.

    Args:
        norm_path: Canonical POSIX path without leading slash.
        pattern: Context path glob (e.g., ``src/billing/**``).

    Returns:
        bool: True if the path falls inside the glob pattern.
    """
    if not pattern:
        return False
    return _glob_to_regex(pattern, anchored_start=True).match(norm_path) is not None


def _match_protected_glob(norm_path: str, pattern: str) -> bool:
    """Match a normalized path against a secret or PII protection glob.

    Filename-only patterns (without ``/``) match both the full path and the
    basename of any nested file (e.g., ``.env`` matches ``config/.env``).
    Directory patterns (containing ``/``) match both at the repository root and
    under nested subdirectories (e.g., ``.ssh/*`` matches ``.ssh/id_rsa`` and
    ``backup/.ssh/id_rsa``).

    Args:
        norm_path: Canonical POSIX path without leading slash.
        pattern: Protected glob pattern.

    Returns:
        bool: True if the path matches the protected pattern.
    """
    if not pattern:
        return False
    clean_pat = _strip_leading_dot_slash(pattern)
    if "/" not in clean_pat:
        basename = PurePosixPath(norm_path).name
        pat_re = _glob_to_regex(clean_pat, anchored_start=True)
        return pat_re.match(norm_path) is not None or pat_re.match(basename) is not None

    # Directory-scoped glob matches at root or any nested subpath boundary.
    return _glob_to_regex(clean_pat, anchored_start=False).search(norm_path) is not None


def _pattern_specificity(pattern: str) -> int:
    """Compute a deterministic specificity score for tie-breaking context globs.

    Longer concrete path prefixes score higher than broad wildcards.

    Args:
        pattern: Glob pattern string.

    Returns:
        int: Specificity score (higher is more specific).
    """
    clean = _strip_leading_dot_slash(pattern)
    # Count characters before the first wildcard character.
    prefix_len = len(clean)
    for idx, ch in enumerate(clean):
        if ch in ("*", "?"):
            prefix_len = idx
            break
    return prefix_len


# ------------------------------------------------------------------------------
# Configuration Loading & Scaffolding
# ------------------------------------------------------------------------------
def load_ddd_config(repo_root: Path) -> Dict[str, Any]:
    """Load declarative DDD rules from ``<repo_root>/magi_ddd.json``.

    Returns clean default rules when ``magi_ddd.json`` is absent. Fails closed
    with ``ValueError`` if the config path is a symlink or contains invalid JSON
    or an unexpected top-level schema.

    Args:
        repo_root: Repository root directory.

    Returns:
        Dict[str, Any]: Validated DDD configuration dictionary.

    Raises:
        ValueError: If ``magi_ddd.json`` is a symlink, unreadable, or malformed.
    """
    root = Path(repo_root)
    config_path = root / DDD_CONFIG_FILENAME

    # Fail closed if the manifest is a symlink to an external location.
    if config_path.is_symlink():
        raise ValueError(f"Refusing to load symlinked DDD config: {config_path}")

    if not config_path.exists():
        return copy.deepcopy(DEFAULT_DDD_CONFIG)

    try:
        size = config_path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Cannot stat DDD config: {exc}") from exc
    if size > MAX_READ_BYTES:
        raise ValueError(f"DDD config exceeds {MAX_READ_BYTES} byte safety cap")

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid DDD config JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError("DDD config root must be a JSON object")

    # Normalize global_protected_globs and contexts with safe defaults.
    global_globs = raw.get("global_protected_globs")
    if global_globs is None:
        global_globs = list(DEFAULT_GLOBAL_PROTECTED_GLOBS)
    elif not isinstance(global_globs, list) or not all(isinstance(g, str) for g in global_globs):
        raise ValueError("global_protected_globs must be a list of strings")

    contexts_raw = raw.get("contexts", {})
    if not isinstance(contexts_raw, dict):
        raise ValueError("contexts must be a JSON object")

    normalized_contexts: Dict[str, Dict[str, List[str]]] = {}
    for ctx_name, ctx_cfg in contexts_raw.items():
        if not isinstance(ctx_name, str) or not isinstance(ctx_cfg, dict):
            raise ValueError(f"Invalid context entry: {ctx_name!r}")
        normalized_contexts[ctx_name] = {
            "paths": _require_str_list(ctx_cfg.get("paths", []), f"{ctx_name}.paths"),
            "allowed_deps": _require_str_list(
                ctx_cfg.get("allowed_deps", []), f"{ctx_name}.allowed_deps"
            ),
            "acl_entrypoints": _require_str_list(
                ctx_cfg.get("acl_entrypoints", []), f"{ctx_name}.acl_entrypoints"
            ),
            "protected_globs": _require_str_list(
                ctx_cfg.get("protected_globs", []), f"{ctx_name}.protected_globs"
            ),
        }

    return {
        "version": raw.get("version", 1),
        "global_protected_globs": list(global_globs),
        "contexts": normalized_contexts,
    }


def _require_str_list(value: Any, field_name: str) -> List[str]:
    """Validate that a manifest field is a list of strings.

    Args:
        value: Candidate field value.
        field_name: Dotted field name for error reporting.

    Returns:
        List[str]: Shallow copy of the validated string list.

    Raises:
        ValueError: If value is not a list of strings.
    """
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"DDD config field '{field_name}' must be a list of strings")
    return list(value)


def init_ddd_config(repo_root: Path, force: bool = False) -> Path:
    """Scaffold a starter ``magi_ddd.json`` manifest in ``repo_root``.

    Args:
        repo_root: Target repository directory.
        force: Overwrite an existing ``magi_ddd.json`` when True.

    Returns:
        Path: Path to the written configuration file.

    Raises:
        FileExistsError: If ``magi_ddd.json`` exists and ``force`` is False.
        ValueError: If the target path is a symlink.
    """
    root = Path(repo_root)
    config_path = root / DDD_CONFIG_FILENAME
    if config_path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {config_path}")
    if config_path.exists() and not force:
        raise FileExistsError(f"{config_path} already exists (use --force to overwrite)")

    root.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(STARTER_DDD_CONFIG, indent=2) + "\n"
    config_path.write_text(rendered, encoding="utf-8")
    return config_path


# ------------------------------------------------------------------------------
# Context Resolution & Write-Access Enforcement
# ------------------------------------------------------------------------------
def resolve_context(rel_path: str, config: Dict[str, Any]) -> Optional[str]:
    """Resolve a repository-relative path to its owning DDD bounded context.

    Checks every context's ``paths`` globs and ``acl_entrypoints``. When
    multiple contexts match, selects the most specific prefix match (breaking
    ties deterministically by context name).

    Args:
        rel_path: Repository-relative path string.
        config: Loaded DDD configuration dictionary.

    Returns:
        Optional[str]: Owning context name, or ``None`` if unscoped or invalid.
    """
    norm_path, err = normalize_rel_path(rel_path)
    if err is not None or norm_path is None:
        return None

    contexts = config.get("contexts", {})
    if not isinstance(contexts, dict):
        return None

    best_match: Optional[Tuple[int, str]] = None
    for ctx_name in sorted(contexts.keys()):
        ctx_cfg = contexts[ctx_name]
        if not isinstance(ctx_cfg, dict):
            continue
        patterns = list(ctx_cfg.get("paths", [])) + list(ctx_cfg.get("acl_entrypoints", []))
        for pat in patterns:
            if _match_context_glob(norm_path, pat):
                score = _pattern_specificity(pat)
                if best_match is None or score > best_match[0]:
                    best_match = (score, ctx_name)

    return best_match[1] if best_match is not None else None


def _is_acl_entrypoint(norm_path: str, ctx_cfg: Dict[str, Any]) -> bool:
    """Return True if ``norm_path`` matches any ACL entrypoint in ``ctx_cfg``.

    Args:
        norm_path: Canonical POSIX path.
        ctx_cfg: Context configuration dictionary.

    Returns:
        bool: True if the path is a declared ACL entrypoint.
    """
    for acl_pat in ctx_cfg.get("acl_entrypoints", []):
        if _match_context_glob(norm_path, acl_pat):
            return True
    return False


def check_write_access(
    rel_path: str,
    config: Dict[str, Any],
    caller_context: Optional[str] = None,
) -> Tuple[bool, str]:
    """Check whether a write to ``rel_path`` is permitted by DDD and secret rules.

    Enforces four fail-closed security layers in order:
      1. Path validation (rejects traversal ``..``, absolute paths, NUL bytes).
      2. Global protected globs (rejects ``.env``, ``*.pem``, ``.ssh/*``, etc.).
      3. Target context local ``protected_globs``.
      4. Bounded context isolation when ``caller_context`` is supplied:
         cross-context writes are rejected unless the target path is a declared
         ACL entrypoint of the target context or the target context is listed
         in ``caller_context``'s ``allowed_deps``.

    Args:
        rel_path: Target repository-relative path.
        config: Loaded DDD configuration dictionary.
        caller_context: Optional bounded context name of the writing agent/seat.

    Returns:
        Tuple[bool, str]: ``(allowed, human_readable_reason)``.
    """
    # Step 1: Reject unsafe, absolute, or traversal paths immediately.
    norm_path, err = normalize_rel_path(rel_path)
    if err is not None or norm_path is None:
        return False, f"Denied: invalid path '{rel_path}' ({err})"

    # Step 2: Reject any path matching global secret/PII protection globs.
    for glob_pat in config.get("global_protected_globs", []):
        if _match_protected_glob(norm_path, glob_pat):
            return (
                False,
                f"Denied: '{norm_path}' matches global protected glob '{glob_pat}'",
            )

    contexts = config.get("contexts", {})
    target_context = resolve_context(norm_path, config)

    # Step 3: Enforce target context local protected globs.
    if target_context is not None:
        target_cfg = contexts.get(target_context, {})
        for glob_pat in target_cfg.get("protected_globs", []):
            if _match_protected_glob(norm_path, glob_pat):
                return (
                    False,
                    f"Denied: '{norm_path}' matches protected glob '{glob_pat}' "
                    f"in context '{target_context}'",
                )

    # Step 4: If no caller context is bound, allow non-protected writes.
    if caller_context is None:
        scope_label = target_context if target_context is not None else "unscoped"
        return True, f"Allowed: write to '{norm_path}' (context: {scope_label})"

    # Step 5: Same-context writes are always permitted once protection checks pass.
    if target_context == caller_context:
        return True, f"Allowed: intra-context write in '{caller_context}'"

    # Step 6: Unscoped targets outside caller_context are denied by default.
    if target_context is None:
        return (
            False,
            f"Denied: caller '{caller_context}' cannot write outside its bounded "
            f"context to unscoped path '{norm_path}'",
        )

    # Step 7: Permit cross-context writes only via ACL entrypoint or allowed_deps.
    caller_cfg = contexts.get(caller_context, {})
    target_cfg = contexts.get(target_context, {})
    allowed_deps = set(caller_cfg.get("allowed_deps", []))

    if _is_acl_entrypoint(norm_path, target_cfg):
        return (
            True,
            f"Allowed: cross-context write from '{caller_context}' to ACL entrypoint "
            f"'{norm_path}' in '{target_context}'",
        )

    if target_context in allowed_deps:
        return (
            True,
            f"Allowed: cross-context write from '{caller_context}' to allowed "
            f"dependency '{target_context}'",
        )

    return (
        False,
        f"Denied: cross-context write from '{caller_context}' to '{target_context}' "
        f"('{norm_path}') violates bounded context isolation",
    )


# ------------------------------------------------------------------------------
# Cross-Context Import Auditing (Python AST + JS/TS Regex)
# ------------------------------------------------------------------------------
def _iter_source_files(repo_root: Path) -> Iterator[Path]:
    """Yield non-symlink Python and JS/TS source files under ``repo_root``.

    Args:
        repo_root: Repository root directory to walk.

    Yields:
        Path: Source file path.
    """
    for dirpath, dirnames, filenames in os.walk(repo_root, followlinks=False):
        current = Path(dirpath)
        kept: List[str] = []
        for dname in sorted(dirnames):
            if dname in SKIP_DIRS:
                continue
            dpath = current / dname
            if not dpath.is_symlink():
                kept.append(dname)
        dirnames[:] = kept

        for fname in sorted(filenames):
            fpath = current / fname
            if fpath.is_symlink():
                continue
            ext = fpath.suffix.lower()
            if ext == ".py" or ext in JS_TS_EXTENSIONS:
                yield fpath


def _extract_python_imports(source: str, rel_path: str) -> List[Tuple[int, str, List[str]]]:
    """Parse Python source with ``ast`` and produce candidate target paths.

    Args:
        source: Python file text.
        rel_path: Canonical POSIX path of the importing file.

    Returns:
        List[Tuple[int, str, List[str]]]: Tuples of ``(line_no, raw_spec, candidate_paths)``.
    """
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return []

    results: List[Tuple[int, str, List[str]]] = []
    file_dir = PurePosixPath(rel_path).parent

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                cands = _python_module_candidates(alias.name, level=0, file_dir=file_dir)
                results.append((node.lineno, alias.name, cands))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            level = node.level or 0
            # Check each imported symbol as a potential submodule first, then the module itself.
            for alias in node.names:
                if alias.name == "*":
                    spec = ("." * level) + mod
                    cands = _python_module_candidates(mod, level=level, file_dir=file_dir)
                    results.append((node.lineno, spec, cands))
                else:
                    combined = f"{mod}.{alias.name}" if mod else alias.name
                    spec = ("." * level) + combined
                    cands = _python_module_candidates(combined, level=level, file_dir=file_dir)
                    if mod:
                        cands.extend(
                            _python_module_candidates(mod, level=level, file_dir=file_dir)
                        )
                    results.append((node.lineno, spec, cands))

    return results


def _python_module_candidates(
    module_name: str,
    level: int,
    file_dir: PurePosixPath,
) -> List[str]:
    """Map a Python module reference to plausible repository-relative file paths.

    Args:
        module_name: Dotted Python module path (may be empty for ``from . import x``).
        level: Number of leading dots for relative imports (0 for absolute).
        file_dir: Parent POSIX directory of the importing file.

    Returns:
        List[str]: Ordered list of normalized candidate paths.
    """
    mod_parts = [p for p in module_name.split(".") if p]
    candidates: List[str] = []

    if level > 0:
        # Walk up (level - 1) parent directories from the importing file's package.
        base_parts = list(file_dir.parts)
        up_steps = level - 1
        if up_steps > len(base_parts):
            return []
        target_parts = base_parts[: len(base_parts) - up_steps] + mod_parts
        if target_parts:
            joined = "/".join(target_parts)
            candidates.extend([f"{joined}.py", f"{joined}/__init__.py"])
        return candidates

    if not mod_parts:
        return []

    joined = "/".join(mod_parts)
    # Support both root-level packages (`billing/acl.py`) and `src/` layouts (`src/billing/acl.py`).
    candidates.extend(
        [
            f"{joined}.py",
            f"{joined}/__init__.py",
            f"src/{joined}.py",
            f"src/{joined}/__init__.py",
        ]
    )
    return candidates


def _extract_js_ts_imports(source: str, rel_path: str) -> List[Tuple[int, str, List[str]]]:
    """Extract JS/TS import and require specifiers using regular expressions.

    Args:
        source: JavaScript or TypeScript file text.
        rel_path: Canonical POSIX path of the importing file.

    Returns:
        List[Tuple[int, str, List[str]]]: Tuples of ``(line_no, raw_spec, candidate_paths)``.
    """
    results: List[Tuple[int, str, List[str]]] = []
    file_dir = PurePosixPath(rel_path).parent

    for line_no, line in enumerate(source.splitlines(), start=1):
        # Skip single-line comments to avoid false positives on doc examples.
        stripped = line.lstrip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        for pattern in _JS_IMPORT_PATTERNS:
            for match in pattern.finditer(line):
                spec = match.group(1).strip()
                if not spec:
                    continue
                cands = _js_specifier_candidates(spec, file_dir)
                results.append((line_no, spec, cands))

    return results


def _js_specifier_candidates(spec: str, file_dir: PurePosixPath) -> List[str]:
    """Resolve a JS/TS module specifier into candidate repository-relative paths.

    Args:
        spec: Raw import specifier string (e.g., ``../billing/internal``).
        file_dir: Parent POSIX directory of the importing file.

    Returns:
        List[str]: Candidate normalized POSIX paths.
    """
    base_str: Optional[str] = None
    if spec.startswith("."):
        # Resolve relative segments against file_dir without escaping repo root.
        stack: List[str] = list(file_dir.parts)
        for seg in spec.replace("\\", "/").split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if not stack:
                    return []
                stack.pop()
            else:
                stack.append(seg)
        if stack:
            base_str = "/".join(stack)
    else:
        # Non-relative specifier: check if it maps directly into a repo path.
        norm, err = normalize_rel_path(spec)
        if err is None and norm is not None:
            base_str = norm

    if not base_str:
        return []

    # Generate exact path plus standard JS/TS extension and index variants.
    candidates: List[str] = [base_str]
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        if not base_str.endswith(ext):
            candidates.append(f"{base_str}{ext}")
    for ext in (".ts", ".tsx", ".js", ".jsx"):
        candidates.append(f"{base_str}/index{ext}")
    return candidates


def _resolve_import_target(
    repo_root: Path,
    candidates: Sequence[str],
    config: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    """Pick the best matching repository path and bounded context for an import.

    Prefers paths that actually exist on disk inside ``repo_root``; falls back
    to the first candidate that matches a configured bounded context so virtual
    or generated modules are still audited.

    Args:
        repo_root: Repository root directory.
        candidates: Candidate normalized POSIX paths.
        config: Loaded DDD configuration dictionary.

    Returns:
        Tuple[Optional[str], Optional[str]]: ``(target_rel_path, target_context)``.
    """
    fallback: Optional[Tuple[str, str]] = None
    for cand in candidates:
        ctx = resolve_context(cand, config)
        if ctx is None:
            continue
        if (repo_root / cand).is_file():
            return cand, ctx
        if fallback is None:
            fallback = (cand, ctx)

    if fallback is not None:
        return fallback
    return None, None


def audit_repo_imports(repo_root: Path, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Audit all Python and JS/TS imports in ``repo_root`` against DDD boundaries.

    Detects two classes of architectural violations:
      - ``disallowed_dependency``: A file in ``source_context`` imports from a
        ``target_context`` not listed in ``source_context.allowed_deps``.
      - ``acl_bypass``: A file imports from an allowed ``target_context`` that
        declares ``acl_entrypoints``, but targets an internal module instead of
        one of its declared ACL entrypoints.

    Args:
        repo_root: Repository root directory.
        config: Loaded DDD configuration dictionary.

    Returns:
        List[Dict[str, Any]]: Deterministic list of violation records.
    """
    root = Path(repo_root)
    contexts = config.get("contexts", {})
    violations: List[Dict[str, Any]] = []

    for fpath in _iter_source_files(root):
        rel_path = fpath.relative_to(root).as_posix()
        source_context = resolve_context(rel_path, config)
        if source_context is None:
            continue

        try:
            if fpath.stat().st_size > MAX_READ_BYTES:
                continue
            source = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        if fpath.suffix.lower() == ".py":
            imports = _extract_python_imports(source, rel_path)
        else:
            imports = _extract_js_ts_imports(source, rel_path)

        source_cfg = contexts.get(source_context, {})
        allowed_deps = set(source_cfg.get("allowed_deps", []))
        seen_keys: Set[Tuple[int, str, str]] = set()

        for line_no, raw_spec, candidates in imports:
            target_rel, target_context = _resolve_import_target(root, candidates, config)
            if target_context is None or target_rel is None:
                continue
            if target_context == source_context:
                continue

            # Deduplicate identical violations on the same line and target path.
            dedup_key = (line_no, raw_spec, target_rel)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            target_cfg = contexts.get(target_context, {})
            target_acls = target_cfg.get("acl_entrypoints", [])

            if target_context not in allowed_deps:
                violations.append(
                    {
                        "file": rel_path,
                        "line": line_no,
                        "source_context": source_context,
                        "target_context": target_context,
                        "target_path": target_rel,
                        "import": raw_spec,
                        "rule": "disallowed_dependency",
                        "message": (
                            f"{rel_path}:{line_no} ({source_context}) imports "
                            f"'{raw_spec}' -> {target_rel} ({target_context}), "
                            f"which is not in allowed_deps"
                        ),
                    }
                )
            elif target_acls and not _is_acl_entrypoint(target_rel, target_cfg):
                violations.append(
                    {
                        "file": rel_path,
                        "line": line_no,
                        "source_context": source_context,
                        "target_context": target_context,
                        "target_path": target_rel,
                        "import": raw_spec,
                        "rule": "acl_bypass",
                        "message": (
                            f"{rel_path}:{line_no} ({source_context}) imports "
                            f"internal module {target_rel} in '{target_context}' "
                            f"instead of its ACL entrypoints ({', '.join(target_acls)})"
                        ),
                    }
                )

    violations.sort(key=lambda item: (item["file"], item["line"], item["import"]))
    return violations


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the DDD bounded context and ACL command-line interface.

    Args:
        argv: Optional CLI argument list (defaults to ``sys.argv[1:]``).

    Returns:
        int: Process exit code (0 on success, 1 on violations or errors).
    """
    parser = argparse.ArgumentParser(
        description="MAGI_0 Domain-Driven Design bounded context & ACL engine."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Subcommand: init
    p_init = sub.add_parser("init", help="Scaffold a starter magi_ddd.json manifest.")
    p_init.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing manifest")

    # Subcommand: check
    p_check = sub.add_parser("check", help="Audit repository imports against DDD rules.")
    p_check.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_check.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # Subcommand: context
    p_ctx = sub.add_parser("context", help="Resolve bounded context for a relative path.")
    p_ctx.add_argument("rel_path", help="Repository-relative file path")
    p_ctx.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_ctx.add_argument("--caller", default=None, help="Optional caller context for write check")
    p_ctx.add_argument("--json", action="store_true", help="Emit structured JSON output")

    args = parser.parse_args(argv)
    repo_root = Path(args.repo).resolve()

    if args.command == "init":
        try:
            written = init_ddd_config(repo_root, force=args.force)
        except (FileExistsError, ValueError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        print(f"[OK] Scaffolded DDD manifest at {written}")
        return 0

    try:
        config = load_ddd_config(repo_root)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.command == "check":
        violations = audit_repo_imports(repo_root, config)
        if args.json:
            payload = {
                "ok": len(violations) == 0,
                "violation_count": len(violations),
                "violations": violations,
            }
            print(json.dumps(payload, indent=2))
        else:
            if not violations:
                print("[PASS] No DDD bounded context or ACL import violations found.")
            else:
                print(f"[FAIL] Found {len(violations)} DDD import violation(s):")
                for item in violations:
                    print(f"  - [{item['rule']}] {item['message']}")
        return 0 if not violations else 1

    if args.command == "context":
        ctx = resolve_context(args.rel_path, config)
        allowed, reason = check_write_access(args.rel_path, config, caller_context=args.caller)
        if args.json:
            payload = {
                "path": args.rel_path,
                "context": ctx,
                "write_allowed": allowed,
                "reason": reason,
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"path:    {args.rel_path}")
            print(f"context: {ctx or 'unscoped'}")
            print(f"write:   {'ALLOW' if allowed else 'DENY'} ({reason})")
        return 0 if allowed else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
