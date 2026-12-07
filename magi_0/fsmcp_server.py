#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - CLAIM-GATED, DDD-ENFORCED, ROOT-JAILED FILESYSTEM MCP (FSMCP) SERVER
# ==============================================================================
# PROGRAM:       magi_0/fsmcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Pure Python 3 stdlib JSON-RPC 2.0 stdio MCP server implementing
#                the official @modelcontextprotocol/server-filesystem tool
#                contract upgraded with MAGI safety gates: fail-closed
#                comms/STOP latch, strict realpath root jail, secret-glob
#                blocking, dual MAGI_0/MAGI_1 claim gating, DDD bounded-context
#                write enforcement, ripgrep-accelerated search with stdlib
#                fallback, and fsync+os.replace atomic writes.
#
# CHANGE HISTORY:
#   2026-12-07  Magi Pact  Initial FSMCP server for MAGI_0 (and MAGI_1 layout
#                          compatibility) with full MCP stdio transport.
# ==============================================================================

"""Claim-gated, DDD-enforced, root-jailed Filesystem MCP (FSMCP) stdio server.

Protocol & Transport
--------------------
- Speaks newline-delimited JSON-RPC 2.0 over ``stdin`` and ``stdout``.
- Negotiates MCP protocol versions ``2025-06-18``, ``2025-03-26``, and
  ``2024-11-05`` during ``initialize``.
- Writes diagnostic logs exclusively to ``stderr`` so ``stdout`` remains a
  clean JSON-RPC stream.

Security & MAGI Safety Gates
----------------------------
- **STOP Latch Gate**: Mutating tools (``fs_write_file``, ``fs_edit_file``)
  fail closed immediately if ``comms/STOP`` exists or if ``comms/`` or
  ``comms/STOP`` is a symbolic link.
- **Root Jail Gate**: Every path is resolved via ``os.path.realpath`` and
  verified to stay strictly inside an allowed workspace root. Symlinks that
  escape the root (and symlinks at write targets) are rejected.
- **Protected Secret Blocker**: Sensitive files and directories such as
  ``.env``, ``*.pem``, ``*.key``, ``.magi_local``, and ``.ssh`` are blocked
  across reads, writes, edits, listings, and searches.
- **MAGI Claim Gate**: Scans both ``comms/agent*/claims.json`` (MAGI_0) and
  ``comms/seats/*/claims.json`` (MAGI_1) and refuses writes when another
  active seat holds an overlapping unexpired claim.
- **DDD Bounded Context Gate**: When ``magi_ddd.json`` is present, enforces
  bounded-context write boundaries (interoperating with optional
  ``ddd_engine`` when available and functioning standalone otherwise).
- **Atomic Writes**: All writes use a same-directory temporary file,
  ``os.fsync()``, and ``os.replace()`` so partial writes never occur.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Sequence, Set, Tuple

# ------------------------------------------------------------------------------
# Protocol Constants & Configuration Defaults
# ------------------------------------------------------------------------------
# Default and supported MCP protocol versions advertised during initialize.
DEFAULT_PROTOCOL_VERSION: str = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS: Set[str] = {
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
}

# Server identity metadata returned in MCP initialize responses.
SERVER_NAME: str = "magi-fsmcp"
SERVER_VERSION: str = "1.0.0"

# Standard JSON-RPC 2.0 protocol version string.
JSONRPC_VERSION: str = "2.0"

# Canonical JSON-RPC 2.0 error codes for malformed or unsupported calls.
ERR_PARSE: int = -32700
ERR_INVALID_REQUEST: int = -32600
ERR_METHOD_NOT_FOUND: int = -32601
ERR_INVALID_PARAMS: int = -32602
ERR_INTERNAL: int = -32603

# Maximum allowed file size for fs_read_file and fs_edit_file (512 KiB).
MAX_FILE_BYTES: int = 512 * 1024

# Maximum allowed search result cap to keep MCP payloads bounded.
MAX_SEARCH_RESULTS_CAP: int = 500

# Maximum allowed tree traversal depth for fs_directory_tree.
MAX_TREE_DEPTH_CAP: int = 10

# Subprocess timeout (seconds) for ripgrep invocations.
RG_TIMEOUT_SECONDS: int = 15

# Default seat inactivity timeout (minutes) matching MAGI_0 and MAGI_1 policy.
DEFAULT_IDLE_TIMEOUT_MINUTES: int = 120

# Directories excluded from directory trees and recursive file searches.
SKIP_DIRS: Set[str] = {
    ".git",
    "__pycache__",
    ".magi_local",
    "node_modules",
    ".ssh",
    ".gnupg",
    ".aws",
    ".pytest_cache",
}

# Sensitive path components that are never readable or writable via FSMCP.
PROTECTED_DIR_NAMES: Set[str] = {
    ".magi_local",
    ".ssh",
    ".gnupg",
    ".aws",
}

# Sensitive filename globs blocked on read, write, edit, and search.
PROTECTED_FILE_GLOBS: Tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "*.secret",
    "secrets.json",
    "credentials.json",
    ".netrc",
    ".npmrc",
    ".pypirc",
)

# Regex matching Windows drive prefixes (e.g. "C:" or "D:/path") for safety.
WINDOWS_DRIVE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")

# Regex recognizing MAGI_0 seat directories such as "agent1" through "agent32".
MAGI0_AGENT_DIR_RE: re.Pattern[str] = re.compile(r"^agent(\d+)$")


# ------------------------------------------------------------------------------
# Custom Security & Gate Exceptions
# ------------------------------------------------------------------------------
class FSMCPGateError(Exception):
    """Structured error raised when a security or coordination gate denies access.

    Attributes:
        code: Short machine-readable gate identifier (e.g., ``STOP_ACTIVE``).
        message: Human-readable explanation of why the operation was refused.
    """

    def __init__(self, code: str, message: str) -> None:
        """Initialize the gate error with a machine code and message.

        Args:
            code: Machine-readable gate code.
            message: Descriptive refusal reason.
        """
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------------------
# Logging & Time Helpers
# ------------------------------------------------------------------------------
def log_stderr(message: str) -> None:
    """Emit a single diagnostic line to stderr without touching stdout.

    Args:
        message: Diagnostic text to log.
    """
    sys.stderr.write(f"[fsmcp] {message}\n")
    sys.stderr.flush()


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime.

    Returns:
        datetime: Current UTC timestamp.
    """
    return datetime.now(timezone.utc)


def parse_iso_utc(raw: str) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp safely into an aware datetime.

    Args:
        raw: ISO-8601 timestamp string (supports trailing 'Z' or offset).

    Returns:
        Optional[datetime]: Parsed UTC datetime, or None if invalid.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# ------------------------------------------------------------------------------
# Path Containment, Symlink & Secret Protection Helpers
# ------------------------------------------------------------------------------
def normalize_rel_posix(raw_path: str) -> str:
    """Normalize a relative path string into clean POSIX forward-slash form.

    Args:
        raw_path: Relative path string to normalize.

    Returns:
        str: Normalized POSIX path without leading './' or trailing '/'.
    """
    cleaned = raw_path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return cleaned


def is_protected_path(rel_posix: str) -> Optional[str]:
    """Check whether a workspace-relative path matches any protected secret rule.

    Args:
        rel_posix: Workspace-relative POSIX path string.

    Returns:
        Optional[str]: Matched protection rule description, or None if safe.
    """
    if not rel_posix or rel_posix == ".":
        return None
    parts = [part for part in rel_posix.split("/") if part and part != "."]
    # Step 1: Reject any protected directory anywhere in the path chain.
    for part in parts:
        if part.lower() in PROTECTED_DIR_NAMES:
            return f"protected directory '{part}'"
    # Step 2: Reject any basename matching a protected secret file glob.
    if parts:
        filename = parts[-1]
        filename_lower = filename.lower()
        for glob_pat in PROTECTED_FILE_GLOBS:
            if fnmatch.fnmatch(filename, glob_pat) or fnmatch.fnmatch(
                filename_lower, glob_pat
            ):
                return f"protected secret glob '{glob_pat}'"
    return None


def is_within_root(candidate_real: Path, root_real: Path) -> bool:
    """Return True if candidate_real equals or lies strictly inside root_real.

    Args:
        candidate_real: Canonicalized target path.
        root_real: Canonicalized allowed root directory.

    Returns:
        bool: True when candidate_real is contained within root_real.
    """
    try:
        candidate_real.relative_to(root_real)
        return True
    except ValueError:
        return False


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if two workspace-relative paths refer to the same or nested path.

    Args:
        path_a: First relative path string.
        path_b: Second relative path string.

    Returns:
        bool: True when the paths are identical or one is an ancestor of the other.
    """
    norm_a = normalize_rel_posix(path_a)
    norm_b = normalize_rel_posix(path_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    return norm_a.startswith(norm_b + "/") or norm_b.startswith(norm_a + "/")


def normalize_seat_id(raw_seat: Any) -> Optional[str]:
    """Normalize a MAGI_0 or MAGI_1 seat identifier for consistent comparisons.

    Accepts forms such as ``1``, ``"1"``, ``"agent1"``, ``"Magi 1"`` (all
    normalized to ``"agent1"``) as well as MAGI_1 handles like ``"alice-1"``
    (normalized to lowercase ``"alice-1"``).

    Args:
        raw_seat: Seat identifier supplied by caller or claims.json.

    Returns:
        Optional[str]: Canonical lowercase seat identifier, or None if empty.
    """
    if raw_seat is None:
        return None
    if isinstance(raw_seat, int):
        return f"agent{raw_seat}"
    text = str(raw_seat).strip().lower()
    if not text:
        return None
    if text.isdigit():
        return f"agent{int(text)}"
    if text.startswith("magi "):
        suffix = text[5:].strip()
        if suffix.isdigit():
            return f"agent{int(suffix)}"
    return text


def read_json_safe(path: Path) -> Optional[Any]:
    """Read and parse a JSON file safely, returning None on symlink or error.

    Args:
        path: Path to the JSON file.

    Returns:
        Optional[Any]: Parsed JSON value, or None if missing/invalid/symlink.
    """
    if not path.exists() or path.is_symlink():
        return None
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def atomic_write_text(target: Path, content: str) -> int:
    """Atomically write UTF-8 text using a same-directory temp file and fsync.

    Creates missing parent directories if needed, writes bytes to a temporary
    file in ``target.parent``, calls ``os.fsync()``, and replaces ``target``
    atomically via ``os.replace()``.

    Args:
        target: Destination file path inside the workspace.
        content: UTF-8 string content to write.

    Returns:
        int: Number of UTF-8 bytes written.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    tmp_path: Optional[Path] = None
    try:
        # Step 1: Write and fsync inside a same-directory temp file for atomic rename.
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=".fsmcp_tmp_",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        # Step 2: Atomically replace the target file on the same filesystem.
        os.replace(str(tmp_path), str(target))
        tmp_path = None
        return len(encoded)
    finally:
        # Step 3: Clean up any leftover temp file if an exception occurred.
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


# ------------------------------------------------------------------------------
# DDD Bounded Context Enforcement (Standalone + Optional ddd_engine)
# ------------------------------------------------------------------------------
class DDDBoundaryChecker:
    """Enforce DDD bounded-context write boundaries defined in ``magi_ddd.json``.

    Supports direct standalone parsing of ``magi_ddd.json`` and also attempts
    an optional import of ``ddd_engine`` when available, never failing if
    ``ddd_engine`` is absent.
    """

    def __init__(self, root: Path) -> None:
        """Initialize the checker for a given workspace root.

        Args:
            root: Canonical workspace root directory.
        """
        self.root = root

    def _load_config(self) -> Optional[Dict[str, Any]]:
        """Load ``magi_ddd.json`` from the workspace root if present.

        Returns:
            Optional[Dict[str, Any]]: Parsed config dictionary, or None.
        """
        cfg_path = self.root / "magi_ddd.json"
        if not cfg_path.exists() or cfg_path.is_symlink():
            return None
        data = read_json_safe(cfg_path)
        return data if isinstance(data, dict) else None

    def _extract_contexts(self, config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Normalize bounded context definitions from dict or list layouts.

        Accepts both ``{"contexts": {"name": {...}}}`` and
        ``{"bounded_contexts": [{"name": "...", ...}]}`` schemas so the server
        interoperates cleanly with any ``magi_ddd.json`` dialect.

        Args:
            config: Parsed ``magi_ddd.json`` dictionary.

        Returns:
            Dict[str, Dict[str, Any]]: Map of context name to normalized metadata.
        """
        contexts: Dict[str, Dict[str, Any]] = {}
        raw_map = config.get("contexts") or config.get("bounded_contexts")
        if isinstance(raw_map, dict):
            for name, spec in raw_map.items():
                if isinstance(spec, dict):
                    contexts[str(name)] = spec
        elif isinstance(raw_map, list):
            for item in raw_map:
                if isinstance(item, dict) and item.get("name"):
                    contexts[str(item["name"])] = item
        return contexts

    @staticmethod
    def _match_context_patterns(rel_posix: str, patterns: Sequence[Any]) -> bool:
        """Return True if rel_posix matches any path prefix or glob pattern.

        Args:
            rel_posix: Workspace-relative POSIX path string.
            patterns: Sequence of directory prefixes or glob patterns.

        Returns:
            bool: True when any pattern matches ``rel_posix``.
        """
        norm_target = normalize_rel_posix(rel_posix)
        for raw_pat in patterns:
            if not isinstance(raw_pat, str) or not raw_pat.strip():
                continue
            pat = normalize_rel_posix(raw_pat)
            if not pat:
                continue
            # Support recursive "**" globs, standard fnmatch globs, and dir prefixes.
            if "**" in pat:
                prefix = pat.split("**", 1)[0].rstrip("/")
                if not prefix or norm_target == prefix or norm_target.startswith(prefix + "/"):
                    suffix = pat.split("**", 1)[1].lstrip("/")
                    if not suffix or fnmatch.fnmatch(norm_target, f"*{suffix}"):
                        return True
            if fnmatch.fnmatch(norm_target, pat):
                return True
            if norm_target == pat or norm_target.startswith(pat + "/"):
                return True
        return False

    def find_context(self, rel_posix: str) -> Optional[Dict[str, Any]]:
        """Identify which DDD bounded context owns ``rel_posix``, if any.

        Args:
            rel_posix: Workspace-relative POSIX path string.

        Returns:
            Optional[Dict[str, Any]]: Matching context metadata, or None.
        """
        config = self._load_config()
        if config is None:
            return None

        # Step 1: Check shared kernel paths first if explicitly configured.
        shared = config.get("shared_kernel")
        if isinstance(shared, list) and self._match_context_patterns(rel_posix, shared):
            return {"name": "shared_kernel", "shared": True, "read_only": False}

        # Step 2: Check each declared bounded context for path ownership.
        contexts = self._extract_contexts(config)
        for name, spec in contexts.items():
            patterns: List[Any] = []
            for key in ("paths", "owned_paths", "globs", "roots", "include"):
                val = spec.get(key)
                if isinstance(val, list):
                    patterns.extend(val)
                elif isinstance(val, str):
                    patterns.append(val)
            if self._match_context_patterns(rel_posix, patterns):
                return {
                    "name": name,
                    "shared": bool(spec.get("shared", False)),
                    "read_only": bool(spec.get("read_only", False)),
                    "allowed_writers": spec.get("allowed_writers")
                    or spec.get("allowed_seats")
                    or [],
                    "description": spec.get("description", ""),
                }
        return None

    def check_write_allowed(
        self,
        rel_posix: str,
        caller_context: Optional[str] = None,
        caller_seat: Optional[str] = None,
    ) -> None:
        """Enforce DDD bounded-context write rules for ``rel_posix``.

        Raises ``FSMCPGateError`` when:
        - The file resides in a ``read_only`` bounded context.
        - The caller declared a ``context`` that does not own the file.
        - The owning context restricts ``allowed_writers``/``allowed_seats``
          and the caller seat is not authorized.
        - An optional ``ddd_engine`` hook explicitly denies the write.

        Args:
            rel_posix: Workspace-relative POSIX path being mutated.
            caller_context: Optional DDD bounded context claimed by caller.
            caller_seat: Optional normalized seat identifier of caller.

        Raises:
            FSMCPGateError: If any DDD boundary invariant is violated.
        """
        config = self._load_config()
        if config is None:
            return

        # Step 1: Optionally consult ddd_engine if installed alongside this module.
        self._check_optional_ddd_engine(rel_posix, caller_context, caller_seat)

        # Step 2: Resolve the owning context from magi_ddd.json directly.
        owner = self.find_context(rel_posix)
        strict_mode = bool(config.get("strict", False))

        if owner is not None and owner.get("read_only"):
            raise FSMCPGateError(
                "DDD_READ_ONLY",
                f"DDD boundary violation: '{rel_posix}' is inside read-only "
                f"context '{owner['name']}'.",
            )

        # Step 3: If caller declared a context, verify ownership matches.
        if caller_context is not None and caller_context.strip():
            declared = caller_context.strip()
            if owner is None:
                if strict_mode or self._extract_contexts(config):
                    raise FSMCPGateError(
                        "DDD_OUTSIDE_CONTEXT",
                        f"DDD boundary violation: '{rel_posix}' is not owned by "
                        f"declared context '{declared}'.",
                    )
            elif not owner.get("shared") and owner["name"] != declared:
                raise FSMCPGateError(
                    "DDD_CROSS_CONTEXT",
                    f"DDD boundary violation: context '{declared}' cannot write "
                    f"to '{rel_posix}' owned by context '{owner['name']}'.",
                )

        # Step 4: Enforce per-context allowed_writers / allowed_seats when set.
        if owner is not None:
            allowed = owner.get("allowed_writers") or []
            if isinstance(allowed, list) and allowed:
                norm_allowed = {
                    normalize_seat_id(item) or str(item).strip().lower()
                    for item in allowed
                }
                norm_caller = normalize_seat_id(caller_seat)
                if norm_caller is None or norm_caller not in norm_allowed:
                    raise FSMCPGateError(
                        "DDD_WRITER_NOT_ALLOWED",
                        f"DDD boundary violation: seat '{caller_seat or 'unknown'}' "
                        f"is not authorized to write in context '{owner['name']}'.",
                    )

    def _check_optional_ddd_engine(
        self,
        rel_posix: str,
        caller_context: Optional[str],
        caller_seat: Optional[str],
    ) -> None:
        """Optionally delegate an additional check to ``ddd_engine`` if present.

        Fails open to the built-in ``magi_ddd.json`` enforcer if ``ddd_engine``
        is not installed or does not expose a compatible check hook.

        Args:
            rel_posix: Workspace-relative POSIX path.
            caller_context: Optional declared bounded context.
            caller_seat: Optional caller seat identifier.

        Raises:
            FSMCPGateError: If ``ddd_engine`` explicitly rejects the write.
        """
        try:
            import ddd_engine  # type: ignore[import-not-found]
        except Exception:
            return
        check_fn = getattr(ddd_engine, "check_write_boundary", None)
        if not callable(check_fn):
            return
        try:
            verdict = check_fn(
                self.root,
                rel_posix,
                context=caller_context,
                seat=caller_seat,
            )
        except FSMCPGateError:
            raise
        except Exception:
            return
        if verdict is False:
            raise FSMCPGateError(
                "DDD_ENGINE_DENIED",
                f"DDD engine rejected write to '{rel_posix}'.",
            )


# ------------------------------------------------------------------------------
# Core FSMCP Workspace Engine
# ------------------------------------------------------------------------------
class FSMCPWorkspace:
    """Root-jailed filesystem engine with MAGI STOP, claim, and DDD gates.

    Encapsulates all 8 filesystem tools so they can be invoked both through
    the MCP stdio JSON-RPC server and directly from unit tests.
    """

    def __init__(
        self,
        allowed_roots: Sequence[Path],
        comms_dir: Optional[Path] = None,
    ) -> None:
        """Initialize the jailed workspace engine.

        Args:
            allowed_roots: One or more allowed workspace root directories.
            comms_dir: Optional override for the MAGI ``comms/`` directory.

        Raises:
            ValueError: If no valid allowed roots are supplied.
        """
        if not allowed_roots:
            raise ValueError("At least one allowed root directory is required.")
        self.allowed_roots: List[Path] = [
            Path(os.path.realpath(str(r))) for r in allowed_roots
        ]
        self.primary_root: Path = self.allowed_roots[0]
        self.comms_dir: Path = (
            Path(comms_dir) if comms_dir is not None else (self.primary_root / "comms")
        )
        self.ddd_checker = DDDBoundaryChecker(self.primary_root)

    # --------------------------------------------------------------------------
    # Path Validation & Safety Gates
    # --------------------------------------------------------------------------
    def resolve_jailed_path(
        self,
        raw_path: str,
        *,
        for_write: bool = False,
        allow_root: bool = False,
    ) -> Tuple[Path, Path, str]:
        """Resolve a user-supplied path strictly inside an allowed workspace root.

        Rejects null bytes, Windows drive prefixes on relative inputs, symlink
        escapes outside the root jail, symlinks at write targets, and any
        protected secret directory or file glob.

        Args:
            raw_path: Relative or absolute path provided by the MCP client.
            for_write: When True, also rejects symlinks at the target itself.
            allow_root: When True, permits resolving to the workspace root itself.

        Returns:
            Tuple[Path, Path, str]: ``(resolved_path, owning_root, rel_posix)``.

        Raises:
            FSMCPGateError: If path escapes root, is a disallowed symlink, or
                hits a protected secret glob.
        """
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise FSMCPGateError("INVALID_PATH", "Path must be a non-empty string.")
        if "\x00" in raw_path:
            raise FSMCPGateError("INVALID_PATH", "Path must not contain null bytes.")

        cleaned = raw_path.strip()
        if not os.path.isabs(cleaned) and WINDOWS_DRIVE_RE.match(cleaned):
            raise FSMCPGateError(
                "INVALID_PATH", "Windows drive prefixes are not permitted."
            )

        # Step 1: Build the un-resolved lexical candidate path against primary_root.
        if os.path.isabs(cleaned):
            candidate = Path(cleaned)
        else:
            candidate = self.primary_root / cleaned

        # Step 2: Check for symlinks on the target or parent chain before canonicalizing.
        if for_write and candidate.is_symlink():
            raise FSMCPGateError(
                "SYMLINK_BLOCKED",
                f"Refusing to write through symlink: '{raw_path}'.",
            )

        # Step 3: Canonicalize with os.path.realpath to resolve all '..' and symlinks.
        resolved = Path(os.path.realpath(str(candidate)))

        # Step 4: Verify the canonical path is contained in at least one allowed root.
        owning_root: Optional[Path] = None
        for root in self.allowed_roots:
            if is_within_root(resolved, root):
                owning_root = root
                break
        if owning_root is None:
            raise FSMCPGateError(
                "ROOT_JAIL_ESCAPE",
                f"Access denied: '{raw_path}' resolves outside allowed workspace root(s).",
            )

        # Step 5: Compute the clean workspace-relative POSIX path.
        rel_obj = resolved.relative_to(owning_root)
        rel_posix = "." if str(rel_obj) == "." else rel_obj.as_posix()
        if not allow_root and rel_posix == ".":
            raise FSMCPGateError(
                "INVALID_PATH", "Operation requires a file path inside the root."
            )

        # Step 6: Block any protected secret directory or filename glob on both
        # the lexical path and the canonical resolved path.
        lexical_rel = ""
        if not os.path.isabs(cleaned):
            lexical_rel = normalize_rel_posix(cleaned)
        for check_rel in (rel_posix, lexical_rel):
            reason = is_protected_path(check_rel)
            if reason is not None:
                raise FSMCPGateError(
                    "PROTECTED_SECRET_BLOCKED",
                    f"Access denied to '{raw_path}': matches {reason}.",
                )

        return resolved, owning_root, rel_posix

    def check_stop_latch(self) -> None:
        """Fail closed if ``comms/STOP`` exists or if ``comms``/``STOP`` is a symlink.

        Raises:
            FSMCPGateError: With code ``STOP_ACTIVE`` when the brake is engaged.
        """
        if self.comms_dir.is_symlink():
            raise FSMCPGateError(
                "STOP_ACTIVE",
                "Fail-closed: comms directory is a symlink; writes are halted.",
            )
        stop_file = self.comms_dir / "STOP"
        if stop_file.exists() or stop_file.is_symlink():
            raise FSMCPGateError(
                "STOP_ACTIVE",
                "STOP ACTIVE: comms/STOP exists. Clear comms/STOP before writing.",
            )

    def collect_active_claims(self) -> List[Dict[str, Any]]:
        """Aggregate active, unexpired claims from both MAGI_0 and MAGI_1 layouts.

        Scans:
        - ``comms/agent*/claims.json`` (MAGI_0 32-seat layout)
        - ``comms/seats/*/claims.json`` (MAGI_1 multi-human layout)

        Returns:
            List[Dict[str, Any]]: Normalized active claim records.
        """
        if not self.comms_dir.exists() or self.comms_dir.is_symlink():
            return []

        now = utc_now()
        active: List[Dict[str, Any]] = []

        # Step 1: Collect seat directories from MAGI_0 (comms/agentN) and MAGI_1 (comms/seats/<id>).
        seat_dirs: List[Tuple[str, Path, str]] = []
        try:
            for entry in sorted(self.comms_dir.iterdir(), key=lambda p: p.name):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                if MAGI0_AGENT_DIR_RE.match(entry.name):
                    seat_dirs.append((entry.name.lower(), entry, "magi_0"))
        except OSError:
            pass

        seats_root = self.comms_dir / "seats"
        if seats_root.exists() and seats_root.is_dir() and not seats_root.is_symlink():
            try:
                for entry in sorted(seats_root.iterdir(), key=lambda p: p.name):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    seat_dirs.append((entry.name.lower(), entry, "magi_1"))
            except OSError:
                pass

        # Step 2: Inspect each seat's presence.json (if present) and claims.json.
        for seat_key, sdir, layout in seat_dirs:
            presence = read_json_safe(sdir / "presence.json")
            if isinstance(presence, dict):
                if presence.get("status") != "active":
                    continue
                last_seen = parse_iso_utc(str(presence.get("last_seen", "")))
                if last_seen is not None:
                    idle_minutes = (now - last_seen).total_seconds() / 60.0
                    if idle_minutes >= DEFAULT_IDLE_TIMEOUT_MINUTES:
                        continue

            claims_payload = read_json_safe(sdir / "claims.json")
            if not isinstance(claims_payload, dict):
                continue
            raw_claims = claims_payload.get("claims")
            if not isinstance(raw_claims, list):
                continue

            # Determine canonical seat label from payload or directory name.
            payload_seat = claims_payload.get("seat_id") or claims_payload.get("seat")
            holder_id = normalize_seat_id(payload_seat) or normalize_seat_id(seat_key) or seat_key

            for item in raw_claims:
                if not isinstance(item, dict):
                    continue
                claim_path = item.get("path")
                if not isinstance(claim_path, str) or not claim_path.strip():
                    continue
                # Respect expires_at when provided; unexpired or open-ended claims stay active.
                raw_exp = item.get("expires_at")
                if raw_exp is not None:
                    exp_dt = parse_iso_utc(str(raw_exp))
                    if exp_dt is None or exp_dt <= now:
                        continue
                active.append(
                    {
                        "seat": holder_id,
                        "layout": layout,
                        "path": normalize_rel_posix(claim_path),
                        "expires_at": raw_exp,
                    }
                )
        return active

    def find_claim_holder(self, rel_posix: str) -> Optional[Dict[str, Any]]:
        """Return the first active MAGI claim overlapping ``rel_posix``, if any.

        Args:
            rel_posix: Workspace-relative POSIX path.

        Returns:
            Optional[Dict[str, Any]]: Matching claim dictionary, or None.
        """
        for claim in self.collect_active_claims():
            if paths_overlap(rel_posix, claim["path"]):
                return claim
        return None

    def check_claim_gate(self, rel_posix: str, caller_seat: Optional[str]) -> None:
        """Refuse mutation if another active seat holds an overlapping claim.

        Args:
            rel_posix: Workspace-relative POSIX path being modified.
            caller_seat: Optional seat identifier of the caller.

        Raises:
            FSMCPGateError: With code ``CLAIM_CONFLICT`` if held by another seat.
        """
        norm_caller = normalize_seat_id(caller_seat)
        for claim in self.collect_active_claims():
            if not paths_overlap(rel_posix, claim["path"]):
                continue
            holder = claim["seat"]
            if norm_caller is None or norm_caller != holder:
                raise FSMCPGateError(
                    "CLAIM_CONFLICT",
                    f"Claim conflict: '{rel_posix}' is actively claimed by "
                    f"'{holder}' (claimed path: '{claim['path']}').",
                )

    # --------------------------------------------------------------------------
    # Tool 1: fs_list_allowed_directories
    # --------------------------------------------------------------------------
    def fs_list_allowed_directories(self) -> Dict[str, Any]:
        """Return the list of jailed workspace root directories.

        Mirrors the official filesystem MCP server's allowed-directories
        inspection tool so clients can discover the active jail boundaries
        before issuing read or write requests.

        Returns:
            Dict[str, Any]: Allowed roots as strings and file URIs.
        """
        # Emit both plain string paths and structured MCP root descriptors.
        return {
            "allowed_directories": [str(r) for r in self.allowed_roots],
            "roots": [
                {"name": r.name or str(r), "path": str(r), "uri": r.as_uri()}
                for r in self.allowed_roots
            ],
        }

    # --------------------------------------------------------------------------
    # Tool 2: fs_read_file
    # --------------------------------------------------------------------------
    def fs_read_file(
        self,
        path: str,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Read a UTF-8 text file safely within the jailed workspace root.

        Args:
            path: Target file path (relative to root or absolute inside root).
            start_line: Optional 1-based inclusive starting line number.
            end_line: Optional 1-based inclusive ending line number.

        Returns:
            Dict[str, Any]: File metadata and requested text content.

        Raises:
            FSMCPGateError: If path escapes root, is protected, missing, or > 512 KB.
        """
        resolved, _root, rel_posix = self.resolve_jailed_path(path, for_write=False)
        if not resolved.exists():
            raise FSMCPGateError("NOT_FOUND", f"File not found: '{rel_posix}'.")
        if not resolved.is_file():
            raise FSMCPGateError("NOT_A_FILE", f"Path is not a regular file: '{rel_posix}'.")

        size = resolved.stat().st_size
        if size > MAX_FILE_BYTES:
            raise FSMCPGateError(
                "FILE_TOO_LARGE",
                f"File '{rel_posix}' is {size} bytes (limit: {MAX_FILE_BYTES} bytes).",
            )

        text = resolved.read_text(encoding="utf-8", errors="replace")
        all_lines = text.splitlines(keepends=True)
        total_lines = len(all_lines)

        # Step 1: Apply optional 1-based inclusive line range slicing.
        if start_line is not None or end_line is not None:
            s_idx = 1 if start_line is None else int(start_line)
            e_idx = total_lines if end_line is None else int(end_line)
            if s_idx < 1 or e_idx < s_idx:
                raise FSMCPGateError(
                    "INVALID_RANGE",
                    f"Invalid line range: start_line={start_line}, end_line={end_line}.",
                )
            sliced = all_lines[s_idx - 1 : e_idx]
            content = "".join(sliced)
        else:
            s_idx = 1
            e_idx = total_lines
            content = text

        return {
            "path": rel_posix,
            "size_bytes": size,
            "total_lines": total_lines,
            "start_line": s_idx,
            "end_line": min(e_idx, total_lines),
            "content": content,
        }

    # --------------------------------------------------------------------------
    # Tool 3: fs_list_directory
    # --------------------------------------------------------------------------
    def fs_list_directory(self, path: str = ".") -> Dict[str, Any]:
        """List directory entries with ``[DIR]``/``[FILE]`` tags and sizes.

        Args:
            path: Target directory path (defaults to workspace root ``"."``).

        Returns:
            Dict[str, Any]: Sorted directory listing and formatted text lines.
        """
        resolved, owning_root, rel_posix = self.resolve_jailed_path(
            path, for_write=False, allow_root=True
        )
        if not resolved.exists():
            raise FSMCPGateError("NOT_FOUND", f"Directory not found: '{rel_posix}'.")
        if not resolved.is_dir():
            raise FSMCPGateError(
                "NOT_A_DIRECTORY", f"Path is not a directory: '{rel_posix}'."
            )

        entries: List[Dict[str, Any]] = []
        formatted: List[str] = []
        for child in sorted(resolved.iterdir(), key=lambda p: p.name.lower()):
            child_rel = (
                child.name if rel_posix == "." else f"{rel_posix}/{child.name}"
            )
            # Skip protected secret entries and escaping symlinks silently.
            if is_protected_path(child_rel) is not None:
                continue
            if child.is_symlink():
                target_real = Path(os.path.realpath(str(child)))
                if not is_within_root(target_real, owning_root):
                    continue
            is_dir = child.is_dir()
            size = 0
            if not is_dir:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
            tag = "[DIR]" if is_dir else "[FILE]"
            entries.append(
                {
                    "name": child.name,
                    "path": child_rel,
                    "type": "directory" if is_dir else "file",
                    "tag": tag,
                    "size": size,
                }
            )
            formatted.append(f"{tag} {child.name} ({size} bytes)" if not is_dir else f"{tag} {child.name}")

        return {
            "path": rel_posix,
            "count": len(entries),
            "entries": entries,
            "listing": "\n".join(formatted),
        }

    # --------------------------------------------------------------------------
    # Tool 4: fs_directory_tree
    # --------------------------------------------------------------------------
    def fs_directory_tree(self, path: str = ".", max_depth: int = 3) -> Dict[str, Any]:
        """Build a bounded JSON directory tree skipping noise and secret dirs.

        Args:
            path: Starting directory path (defaults to workspace root).
            max_depth: Maximum recursion depth (clamped to ``0..10``).

        Returns:
            Dict[str, Any]: Nested JSON tree structure.
        """
        resolved, _root, rel_posix = self.resolve_jailed_path(
            path, for_write=False, allow_root=True
        )
        if not resolved.exists() or not resolved.is_dir():
            raise FSMCPGateError(
                "NOT_A_DIRECTORY", f"Directory not found: '{rel_posix}'."
            )

        depth_limit = max(0, min(int(max_depth), MAX_TREE_DEPTH_CAP))

        def _walk(current: Path, current_rel: str, depth: int) -> Dict[str, Any]:
            """Recursively construct tree nodes up to depth_limit."""
            node: Dict[str, Any] = {
                "name": current.name or ".",
                "path": current_rel,
                "type": "directory",
                "children": [],
            }
            if depth >= depth_limit:
                return node
            try:
                children = sorted(current.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return node
            for child in children:
                if child.is_symlink():
                    continue
                if child.name in SKIP_DIRS:
                    continue
                child_rel = (
                    child.name if current_rel == "." else f"{current_rel}/{child.name}"
                )
                if is_protected_path(child_rel) is not None:
                    continue
                if child.is_dir():
                    node["children"].append(_walk(child, child_rel, depth + 1))
                elif child.is_file():
                    try:
                        size = child.stat().st_size
                    except OSError:
                        size = 0
                    node["children"].append(
                        {
                            "name": child.name,
                            "path": child_rel,
                            "type": "file",
                            "size": size,
                        }
                    )
            return node

        return {
            "root": rel_posix,
            "max_depth": depth_limit,
            "tree": _walk(resolved, rel_posix, 0),
        }

    # --------------------------------------------------------------------------
    # Tool 5: fs_search_files (ripgrep + pure-Python stdlib fallback)
    # --------------------------------------------------------------------------
    def fs_search_files(
        self,
        pattern: str,
        path: str = ".",
        max_results: int = 50,
        *,
        prefer_ripgrep: bool = True,
    ) -> Dict[str, Any]:
        """Search filenames and file contents using ``rg`` or stdlib fallback.

        Automatically uses ``rg`` (ripgrep) when available on ``PATH`` (running
        ``rg --files`` for filename matches and ``rg -n --no-heading`` for line
        matches), and falls back transparently to pure Python stdlib walking.

        Args:
            pattern: Substring, glob, or regular expression to search for.
            path: Directory within the workspace to search (default ``"."``).
            max_results: Maximum number of results to return (default 50).
            prefer_ripgrep: Internal toggle allowing tests to verify fallback.

        Returns:
            Dict[str, Any]: Search results including ``engine``, ``file_matches``,
                ``content_matches``, and ``truncated`` flag.
        """
        if not isinstance(pattern, str) or not pattern.strip():
            raise FSMCPGateError("INVALID_PATTERN", "Search pattern must be non-empty.")

        resolved, owning_root, rel_posix = self.resolve_jailed_path(
            path, for_write=False, allow_root=True
        )
        if not resolved.exists() or not resolved.is_dir():
            raise FSMCPGateError(
                "NOT_A_DIRECTORY", f"Search path is not a directory: '{rel_posix}'."
            )

        cap = max(1, min(int(max_results), MAX_SEARCH_RESULTS_CAP))
        rg_bin = shutil.which("rg") if prefer_ripgrep else None
        if rg_bin:
            return self._search_with_ripgrep(
                rg_bin, pattern, resolved, owning_root, rel_posix, cap
            )
        return self._search_with_python(pattern, resolved, owning_root, rel_posix, cap)

    def _search_with_ripgrep(
        self,
        rg_bin: str,
        pattern: str,
        search_dir: Path,
        owning_root: Path,
        rel_posix: str,
        cap: int,
    ) -> Dict[str, Any]:
        """Execute bounded filename and content searches via ripgrep (``rg``).

        Args:
            rg_bin: Path to the ``rg`` executable.
            pattern: Search pattern.
            search_dir: Canonical search root directory.
            owning_root: Canonical workspace root for relative paths.
            rel_posix: Workspace-relative search path.
            cap: Maximum total results.

        Returns:
            Dict[str, Any]: Structured ripgrep search results.
        """
        file_matches: List[str] = []
        content_matches: List[Dict[str, Any]] = []
        truncated = False

        # Build shared ripgrep glob exclusions for noise and secret files.
        exclude_args: List[str] = []
        for skip_dir in sorted(SKIP_DIRS):
            exclude_args.extend(["--glob", f"!{skip_dir}/**"])
        for secret_glob in PROTECTED_FILE_GLOBS:
            exclude_args.extend(["--glob", f"!{secret_glob}"])

        # Step 1: Enumerate workspace files via `rg --files` and filter by pattern.
        try:
            files_proc = subprocess.run(
                [rg_bin, "--files", "--hidden", "--no-ignore-vcs", *exclude_args],
                cwd=str(search_dir),
                capture_output=True,
                text=True,
                timeout=RG_TIMEOUT_SECONDS,
                check=False,
            )
            pat_lower = pattern.lower()
            is_glob = any(ch in pattern for ch in ("*", "?", "["))
            for raw_line in files_proc.stdout.splitlines():
                candidate = (search_dir / raw_line).resolve()
                if not is_within_root(candidate, owning_root):
                    continue
                cand_rel = candidate.relative_to(owning_root).as_posix()
                if is_protected_path(cand_rel) is not None:
                    continue
                matched = (
                    fnmatch.fnmatch(cand_rel.lower(), pat_lower)
                    or fnmatch.fnmatch(candidate.name.lower(), pat_lower)
                    if is_glob
                    else (pat_lower in cand_rel.lower())
                )
                if matched:
                    if len(file_matches) >= cap:
                        truncated = True
                        break
                    file_matches.append(cand_rel)
        except (OSError, subprocess.SubprocessError):
            return self._search_with_python(
                pattern, search_dir, owning_root, rel_posix, cap
            )

        # Step 2: Search file contents via `rg -n --no-heading` (skip pure globs if regex invalid).
        try:
            content_proc = subprocess.run(
                [
                    rg_bin,
                    "-n",
                    "--no-heading",
                    "--color",
                    "never",
                    "--hidden",
                    "--no-ignore-vcs",
                    "--fixed-strings" if any(ch in pattern for ch in ("*", "?", "[")) else "--smart-case",
                    *exclude_args,
                    "--",
                    pattern,
                ],
                cwd=str(search_dir),
                capture_output=True,
                text=True,
                timeout=RG_TIMEOUT_SECONDS,
                check=False,
            )
            for raw_line in content_proc.stdout.splitlines():
                parts = raw_line.split(":", 2)
                if len(parts) < 3:
                    continue
                rel_hit, line_str, snippet = parts
                candidate = (search_dir / rel_hit).resolve()
                if not is_within_root(candidate, owning_root):
                    continue
                cand_rel = candidate.relative_to(owning_root).as_posix()
                if is_protected_path(cand_rel) is not None:
                    continue
                try:
                    line_no = int(line_str)
                except ValueError:
                    continue
                if len(content_matches) >= cap:
                    truncated = True
                    break
                content_matches.append(
                    {"path": cand_rel, "line": line_no, "text": snippet[:300]}
                )
        except (OSError, subprocess.SubprocessError):
            pass

        return {
            "engine": "ripgrep",
            "path": rel_posix,
            "pattern": pattern,
            "file_matches": file_matches,
            "content_matches": content_matches,
            "truncated": truncated,
        }

    def _search_with_python(
        self,
        pattern: str,
        search_dir: Path,
        owning_root: Path,
        rel_posix: str,
        cap: int,
    ) -> Dict[str, Any]:
        """Pure-Python stdlib fallback for filename and content searching.

        Args:
            pattern: Search pattern (substring, glob, or regex).
            search_dir: Canonical search root directory.
            owning_root: Canonical workspace root.
            rel_posix: Workspace-relative search path.
            cap: Maximum results per bucket.

        Returns:
            Dict[str, Any]: Structured stdlib search results.
        """
        file_matches: List[str] = []
        content_matches: List[Dict[str, Any]] = []
        truncated = False
        pat_lower = pattern.lower()
        is_glob = any(ch in pattern for ch in ("*", "?", "["))

        compiled_re: Optional[re.Pattern[str]] = None
        if not is_glob:
            try:
                compiled_re = re.compile(pattern, re.IGNORECASE)
            except re.error:
                compiled_re = re.compile(re.escape(pattern), re.IGNORECASE)

        # Walk without following symlinks so the root jail is strictly preserved.
        for dirpath, dirnames, filenames in os.walk(search_dir, followlinks=False):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in SKIP_DIRS and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if fpath.is_symlink():
                    continue
                cand_rel = fpath.relative_to(owning_root).as_posix()
                if is_protected_path(cand_rel) is not None:
                    continue

                # Step 1: Match filename / relative path.
                name_matched = (
                    fnmatch.fnmatch(cand_rel.lower(), pat_lower)
                    or fnmatch.fnmatch(fname.lower(), pat_lower)
                    if is_glob
                    else (pat_lower in cand_rel.lower())
                )
                if name_matched:
                    if len(file_matches) < cap:
                        file_matches.append(cand_rel)
                    else:
                        truncated = True

                # Step 2: Match file contents for bounded UTF-8 text files.
                if len(content_matches) >= cap:
                    continue
                try:
                    if fpath.stat().st_size > MAX_FILE_BYTES:
                        continue
                    raw_bytes = fpath.read_bytes()
                    if b"\x00" in raw_bytes[:1024]:
                        continue
                    text = raw_bytes.decode("utf-8", errors="replace")
                except OSError:
                    continue

                for idx, line in enumerate(text.splitlines(), start=1):
                    hit = (
                        (pattern in line)
                        if is_glob
                        else (compiled_re is not None and compiled_re.search(line) is not None)
                    )
                    if hit:
                        if len(content_matches) >= cap:
                            truncated = True
                            break
                        content_matches.append(
                            {"path": cand_rel, "line": idx, "text": line[:300]}
                        )

        return {
            "engine": "python-stdlib",
            "path": rel_posix,
            "pattern": pattern,
            "file_matches": file_matches,
            "content_matches": content_matches,
            "truncated": truncated,
        }

    # --------------------------------------------------------------------------
    # Tool 6: fs_get_file_info
    # --------------------------------------------------------------------------
    def fs_get_file_info(self, path: str) -> Dict[str, Any]:
        """Return file metadata plus active MAGI claim holder and DDD context.

        Args:
            path: Target file or directory path inside the workspace.

        Returns:
            Dict[str, Any]: Size, mtime, type, claim_holder, and bounded_context.
        """
        resolved, _root, rel_posix = self.resolve_jailed_path(
            path, for_write=False, allow_root=True
        )
        if not resolved.exists():
            raise FSMCPGateError("NOT_FOUND", f"Path not found: '{rel_posix}'.")

        stat_res = resolved.stat()
        mtime_iso = datetime.fromtimestamp(
            stat_res.st_mtime, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        claim_holder = self.find_claim_holder(rel_posix)
        bounded_context = self.ddd_checker.find_context(rel_posix)

        return {
            "path": rel_posix,
            "type": "directory" if resolved.is_dir() else "file",
            "size": stat_res.st_size,
            "mtime_epoch": stat_res.st_mtime,
            "mtime": mtime_iso,
            "claim_holder": claim_holder,
            "bounded_context": bounded_context,
        }

    # --------------------------------------------------------------------------
    # Tool 7: fs_write_file (STOP + Jail + Claim + DDD + Atomic Write)
    # --------------------------------------------------------------------------
    def fs_write_file(
        self,
        path: str,
        content: str,
        seat: Optional[str] = None,
        context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atomically write a file after passing all 4 MAGI safety gates.

        Args:
            path: Destination file path inside the workspace.
            content: Full UTF-8 text content to write.
            seat: Optional caller seat identifier for claim and DDD checks.
            context: Optional caller DDD bounded context name.

        Returns:
            Dict[str, Any]: Write summary including bytes written and path.
        """
        if not isinstance(content, str):
            raise FSMCPGateError("INVALID_CONTENT", "content must be a string.")

        # Gate 1: Fail closed if comms/STOP is active.
        self.check_stop_latch()
        # Gate 2: Root jail, symlink escape, and protected secret glob check.
        resolved, _root, rel_posix = self.resolve_jailed_path(path, for_write=True)
        # Gate 3: MAGI_0 + MAGI_1 active claim conflict check.
        self.check_claim_gate(rel_posix, seat)
        # Gate 4: DDD bounded context write boundary check.
        self.ddd_checker.check_write_allowed(
            rel_posix, caller_context=context, caller_seat=seat
        )

        # Atomic persistence via temp file + fsync + os.replace.
        written = atomic_write_text(resolved, content)
        return {
            "status": "written",
            "path": rel_posix,
            "bytes_written": written,
            "seat": normalize_seat_id(seat),
            "context": context,
        }

    # --------------------------------------------------------------------------
    # Tool 8: fs_edit_file (STOP + Jail + Claim + DDD + Atomic Replace)
    # --------------------------------------------------------------------------
    def fs_edit_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
        seat: Optional[str] = None,
        context: Optional[str] = None,
        replace_all: bool = False,
    ) -> Dict[str, Any]:
        """Atomically replace exact text in a file after passing all 4 gates.

        Args:
            path: Target file path inside the workspace.
            old_text: Exact substring to replace (must be non-empty).
            new_text: Replacement text string.
            seat: Optional caller seat identifier for claim and DDD checks.
            context: Optional caller DDD bounded context name.
            replace_all: When True, replace all occurrences; otherwise require unique match.

        Returns:
            Dict[str, Any]: Edit summary with replacement count and byte size.
        """
        if not isinstance(old_text, str) or not old_text:
            raise FSMCPGateError("INVALID_EDIT", "old_text must be a non-empty string.")
        if not isinstance(new_text, str):
            raise FSMCPGateError("INVALID_EDIT", "new_text must be a string.")

        # Gate 1: Fail closed if comms/STOP is active.
        self.check_stop_latch()
        # Gate 2: Root jail, symlink escape, and protected secret glob check.
        resolved, _root, rel_posix = self.resolve_jailed_path(path, for_write=True)
        if not resolved.exists() or not resolved.is_file():
            raise FSMCPGateError("NOT_FOUND", f"File not found: '{rel_posix}'.")
        if resolved.stat().st_size > MAX_FILE_BYTES:
            raise FSMCPGateError(
                "FILE_TOO_LARGE",
                f"File '{rel_posix}' exceeds {MAX_FILE_BYTES} byte edit limit.",
            )
        # Gate 3: MAGI_0 + MAGI_1 active claim conflict check.
        self.check_claim_gate(rel_posix, seat)
        # Gate 4: DDD bounded context write boundary check.
        self.ddd_checker.check_write_allowed(
            rel_posix, caller_context=context, caller_seat=seat
        )

        # Perform exact replacement with uniqueness guard unless replace_all=True.
        current = resolved.read_text(encoding="utf-8")
        occurrences = current.count(old_text)
        if occurrences == 0:
            raise FSMCPGateError(
                "EDIT_TARGET_NOT_FOUND",
                f"old_text was not found in '{rel_posix}'.",
            )
        if occurrences > 1 and not replace_all:
            raise FSMCPGateError(
                "EDIT_TARGET_AMBIGUOUS",
                f"old_text matched {occurrences} times in '{rel_posix}'; "
                "provide more context or set replace_all=true.",
            )

        updated = (
            current.replace(old_text, new_text)
            if replace_all
            else current.replace(old_text, new_text, 1)
        )
        written = atomic_write_text(resolved, updated)
        return {
            "status": "edited",
            "path": rel_posix,
            "replacements": occurrences if replace_all else 1,
            "bytes_written": written,
            "seat": normalize_seat_id(seat),
            "context": context,
        }


# ------------------------------------------------------------------------------
# MCP Tool Registry & JSON Schema Definitions
# ------------------------------------------------------------------------------
# Each entry follows the MCP 2025-06-18 / 2024-11-05 Tool schema with strict
# additionalProperties=False and explicit ToolAnnotations hints so MCP clients
# can distinguish read-only tools from claim-gated mutating tools.
TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    # Tool 1: Report allowed jailed root directories to the MCP client.
    {
        "name": "fs_list_allowed_directories",
        "description": "Return the jailed workspace root directories allowed by this FSMCP server.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 2: Read a jailed UTF-8 text file with optional 1-based line slicing.
    {
        "name": "fs_read_file",
        "description": "Read a UTF-8 file inside the jailed workspace root with optional line slicing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path inside workspace."},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 3: List directory entries with [DIR]/[FILE] markers and byte sizes.
    {
        "name": "fs_list_directory",
        "description": "List entries in a directory with [DIR]/[FILE] tags and byte sizes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": "."},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 4: Return a bounded JSON directory tree excluding noise/secret dirs.
    {
        "name": "fs_directory_tree",
        "description": "Return a bounded JSON directory tree skipping .git, __pycache__, .magi_local, and node_modules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": "."},
                "max_depth": {"type": "integer", "default": 3, "minimum": 0, "maximum": 10},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 5: Search filenames and contents using ripgrep (rg) or stdlib fallback.
    {
        "name": "fs_search_files",
        "description": "Search filenames and file contents using ripgrep (rg) when available or stdlib fallback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "default": "."},
                "max_results": {"type": "integer", "default": 50, "minimum": 1, "maximum": 500},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 6: Inspect file metadata, active MAGI claim holder, and DDD context.
    {
        "name": "fs_get_file_info",
        "description": "Return file size, mtime, type, active MAGI claim holder, and DDD bounded context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 7: Atomically write a file gated by STOP, jail, claims, and DDD.
    {
        "name": "fs_write_file",
        "description": "Atomically write a file inside the jailed root, gated by comms/STOP, MAGI claims, and DDD boundaries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "seat": {"type": ["string", "integer", "null"]},
                "context": {"type": ["string", "null"]},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    # Tool 8: Atomically edit a file gated by STOP, jail, claims, and DDD.
    {
        "name": "fs_edit_file",
        "description": "Atomically replace text in a file inside the jailed root, gated by comms/STOP, MAGI claims, and DDD boundaries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "seat": {"type": ["string", "integer", "null"]},
                "context": {"type": ["string", "null"]},
                "replace_all": {"type": "boolean", "default": False},
            },
            "required": ["path", "old_text", "new_text"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
]


# ------------------------------------------------------------------------------
# JSON-RPC 2.0 MCP Stdio Protocol Server
# ------------------------------------------------------------------------------
class FSMCPServer:
    """Newline-delimited JSON-RPC 2.0 MCP stdio server wrapping FSMCPWorkspace."""

    def __init__(self, workspace: FSMCPWorkspace) -> None:
        """Bind the JSON-RPC dispatcher to a jailed workspace instance.

        Args:
            workspace: Configured ``FSMCPWorkspace`` instance.
        """
        self.workspace = workspace
        self.initialized = False

    @staticmethod
    def _ok(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        """Construct a JSON-RPC 2.0 success response object."""
        return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        """Construct a JSON-RPC 2.0 error response object."""
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    def handle_request(self, payload: Any) -> Optional[Dict[str, Any]]:
        """Dispatch a single decoded JSON-RPC 2.0 request or notification.

        Args:
            payload: Parsed JSON object from stdin.

        Returns:
            Optional[Dict[str, Any]]: JSON-RPC response dict, or None for
                notifications that do not expect a reply.
        """
        if not isinstance(payload, dict) or payload.get("jsonrpc") != JSONRPC_VERSION:
            return self._err(None, ERR_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request.")

        method = payload.get("method")
        req_id = payload.get("id")
        is_notification = "id" not in payload
        params = payload.get("params")
        if params is None:
            params = {}
        if not isinstance(method, str) or not isinstance(params, dict):
            return self._err(req_id, ERR_INVALID_REQUEST, "Invalid method or params.")

        # Step 1: Handle MCP lifecycle and utility methods.
        if method == "initialize":
            requested_ver = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
            chosen_ver = (
                requested_ver
                if requested_ver in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            self.initialized = True
            return self._ok(
                req_id,
                {
                    "protocolVersion": chosen_ver,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "roots": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            )

        # Step 2: Handle MCP notifications (no reply emitted) and ping probes.
        if method in ("notifications/initialized", "notifications/cancelled"):
            return None

        if method == "ping":
            return None if is_notification else self._ok(req_id, {})

        # Step 3: Expose jailed workspace roots and registered filesystem tools.
        if method == "roots/list":
            roots = [
                {"uri": r.as_uri(), "name": r.name or str(r)}
                for r in self.workspace.allowed_roots
            ]
            return self._ok(req_id, {"roots": roots})

        if method == "tools/list":
            return self._ok(req_id, {"tools": TOOL_DEFINITIONS})

        # Step 4: Dispatch tool execution requests to the workspace engine.
        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        # Ignore unknown notifications; return JSON-RPC -32601 for unknown requests.
        if is_notification:
            return None
        return self._err(req_id, ERR_METHOD_NOT_FOUND, f"Unknown method: '{method}'.")

    def _handle_tool_call(
        self, req_id: Any, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Invoke a registered FSMCP tool and wrap the result in MCP format.

        Args:
            req_id: JSON-RPC request ID.
            params: Tool invocation parameters containing ``name`` and ``arguments``.

        Returns:
            Dict[str, Any]: JSON-RPC response containing MCP tool content.
        """
        tool_name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            return self._err(req_id, ERR_INVALID_PARAMS, "Invalid tool call params.")

        try:
            result = self._dispatch_tool(tool_name, arguments)
            return self._ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(result, indent=2)}
                    ],
                    "structuredContent": result,
                    "isError": False,
                },
            )
        except FSMCPGateError as exc:
            error_payload = {"error_code": exc.code, "error": exc.message}
            return self._ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(error_payload, indent=2)}
                    ],
                    "structuredContent": error_payload,
                    "isError": True,
                },
            )
        except (TypeError, ValueError) as exc:
            return self._err(req_id, ERR_INVALID_PARAMS, f"Invalid arguments: {exc}")
        except Exception as exc:
            log_stderr(f"Internal error in tool '{tool_name}': {exc}")
            return self._err(req_id, ERR_INTERNAL, f"Internal server error: {exc}")

    def _dispatch_tool(
        self, tool_name: str, arguments: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Route a tool name to the corresponding ``FSMCPWorkspace`` method.

        Args:
            tool_name: Registered FSMCP tool name.
            arguments: Tool keyword arguments.

        Returns:
            Dict[str, Any]: Tool execution payload.

        Raises:
            FSMCPGateError: On security/claim/DDD refusal or unknown tool.
        """
        # Read-only inspection and navigation tools.
        if tool_name == "fs_list_allowed_directories":
            return self.workspace.fs_list_allowed_directories()
        if tool_name == "fs_read_file":
            return self.workspace.fs_read_file(
                path=arguments["path"],
                start_line=arguments.get("start_line"),
                end_line=arguments.get("end_line"),
            )
        if tool_name == "fs_list_directory":
            return self.workspace.fs_list_directory(path=arguments.get("path", "."))
        if tool_name == "fs_directory_tree":
            return self.workspace.fs_directory_tree(
                path=arguments.get("path", "."),
                max_depth=arguments.get("max_depth", 3),
            )
        if tool_name == "fs_search_files":
            return self.workspace.fs_search_files(
                pattern=arguments["pattern"],
                path=arguments.get("path", "."),
                max_results=arguments.get("max_results", 50),
            )
        if tool_name == "fs_get_file_info":
            return self.workspace.fs_get_file_info(path=arguments["path"])
        # Mutating tools gated by STOP latch, root jail, claims, and DDD rules.
        if tool_name == "fs_write_file":
            return self.workspace.fs_write_file(
                path=arguments["path"],
                content=arguments["content"],
                seat=arguments.get("seat"),
                context=arguments.get("context"),
            )
        if tool_name == "fs_edit_file":
            return self.workspace.fs_edit_file(
                path=arguments["path"],
                old_text=arguments["old_text"],
                new_text=arguments["new_text"],
                seat=arguments.get("seat"),
                context=arguments.get("context"),
                replace_all=bool(arguments.get("replace_all", False)),
            )
        # Fail closed when an unrecognized tool name is requested.
        raise FSMCPGateError("UNKNOWN_TOOL", f"Unknown FSMCP tool: '{tool_name}'.")

    def serve_streams(self, in_stream: IO[str], out_stream: IO[str]) -> None:
        """Serve newline-delimited JSON-RPC requests from ``in_stream`` to ``out_stream``.

        Reads one JSON-RPC message per line until EOF, emits parse errors for
        malformed JSON, and suppresses output for notifications.

        Args:
            in_stream: Readable text stream (typically ``sys.stdin``).
            out_stream: Writable text stream (typically ``sys.stdout``).
        """
        for raw_line in in_stream:
            # Skip blank lines to stay resilient against extra newlines on stdin.
            line = raw_line.strip()
            if not line:
                continue
            try:
                decoded = json.loads(line)
            except ValueError as exc:
                # Emit standard JSON-RPC -32700 parse error without crashing loop.
                resp = self._err(None, ERR_PARSE, f"JSON parse error: {exc}")
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
                continue

            # Dispatch decoded request and write reply unless it was a notification.
            response = self.handle_request(decoded)
            if response is not None:
                out_stream.write(json.dumps(response) + "\n")
                out_stream.flush()


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for the FSMCP stdio server.

    Returns:
        argparse.ArgumentParser: Configured parser accepting root and comms overrides.
    """
    parser = argparse.ArgumentParser(
        description="MAGI FSMCP — Claim-Gated, DDD-Enforced, Root-Jailed Filesystem MCP Server."
    )
    parser.add_argument(
        "--root",
        action="append",
        default=None,
        help="Allowed workspace root directory (repeatable; defaults to MAGI_FSMCP_ROOT or cwd).",
    )
    parser.add_argument(
        "--comms-dir",
        default=None,
        help="Optional override for the MAGI comms/ directory (defaults to <root>/comms).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Start the FSMCP JSON-RPC 2.0 stdio server.

    Args:
        argv: Optional CLI argument list.

    Returns:
        int: Process exit code (0 on clean EOF shutdown).
    """
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # Step 1: Resolve allowed workspace root(s) from CLI, env var, or cwd.
    if args.root:
        roots = [Path(r) for r in args.root]
    elif os.environ.get("MAGI_FSMCP_ROOT"):
        roots = [Path(os.environ["MAGI_FSMCP_ROOT"])]
    else:
        roots = [Path.cwd()]

    comms_override = Path(args.comms_dir) if args.comms_dir else None
    workspace = FSMCPWorkspace(allowed_roots=roots, comms_dir=comms_override)
    server = FSMCPServer(workspace)

    log_stderr(
        f"Starting {SERVER_NAME} v{SERVER_VERSION} "
        f"(roots={[str(r) for r in workspace.allowed_roots]})"
    )
    server.serve_streams(sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
