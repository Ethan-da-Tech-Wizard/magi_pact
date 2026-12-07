# ==============================================================================
# Program: resources.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Zero-dependency stdlib Resource & Sequence Coordinator for Magi Pact.
#          Prevents non-file collisions across parallel AI coding agents and
#          git worktrees: monotonic sequence allocation (DB migrations, ADRs),
#          typed logical leases (ports, DBs, schemas, lockfiles, envs), and
#          read-only cross-worktree conflict detection.
# ==============================================================================

"""Zero-Dependency Resource & Sequence Coordinator for Magi Pact.

================================================================================
DISTRIBUTED SYSTEMS OVERVIEW: NON-FILE COLLISIONS ACROSS GIT WORKTREES
================================================================================
Git worktrees isolate working directories on disk, preventing two AI coding
agents from overwriting each other's uncommitted source files. However, several
classes of collisions happen *outside* single-file merges:

1. Monotonic Sequence Collisions (DB Migrations, ADRs, RFCs):
   Two agents in separate worktrees both inspect `migrations/`, see `0042.sql`,
   and both create `0043_*.sql` with different filenames. Git merges both files
   cleanly with zero merge conflict, breaking the migration chain in production.
   `next_seq()` solves this with a `fcntl.flock`-serialized, never-reused
   monotonic counter seeded from disk (`max(state.next, max_on_disk + 1)`).

2. Ephemeral & Shared Environment Collisions (Ports, Test DBs, Lockfiles):
   Two agents both boot dev servers on port 3000, run destructive migrations
   against the same test database, or regenerate `package-lock.json` /
   `prisma/schema.prisma` simultaneously. `reserve()` provides TTL-bounded
   typed logical leases (`port:auto`, `db:...`, `schema:...`, `lockfile:...`).

3. Shared Cross-Worktree State Without a Daemon:
   When `state_path` is omitted, `ResourceCoordinator` stores its state at
   `<git-common-dir>/magi_resources.json`. Because every git worktree shares
   the same git common directory, all local worktrees automatically coordinate
   through a single atomic file protected by POSIX `fcntl.flock` and
   `tempfile.mkstemp` + `os.replace`.
"""

from __future__ import annotations

# ------------------------------------------------------------------------------
# Standard Library Imports
# ------------------------------------------------------------------------------
import argparse
# POSIX advisory file locking is unavailable on Windows; guard import cleanly.
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from threading import local as _ThreadStorage
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

# ------------------------------------------------------------------------------
# Constants & Validation Rules
# ------------------------------------------------------------------------------
# Schema version for serialized resource state JSON.
RESOURCE_SCHEMA_VERSION: int = 1

# Default lease Time-To-Live (1 hour).
DEFAULT_LEASE_TTL_SECONDS: int = 3600

# Default dynamic port allocation range for `port:auto`.
DEFAULT_PORT_RANGE: Tuple[int, int] = (3000, 3999)

# Maximum allocation history entries retained per sequence namespace.
MAX_SEQUENCE_HISTORY: int = 200

# Maximum bytes read from state JSON (4 MiB safety ceiling against runaway files).
MAX_STATE_BYTES: int = 4 * 1024 * 1024

# Supported typed logical resource prefixes.
VALID_RESOURCE_TYPES: Tuple[str, ...] = (
    "migration",
    "adr",
    "port",
    "db",
    "schema",
    "env",
    "lockfile",
    "custom",
)

# Regex validating sequence namespace identifiers (no traversal or control chars).
NAMESPACE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Regex validating resource keys after `<type>:`.
RESOURCE_KEY_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,127}$")

# Regex validating git ref names passed to subprocesses (blocks flag injection).
GIT_REF_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@~^-]{0,127}$")

# Shared lockfile basenames that frequently collide across parallel branches.
SHARED_LOCKFILES: Set[str] = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "bun.lockb",
    "poetry.lock",
    "uv.lock",
    "pipfile.lock",
    "cargo.lock",
    "go.sum",
    "gemfile.lock",
    "composer.lock",
}

# Shared schema filenames that require explicit coordination when edited.
SHARED_SCHEMA_FILES: Set[str] = {
    "schema.prisma",
    "schema.sql",
    "schema.graphql",
    "structure.sql",
    "alembic.ini",
}


# ------------------------------------------------------------------------------
# Time & Path Security Helpers
# ------------------------------------------------------------------------------
def _utc_iso(epoch: Optional[float] = None) -> str:
    """Format a Unix epoch timestamp (or current UTC time) as ISO-8601 Zulu."""
    ts = time.gmtime(epoch) if epoch is not None else time.gmtime()
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", ts)


def _reject_symlink(path: Path) -> None:
    """Raise ValueError if `path` itself is a symbolic link."""
    if path.is_symlink():
        raise ValueError(f"Security error: refusing symbolic link at '{path}'.")


def _validate_namespace(namespace: str) -> str:
    """Validate and normalize a sequence namespace identifier."""
    if not isinstance(namespace, str) or not NAMESPACE_RE.match(namespace):
        raise ValueError(
            f"Invalid namespace {namespace!r}. Must match {NAMESPACE_RE.pattern}."
        )
    return namespace


def _validate_holder(holder: str) -> str:
    """Validate that a holder identifier is a non-empty, safe string."""
    if not isinstance(holder, str) or not holder.strip() or "\x00" in holder:
        raise ValueError("Invalid holder: must be a non-empty string without null bytes.")
    return holder.strip()


def _parse_resource(resource: str) -> Tuple[str, str]:
    """Parse and validate a typed resource identifier (`<type>:<key>`).

    Inputs:
        resource (str): Typed resource string such as ``port:auto``,
                        ``port:3001``, ``db:test_pg``, or ``schema:prisma``.

    Outputs:
        Tuple[str, str]: Normalized ``(resource_type, resource_key)`` pair.

    Raises:
        ValueError: If the resource format, type, or key is invalid.
    """
    if not isinstance(resource, str) or ":" not in resource or "\x00" in resource:
        raise ValueError(
            f"Invalid resource {resource!r}. Expected '<type>:<key>' where type is one of "
            f"{', '.join(VALID_RESOURCE_TYPES)}."
        )
    res_type, res_key = resource.split(":", 1)
    res_type = res_type.strip().lower()
    res_key = res_key.strip()

    if res_type not in VALID_RESOURCE_TYPES:
        raise ValueError(
            f"Invalid resource type {res_type!r}. Must be one of {', '.join(VALID_RESOURCE_TYPES)}."
        )
    if not res_key or ".." in res_key or not RESOURCE_KEY_RE.match(res_key):
        raise ValueError(
            f"Invalid resource key {res_key!r} for type {res_type!r}."
        )
    return res_type, res_key


def _validate_git_ref(ref: str) -> str:
    """Validate a git ref string to prevent argument injection (no leading '-')."""
    if (
        not isinstance(ref, str)
        or not ref
        or ref.startswith("-")
        or ".." in ref
        or "\x00" in ref
        or not GIT_REF_RE.match(ref)
    ):
        raise ValueError(f"Invalid git ref: {ref!r}")
    return ref


def _normalize_rel_dir(raw_dir: str) -> str:
    """Normalize a repo-relative directory path and reject traversal/absolute paths."""
    if not isinstance(raw_dir, str) or "\x00" in raw_dir:
        raise ValueError(f"Invalid relative directory: {raw_dir!r}")
    cleaned = raw_dir.replace("\\", "/").strip().strip("/")
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise ValueError(f"Directory must be relative to repository root: {raw_dir!r}")
    parts = Path(cleaned).parts
    if not parts or ".." in parts:
        raise ValueError(f"Directory cannot contain parent traversal ('..'): {raw_dir!r}")
    return "/".join(parts)


# ------------------------------------------------------------------------------
# Git & Socket Inspection Helpers (No shell=True)
# ------------------------------------------------------------------------------
def _run_git(
    args: List[str], cwd: Optional[Path] = None, timeout: int = 15
) -> Tuple[int, str, str]:
    """Execute a git command safely without shell interpolation."""
    target_cwd = str(Path(cwd).resolve()) if cwd is not None else str(Path.cwd())
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=target_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def resolve_git_common_dir(start_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolve the absolute shared git common directory (`<git-common-dir>`).

    All git worktrees belonging to the same repository share a single common
    git directory (typically `<main-repo>/.git`), making it the ideal location
    for machine-local cross-worktree coordination state.

    Inputs:
        start_dir (Optional[Path]): Directory inside a git worktree (defaults to CWD).

    Outputs:
        Optional[Path]: Resolved absolute Path to git common dir, or None if not in git.
    """
    cwd = Path(start_dir).resolve() if start_dir is not None else Path.cwd()
    # Try modern Git (--path-format=absolute, Git >= 2.31) first.
    rc, out, _ = _run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd)
    if rc == 0 and out.strip():
        return Path(out.strip()).resolve()

    # Fallback for older Git versions that emit a relative path.
    rc, out, _ = _run_git(["rev-parse", "--git-common-dir"], cwd=cwd)
    if rc == 0 and out.strip():
        candidate = Path(out.strip())
        if not candidate.is_absolute():
            candidate = (cwd / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate
    return None


def resolve_default_state_path(repo_root: Optional[Path] = None) -> Path:
    """Determine the default resource state JSON path.

    Uses `<git-common-dir>/magi_resources.json` when inside a git repository
    so sibling worktrees share state automatically; otherwise falls back to
    `<cwd>/.magi_resources.json`.
    """
    common_dir = resolve_git_common_dir(repo_root)
    if common_dir is not None:
        return common_dir / "magi_resources.json"
    base = Path(repo_root).resolve() if repo_root is not None else Path.cwd()
    return base / ".magi_resources.json"


def _current_worktree_path(cwd: Optional[Path] = None) -> str:
    """Return the git toplevel directory of the current worktree, or CWD."""
    target = Path(cwd).resolve() if cwd is not None else Path.cwd()
    rc, out, _ = _run_git(["rev-parse", "--show-toplevel"], cwd=target)
    if rc == 0 and out.strip():
        return str(Path(out.strip()).resolve())
    return str(target)


def _is_loopback_port_free(port: int) -> bool:
    """Return True if TCP `127.0.0.1:<port>` can be bound without conflict.

    Intentionally avoids `SO_REUSEADDR` on bind check so an actively listening
    process on loopback is reliably detected as busy.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _extract_leading_number(filename: str, prefix: str = "") -> Optional[Tuple[int, str]]:
    """Extract a leading numeric sequence prefix from a filename.

    Supports both plain numeric prefixes (`0001_init.sql`, `0012-adr.md`) and
    explicit string prefixes (`V0004__users.sql` when `prefix="V"`).

    Outputs:
        Optional[Tuple[int, str]]: ``(numeric_value, raw_digit_string)`` or None.
    """
    stem = filename
    if prefix:
        if not stem.startswith(prefix):
            return None
        stem = stem[len(prefix):]
    match = re.match(r"^(\d+)", stem)
    if not match:
        return None
    raw_digits = match.group(1)
    return int(raw_digits), raw_digits


def _scan_seed_dir_max(seed_dir: Path, prefix: str = "") -> int:
    """Scan `seed_dir` and return the highest leading numeric prefix on disk.

    Returns 0 if `seed_dir` does not exist or contains no matching entries.
    """
    target = Path(seed_dir)
    if not target.exists() or not target.is_dir():
        return 0
    max_val = 0
    for entry in target.iterdir():
        extracted = _extract_leading_number(entry.name, prefix=prefix)
        if extracted is not None:
            num, _ = extracted
            if num > max_val:
                max_val = num
    return max_val


# ==============================================================================
# ResourceCoordinator Class
# ==============================================================================
class ResourceCoordinator:
    """Zero-dependency POSIX-locked coordinator for sequences and logical leases.

    Concurrency & Durability Model:
    -------------------------------
    - Every mutating operation acquires an exclusive `fcntl.flock(LOCK_EX)` on
      a sibling `.lock` file (`<state_path>.lock`).
    - State updates are serialized to a unique temporary file via
      `tempfile.mkstemp` in the same directory, flushed/synced, and promoted
      via atomic `os.replace()`.
    - Reads open the state file with `O_NOFOLLOW` (when supported by the OS)
      to prevent symlink redirection attacks.
    """

    def __init__(
        self,
        state_path: Optional[Path] = None,
        repo_root: Optional[Path] = None,
    ) -> None:
        """Initialize the ResourceCoordinator.

        Inputs:
            state_path (Optional[Path]): Explicit JSON state file path (e.g.,
                ``board/resources.json``). When omitted, defaults to
                ``<git-common-dir>/magi_resources.json``.
            repo_root (Optional[Path]): Optional working directory used for
                git discovery when `state_path` is omitted or for worktree checks.
        """
        self.repo_root: Optional[Path] = (
            Path(repo_root).resolve() if repo_root is not None else None
        )
        if state_path is not None:
            candidate = Path(state_path)
            _reject_symlink(candidate)
            self.state_path: Path = candidate.resolve()
        else:
            self.state_path = resolve_default_state_path(self.repo_root)

        self.lock_path: Path = self.state_path.with_name(self.state_path.name + ".lock")
        self._lock_state = _ThreadStorage()

    # --------------------------------------------------------------------------
    # Locking & Atomic State I/O
    # --------------------------------------------------------------------------
    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        """Acquire a reentrant cross-process exclusive flock on `self.lock_path`."""
        depth = getattr(self._lock_state, "depth", 0)
        if depth > 0:
            self._lock_state.depth = depth + 1
            try:
                yield
            finally:
                self._lock_state.depth -= 1
            return

        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        _reject_symlink(self.lock_path)

        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(self.lock_path), flags, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            self._lock_state.depth = 1
            try:
                yield
            finally:
                self._lock_state.depth = 0
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _empty_state(self) -> Dict[str, Any]:
        """Return a pristine empty state dictionary."""
        return {
            "schema": RESOURCE_SCHEMA_VERSION,
            "sequences": {},
            "leases": {},
        }

    def _read_state_unlocked(self) -> Dict[str, Any]:
        """Read and parse `self.state_path` without following symlinks."""
        _reject_symlink(self.state_path)
        if not self.state_path.exists():
            return self._empty_state()

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(self.state_path), flags)
        except FileNotFoundError:
            return self._empty_state()

        fd_owned = True
        try:
            st = os.fstat(fd)
            if st.st_size > MAX_STATE_BYTES:
                raise ValueError(
                    f"Resource state file exceeds maximum size ({MAX_STATE_BYTES} bytes)."
                )
            fd_owned = False
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                raw = handle.read()
        finally:
            if fd_owned:
                os.close(fd)

        if not raw.strip():
            return self._empty_state()
        data = json.loads(raw)
        if not isinstance(data, dict):
            return self._empty_state()
        data.setdefault("schema", RESOURCE_SCHEMA_VERSION)
        if not isinstance(data.get("sequences"), dict):
            data["sequences"] = {}
        if not isinstance(data.get("leases"), dict):
            data["leases"] = {}
        return data

    def _write_state_atomic(self, state: Dict[str, Any]) -> None:
        """Atomically persist `state` via `tempfile.mkstemp` + `os.replace`."""
        _reject_symlink(self.state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, indent=2, sort_keys=True) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_path.parent),
            prefix=f".{self.state_path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, str(self.state_path))
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _prune_expired_leases(state: Dict[str, Any], now: float) -> List[str]:
        """Remove expired leases from `state['leases']` in place; return pruned keys."""
        leases = state.get("leases", {})
        expired = [
            key
            for key, rec in leases.items()
            if not isinstance(rec, dict) or float(rec.get("expires_epoch", 0)) <= now
        ]
        for key in expired:
            del leases[key]
        return expired

    # --------------------------------------------------------------------------
    # Public API: Sequences
    # --------------------------------------------------------------------------
    def next_seq(
        self,
        namespace: str,
        holder: str,
        width: int = 4,
        prefix: str = "",
        seed_dir: Optional[Path] = None,
        intent: str = "",
    ) -> Dict[str, Any]:
        """Allocate the next monotonic, never-reused sequence number in `namespace`.

        If `seed_dir` is provided, scans filenames in `seed_dir` so the allocated
        number is guaranteed to be `max(state.next, max_on_disk + 1)`.

        Inputs:
            namespace (str): Logical counter name (e.g. ``migration``, ``adr``).
            holder (str): Agent seat ID or human identifier.
            width (int): Zero-padding width (default: 4 -> ``0001``).
            prefix (str): Optional string prefix (e.g. ``V`` -> ``V0001``).
            seed_dir (Optional[Path]): Optional directory to scan for existing numbers.
            intent (str): Optional human-readable description of what the ID is for.

        Outputs:
            Dict[str, Any]: Allocation result with ``value``, ``formatted``, ``next``, etc.
        """
        ns = _validate_namespace(namespace)
        clean_holder = _validate_holder(holder)
        if not isinstance(width, int) or width < 0 or width > 16:
            raise ValueError("width must be an integer between 0 and 16.")
        if not isinstance(prefix, str) or "\x00" in prefix:
            raise ValueError("prefix must be a string without null bytes.")

        worktree = _current_worktree_path(self.repo_root)

        with self._exclusive_lock():
            state = self._read_state_unlocked()
            sequences = state["sequences"]
            entry = sequences.get(ns)
            if not isinstance(entry, dict):
                entry = {"next": 1, "width": width, "prefix": prefix, "history": []}

            current_next = max(1, int(entry.get("next", 1)))
            max_on_disk = 0
            if seed_dir is not None:
                max_on_disk = _scan_seed_dir_max(Path(seed_dir), prefix=prefix)

            allocated_value = max(current_next, max_on_disk + 1)
            formatted = (
                f"{prefix}{allocated_value:0{width}d}"
                if width > 0
                else f"{prefix}{allocated_value}"
            )
            now_iso = _utc_iso()

            record = {
                "value": allocated_value,
                "formatted": formatted,
                "holder": clean_holder,
                "worktree": worktree,
                "intent": intent,
                "allocated_at": now_iso,
            }
            history = entry.get("history")
            if not isinstance(history, list):
                history = []
            history.append(record)
            if len(history) > MAX_SEQUENCE_HISTORY:
                history = history[-MAX_SEQUENCE_HISTORY:]

            entry["next"] = allocated_value + 1
            entry["width"] = width
            entry["prefix"] = prefix
            entry["last_allocated"] = formatted
            entry["history"] = history
            sequences[ns] = entry

            self._write_state_atomic(state)

        return {
            "ok": True,
            "namespace": ns,
            "value": allocated_value,
            "formatted": formatted,
            "next": allocated_value + 1,
            "holder": clean_holder,
            "worktree": worktree,
            "intent": intent,
            "allocated_at": now_iso,
        }

    # --------------------------------------------------------------------------
    # Public API: Typed Logical Leases
    # --------------------------------------------------------------------------
    def reserve(
        self,
        resource: str,
        holder: str,
        ttl: int = DEFAULT_LEASE_TTL_SECONDS,
        intent: str = "",
        port_range: Tuple[int, int] = DEFAULT_PORT_RANGE,
        check_socket: bool = True,
    ) -> Dict[str, Any]:
        """Acquire or refresh a typed logical lease (`<type>:<key>`).

        Supports `port:auto` to automatically pick the lowest unleased port in
        `port_range` (optionally verifying `127.0.0.1` availability via TCP bind).
        Expired leases are pruned automatically. Calling `reserve()` for a
        resource already held by the same `holder` performs an idempotent refresh.
        Calling `reserve()` for a resource held by another `holder` refuses with
        owner details, worktree, and `expires_in`.

        Inputs:
            resource (str): Typed resource key (e.g. ``port:auto``, ``db:test``).
            holder (str): Agent seat ID or developer callsign.
            ttl (int): Lease duration in seconds (default: 3600).
            intent (str): Human-readable reason for the lease.
            port_range (Tuple[int, int]): Inclusive ``(start, end)`` range for ``port:auto``.
            check_socket (bool): When True, verify loopback bind for ``port:auto``.

        Outputs:
            Dict[str, Any]: Structured result dict with ``ok: True`` on success
                            or ``ok: False`` with conflict details on refusal.
        """
        res_type, res_key = _parse_resource(resource)
        clean_holder = _validate_holder(holder)
        if not isinstance(ttl, (int, float)) or ttl <= 0:
            raise ValueError("ttl must be a positive number of seconds.")

        worktree = _current_worktree_path(self.repo_root)

        with self._exclusive_lock():
            now = time.time()
            state = self._read_state_unlocked()
            self._prune_expired_leases(state, now)
            leases = state["leases"]

            selected_port: Optional[int] = None
            if res_type == "port" and res_key.lower() == "auto":
                start_port, end_port = port_range
                if (
                    not isinstance(start_port, int)
                    or not isinstance(end_port, int)
                    or start_port < 1
                    or end_port > 65535
                    or start_port > end_port
                ):
                    raise ValueError(f"Invalid port_range: {port_range!r}")

                leased_ports: Set[int] = set()
                for lease_key in leases:
                    if lease_key.startswith("port:"):
                        suffix = lease_key.split(":", 1)[1]
                        if suffix.isdigit():
                            leased_ports.add(int(suffix))

                for candidate_port in range(start_port, end_port + 1):
                    if candidate_port in leased_ports:
                        continue
                    if check_socket and not _is_loopback_port_free(candidate_port):
                        continue
                    selected_port = candidate_port
                    break

                if selected_port is None:
                    self._write_state_atomic(state)
                    return {
                        "ok": False,
                        "error": "NO_AVAILABLE_PORT",
                        "resource": "port:auto",
                        "port_range": [start_port, end_port],
                        "message": (
                            f"No unleased/free port available in range "
                            f"{start_port}-{end_port}."
                        ),
                    }
                res_key = str(selected_port)
            elif res_type == "port":
                if not res_key.isdigit() or not (1 <= int(res_key) <= 65535):
                    raise ValueError(
                        f"Invalid port number {res_key!r}. Use 1-65535 or 'port:auto'."
                    )
                selected_port = int(res_key)

            canonical_resource = f"{res_type}:{res_key}"
            existing = leases.get(canonical_resource)

            # Contention check: refuse if another holder owns an active lease.
            if existing is not None and existing.get("holder") != clean_holder:
                expires_in = max(0, int(float(existing.get("expires_epoch", now)) - now))
                self._write_state_atomic(state)
                return {
                    "ok": False,
                    "error": "RESOURCE_HELD",
                    "resource": canonical_resource,
                    "holder": existing.get("holder", ""),
                    "worktree": existing.get("worktree", ""),
                    "intent": existing.get("intent", ""),
                    "expires_at": existing.get("expires_at", ""),
                    "expires_in": expires_in,
                    "message": (
                        f"Resource '{canonical_resource}' is already leased by "
                        f"'{existing.get('holder')}' (worktree: {existing.get('worktree')}, "
                        f"expires in {expires_in}s)."
                    ),
                }

            refreshed = existing is not None and existing.get("holder") == clean_holder
            expires_epoch = now + float(ttl)
            acquired_at = (
                existing.get("acquired_at", _utc_iso(now))
                if refreshed and existing is not None
                else _utc_iso(now)
            )
            effective_intent = (
                intent
                if intent
                else (existing.get("intent", "") if refreshed and existing is not None else "")
            )
            expires_at = _utc_iso(expires_epoch)

            lease_record: Dict[str, Any] = {
                "resource": canonical_resource,
                "type": res_type,
                "key": res_key,
                "holder": clean_holder,
                "worktree": worktree,
                "intent": effective_intent,
                "acquired_at": acquired_at,
                "expires_at": expires_at,
                "expires_epoch": expires_epoch,
                "ttl_seconds": ttl,
            }
            leases[canonical_resource] = lease_record
            self._write_state_atomic(state)

        result: Dict[str, Any] = {
            "ok": True,
            "resource": canonical_resource,
            "type": res_type,
            "key": res_key,
            "holder": clean_holder,
            "worktree": worktree,
            "intent": effective_intent,
            "acquired_at": acquired_at,
            "expires_at": expires_at,
            "expires_in": int(ttl),
            "ttl_seconds": ttl,
            "refreshed": refreshed,
        }
        if selected_port is not None:
            result["port"] = selected_port
        return result

    def release(
        self,
        resource: Optional[str] = None,
        holder: Optional[str] = None,
        release_all: bool = False,
    ) -> Dict[str, Any]:
        """Release an owned lease, or all active leases held by `holder`.

        Inputs:
            resource (Optional[str]): Resource identifier to release (ignored if `release_all=True`).
            holder (str): Holder releasing the lease(s).
            release_all (bool): When True, release every active lease owned by `holder`.

        Outputs:
            Dict[str, Any]: Structured result dict indicating released resources.
        """
        clean_holder = _validate_holder(holder or "")

        with self._exclusive_lock():
            now = time.time()
            state = self._read_state_unlocked()
            self._prune_expired_leases(state, now)
            leases = state["leases"]

            if release_all:
                owned = [
                    key
                    for key, rec in leases.items()
                    if isinstance(rec, dict) and rec.get("holder") == clean_holder
                ]
                for key in owned:
                    del leases[key]
                self._write_state_atomic(state)
                return {
                    "ok": True,
                    "holder": clean_holder,
                    "released": sorted(owned),
                    "count": len(owned),
                }

            if not resource:
                raise ValueError("resource is required unless release_all=True.")
            res_type, res_key = _parse_resource(resource)
            canonical_resource = f"{res_type}:{res_key}"

            existing = leases.get(canonical_resource)
            if existing is None:
                self._write_state_atomic(state)
                return {
                    "ok": False,
                    "error": "NOT_FOUND",
                    "resource": canonical_resource,
                    "message": f"Resource '{canonical_resource}' is not currently leased.",
                }

            if existing.get("holder") != clean_holder:
                self._write_state_atomic(state)
                return {
                    "ok": False,
                    "error": "NOT_OWNER",
                    "resource": canonical_resource,
                    "owner": existing.get("holder", ""),
                    "message": (
                        f"Cannot release '{canonical_resource}': owned by "
                        f"'{existing.get('holder')}', not '{clean_holder}'."
                    ),
                }

            del leases[canonical_resource]
            self._write_state_atomic(state)
            return {
                "ok": True,
                "holder": clean_holder,
                "released": [canonical_resource],
                "count": 1,
            }

    # --------------------------------------------------------------------------
    # Public API: Read-Only State Inspection
    # --------------------------------------------------------------------------
    def list_state(self) -> Dict[str, Any]:
        """Return pruned active leases and sequence watermarks without mutating disk.

        Strictly read-only: never creates or writes `state_path` or `lock_path`.
        """
        now = time.time()
        state = self._read_state_unlocked()

        active_leases: Dict[str, Any] = {}
        for key, rec in sorted(state.get("leases", {}).items()):
            if not isinstance(rec, dict):
                continue
            expires_epoch = float(rec.get("expires_epoch", 0))
            if expires_epoch <= now:
                continue
            item = dict(rec)
            item["expires_in"] = max(0, int(expires_epoch - now))
            active_leases[key] = item

        sequences_out: Dict[str, Any] = {}
        for ns, entry in sorted(state.get("sequences", {}).items()):
            if not isinstance(entry, dict):
                continue
            sequences_out[ns] = {
                "next": int(entry.get("next", 1)),
                "width": int(entry.get("width", 4)),
                "prefix": str(entry.get("prefix", "")),
                "last_allocated": entry.get("last_allocated"),
                "history_count": len(entry.get("history", []))
                if isinstance(entry.get("history"), list)
                else 0,
            }

        return {
            "ok": True,
            "state_path": str(self.state_path),
            "leases": active_leases,
            "sequences": sequences_out,
            "active_lease_count": len(active_leases),
            "sequence_count": len(sequences_out),
        }

    # --------------------------------------------------------------------------
    # Public API: Read-Only Cross-Worktree Conflict Detection
    # --------------------------------------------------------------------------
    def check_conflicts(
        self,
        base: str = "origin/main",
        migration_dir: Optional[str] = None,
        adr_dir: Optional[str] = None,
        repo_root: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Scan all git worktrees for non-file collisions (strictly read-only).

        Detects:
        1. Duplicate numeric prefixes in `migration_dir` across worktrees
           (comparing files added vs `base`, plus untracked/staged additions).
        2. Duplicate numeric prefixes in `adr_dir` across worktrees.
        3. Unreserved modifications to shared lockfiles or schema files
           (`package-lock.json`, `uv.lock`, `schema.prisma`, etc.).

        Inputs:
            base (str): Base git ref to diff against (default: ``origin/main``).
            migration_dir (Optional[str]): Repo-relative directory for migrations.
            adr_dir (Optional[str]): Repo-relative directory for ADRs.
            repo_root (Optional[Path]): Optional git repository directory.

        Outputs:
            Dict[str, Any]: ``{ok, base, conflicts, checked_worktrees}``.
        """
        validated_base = _validate_git_ref(base)
        norm_mig_dir = _normalize_rel_dir(migration_dir) if migration_dir else None
        norm_adr_dir = _normalize_rel_dir(adr_dir) if adr_dir else None
        root = Path(repo_root).resolve() if repo_root is not None else (
            self.repo_root if self.repo_root is not None else Path.cwd()
        )

        # Resolve active leases (read-only) to check whether shared files are reserved.
        active_leases = self.list_state().get("leases", {})

        # Enumerate all worktrees via porcelain output.
        rc, wt_out, wt_err = _run_git(["worktree", "list", "--porcelain"], cwd=root)
        if rc != 0:
            return {
                "ok": False,
                "base": validated_base,
                "error": f"Failed to list git worktrees: {wt_err.strip()}",
                "conflicts": [],
                "checked_worktrees": [],
            }

        worktrees = _parse_worktree_porcelain(wt_out)

        # Verify base ref; if default 'origin/main' does not exist locally, try 'main'/'master'.
        effective_base = validated_base
        rc_base, _, _ = _run_git(["rev-parse", "--verify", "--quiet", effective_base], cwd=root)
        if rc_base != 0 and validated_base == "origin/main":
            for fallback in ("main", "master"):
                rc_fb, _, _ = _run_git(["rev-parse", "--verify", "--quiet", fallback], cwd=root)
                if rc_fb == 0:
                    effective_base = fallback
                    break

        mig_prefixes: Dict[int, List[Dict[str, str]]] = {}
        adr_prefixes: Dict[int, List[Dict[str, str]]] = {}
        conflicts: List[Dict[str, Any]] = []
        checked_worktrees: List[Dict[str, Any]] = []

        for wt in worktrees:
            wt_path = Path(wt["path"])
            branch = wt.get("branch", "HEAD")
            if not wt_path.exists() or not wt_path.is_dir():
                continue

            added_files, modified_files = _collect_worktree_changes(wt_path, effective_base)
            checked_worktrees.append(
                {
                    "path": str(wt_path),
                    "branch": branch,
                    "added_count": len(added_files),
                    "modified_count": len(modified_files),
                }
            )

            # 1. Track added migration numeric prefixes.
            if norm_mig_dir:
                prefix_slash = norm_mig_dir + "/"
                for rel_file in sorted(added_files):
                    if rel_file.startswith(prefix_slash):
                        fname = Path(rel_file).name
                        extracted = _extract_leading_number(fname)
                        if extracted is None and fname.startswith(("V", "v")):
                            extracted = _extract_leading_number(fname, prefix=fname[0])
                        if extracted is not None:
                            num, raw_digits = extracted
                            mig_prefixes.setdefault(num, []).append(
                                {
                                    "worktree": str(wt_path),
                                    "branch": branch,
                                    "file": rel_file,
                                    "prefix": raw_digits,
                                }
                            )

            # 2. Track added ADR numeric prefixes.
            if norm_adr_dir:
                prefix_slash = norm_adr_dir + "/"
                for rel_file in sorted(added_files):
                    if rel_file.startswith(prefix_slash):
                        fname = Path(rel_file).name
                        extracted = _extract_leading_number(fname)
                        if extracted is not None:
                            num, raw_digits = extracted
                            adr_prefixes.setdefault(num, []).append(
                                {
                                    "worktree": str(wt_path),
                                    "branch": branch,
                                    "file": rel_file,
                                    "prefix": raw_digits,
                                }
                            )

            # 3. Check unreserved edits to shared lockfiles or schema files.
            for rel_file in sorted(added_files | modified_files):
                basename_lower = Path(rel_file).name.lower()
                res_kind: Optional[str] = None
                if basename_lower in SHARED_LOCKFILES:
                    res_kind = "lockfile"
                elif basename_lower in SHARED_SCHEMA_FILES:
                    res_kind = "schema"

                if res_kind is not None:
                    # Accept lease matching either `<kind>:<basename>` or `<kind>:<relpath>`.
                    key_base = f"{res_kind}:{Path(rel_file).name}"
                    key_full = f"{res_kind}:{rel_file}"
                    if key_base not in active_leases and key_full not in active_leases:
                        conflicts.append(
                            {
                                "kind": "unreserved_shared_file",
                                "resource_type": res_kind,
                                "file": rel_file,
                                "worktree": str(wt_path),
                                "branch": branch,
                                "suggested_resource": key_base,
                                "message": (
                                    f"Unreserved {res_kind} edit '{rel_file}' in worktree "
                                    f"'{wt_path}' ({branch}). Reserve '{key_base}' first."
                                ),
                            }
                        )

        # Report any numeric migration prefix colliding across >=2 worktrees or files.
        for num, entries in sorted(mig_prefixes.items()):
            distinct_files = {(e["worktree"], e["file"]) for e in entries}
            distinct_worktrees = {e["worktree"] for e in entries}
            if len(distinct_worktrees) >= 2 or len(distinct_files) >= 2:
                conflicts.append(
                    {
                        "kind": "duplicate_migration_prefix",
                        "number": num,
                        "prefix": entries[0]["prefix"],
                        "directory": norm_mig_dir,
                        "entries": entries,
                        "message": (
                            f"Duplicate migration prefix '{entries[0]['prefix']}' "
                            f"detected across {len(entries)} files in '{norm_mig_dir}'."
                        ),
                    }
                )

        # Report any numeric ADR prefix colliding across >=2 worktrees or files.
        for num, entries in sorted(adr_prefixes.items()):
            distinct_files = {(e["worktree"], e["file"]) for e in entries}
            distinct_worktrees = {e["worktree"] for e in entries}
            if len(distinct_worktrees) >= 2 or len(distinct_files) >= 2:
                conflicts.append(
                    {
                        "kind": "duplicate_adr_prefix",
                        "number": num,
                        "prefix": entries[0]["prefix"],
                        "directory": norm_adr_dir,
                        "entries": entries,
                        "message": (
                            f"Duplicate ADR prefix '{entries[0]['prefix']}' "
                            f"detected across {len(entries)} files in '{norm_adr_dir}'."
                        ),
                    }
                )

        return {
            "ok": len(conflicts) == 0,
            "base": effective_base,
            "conflicts": conflicts,
            "checked_worktrees": checked_worktrees,
        }


# ------------------------------------------------------------------------------
# Git Porcelain Parsing Helpers
# ------------------------------------------------------------------------------
def _parse_worktree_porcelain(output: str) -> List[Dict[str, str]]:
    """Parse `git worktree list --porcelain` into a list of worktree dicts."""
    worktrees: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            if current.get("path"):
                worktrees.append(current)
            current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):].strip()
        elif line.startswith("branch "):
            branch_ref = line[len("branch "):].strip()
            if branch_ref.startswith("refs/heads/"):
                branch_ref = branch_ref[len("refs/heads/"):]
            current["branch"] = branch_ref
        elif line == "detached":
            current["branch"] = "DETACHED"
    if current.get("path"):
        worktrees.append(current)
    return worktrees


def _collect_worktree_changes(
    wt_path: Path, base_ref: str
) -> Tuple[Set[str], Set[str]]:
    """Collect added and modified repo-relative file paths in a single worktree.

    Combines committed changes (`git diff --name-status <base>...HEAD`) with
    uncommitted staged, unstaged, and untracked files (`git status --porcelain`).
    """
    added: Set[str] = set()
    modified: Set[str] = set()

    # 1. Committed changes relative to base_ref.
    rc, diff_out, _ = _run_git(
        ["diff", "--name-status", f"{base_ref}...HEAD"], cwd=wt_path
    )
    if rc == 0:
        for line in diff_out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            status = parts[0].strip()
            rel = parts[-1].replace("\\", "/").strip()
            if status.startswith("A"):
                added.add(rel)
            elif status.startswith(("M", "R", "T")):
                modified.add(rel)

    # 2. Uncommitted working-tree changes (staged, unstaged, untracked).
    rc_st, st_out, _ = _run_git(
        ["status", "--porcelain", "--untracked-files=all"], cwd=wt_path
    )
    if rc_st == 0:
        for line in st_out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            rel = line[3:].strip()
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            rel = rel.strip('"').replace("\\", "/")
            if code == "??" or "A" in code:
                added.add(rel)
            elif "M" in code or "R" in code:
                modified.add(rel)

    return added, modified


# ==============================================================================
# Standalone CLI (`python3 -m pact.resources`)
# ==============================================================================
def _parse_port_range(raw: str) -> Tuple[int, int]:
    """Parse a `START-END` port range string into a tuple of ints."""
    if "-" not in raw:
        raise argparse.ArgumentTypeError("port-range must be formatted as START-END (e.g. 3000-3999).")
    left, right = raw.split("-", 1)
    try:
        start, end = int(left.strip()), int(right.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port-range endpoints must be integers.") from exc
    if start < 1 or end > 65535 or start > end:
        raise argparse.ArgumentTypeError("port-range must satisfy 1 <= START <= END <= 65535.")
    return start, end


def _emit(payload: Dict[str, Any], as_json: bool, human_lines: List[str]) -> None:
    """Print either canonical JSON or concise human-readable output."""
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for line in human_lines:
            print(line)


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint for `python3 -m pact.resources`."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--state",
        type=Path,
        default=argparse.SUPPRESS,
        help="Explicit path to resource state JSON (default: <git-common-dir>/magi_resources.json).",
    )
    common.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )

    parser = argparse.ArgumentParser(
        prog="python3 -m pact.resources",
        description="Magi Pact Resource & Sequence Coordinator (zero-dependency stdlib).",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command")

    # next-seq
    p_seq = sub.add_parser(
        "next-seq",
        parents=[common],
        help="Allocate the next monotonic sequence number (e.g. migration, adr).",
    )
    p_seq.add_argument("namespace", help="Sequence namespace (e.g. migration, adr).")
    p_seq.add_argument("--holder", required=True, help="Holder seat ID or developer handle.")
    p_seq.add_argument("--width", type=int, default=4, help="Zero-padding width (default: 4).")
    p_seq.add_argument("--prefix", default="", help="Optional prefix (e.g. 'V').")
    p_seq.add_argument(
        "--seed-dir",
        type=Path,
        default=None,
        help="Directory to scan so next >= max_on_disk + 1.",
    )
    p_seq.add_argument("--intent", default="", help="Short description of what this ID is for.")

    # reserve
    p_res = sub.add_parser(
        "reserve",
        parents=[common],
        help="Reserve a typed logical resource (e.g. port:auto, db:test, schema:prisma).",
    )
    p_res.add_argument("resource", help="Typed resource (<type>:<key>, e.g. port:auto).")
    p_res.add_argument("--holder", required=True, help="Holder seat ID or developer handle.")
    p_res.add_argument(
        "--ttl",
        type=int,
        default=DEFAULT_LEASE_TTL_SECONDS,
        help=f"Lease TTL in seconds (default: {DEFAULT_LEASE_TTL_SECONDS}).",
    )
    p_res.add_argument("--intent", default="", help="Reason for reserving this resource.")
    p_res.add_argument(
        "--port-range",
        type=_parse_port_range,
        default=DEFAULT_PORT_RANGE,
        help="Inclusive port range START-END for port:auto (default: 3000-3999).",
    )
    p_res.add_argument(
        "--no-check-socket",
        action="store_true",
        help="Skip loopback 127.0.0.1 TCP bind probe during port:auto allocation.",
    )

    # release
    p_rel = sub.add_parser(
        "release",
        parents=[common],
        help="Release an owned logical resource lease (or --all for a holder).",
    )
    p_rel.add_argument("resource", nargs="?", default=None, help="Resource to release.")
    p_rel.add_argument("--holder", required=True, help="Holder releasing the lease(s).")
    p_rel.add_argument(
        "--all",
        dest="release_all",
        action="store_true",
        help="Release all active leases owned by --holder.",
    )

    # list
    sub.add_parser(
        "list",
        parents=[common],
        help="List active resource leases and sequence watermarks (read-only).",
    )

    # check-conflicts
    p_chk = sub.add_parser(
        "check-conflicts",
        parents=[common],
        help="Scan git worktrees for duplicate migration/ADR prefixes and unreserved shared files.",
    )
    p_chk.add_argument(
        "--base",
        default="origin/main",
        help="Base git ref to compare worktrees against (default: origin/main).",
    )
    p_chk.add_argument(
        "--migration-dir",
        default=None,
        help="Repo-relative migrations directory (e.g. migrations or db/migrations).",
    )
    p_chk.add_argument(
        "--adr-dir",
        default=None,
        help="Repo-relative ADR directory (e.g. docs/adr).",
    )
    p_chk.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root directory (default: current working directory).",
    )

    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))

    if not args.command:
        parser.print_help()
        return 0

    try:
        coord = ResourceCoordinator(
            state_path=getattr(args, "state", None),
            repo_root=getattr(args, "repo_root", None),
        )

        if args.command == "next-seq":
            res = coord.next_seq(
                namespace=args.namespace,
                holder=args.holder,
                width=args.width,
                prefix=args.prefix,
                seed_dir=args.seed_dir,
                intent=args.intent,
            )
            _emit(
                res,
                as_json,
                [
                    f"Allocated {res['namespace']}: {res['formatted']} "
                    f"(holder={res['holder']}, next={res['next']})"
                ],
            )
            return 0

        if args.command == "reserve":
            res = coord.reserve(
                resource=args.resource,
                holder=args.holder,
                ttl=args.ttl,
                intent=args.intent,
                port_range=args.port_range,
                check_socket=not args.no_check_socket,
            )
            if res["ok"]:
                action = "Refreshed" if res.get("refreshed") else "Reserved"
                _emit(
                    res,
                    as_json,
                    [
                        f"{action} {res['resource']} for {res['holder']} "
                        f"(expires_in={res['expires_in']}s)"
                    ],
                )
                return 0
            _emit(res, as_json, [f"REFUSED: {res.get('message', res.get('error'))}"])
            return 1

        if args.command == "release":
            res = coord.release(
                resource=args.resource,
                holder=args.holder,
                release_all=args.release_all,
            )
            if res["ok"]:
                _emit(
                    res,
                    as_json,
                    [
                        f"Released {res['count']} lease(s) for {res['holder']}: "
                        f"{', '.join(res['released']) if res['released'] else 'none'}"
                    ],
                )
                return 0
            _emit(res, as_json, [f"FAILED: {res.get('message', res.get('error'))}"])
            return 1

        if args.command == "list":
            res = coord.list_state()
            lines = [f"State: {res['state_path']}"]
            lines.append(f"Active Leases ({res['active_lease_count']}):")
            if not res["leases"]:
                lines.append("  (none)")
            else:
                for key, info in res["leases"].items():
                    lines.append(
                        f"  - {key} -> {info['holder']} "
                        f"(expires_in={info['expires_in']}s, intent={info.get('intent', '')})"
                    )
            lines.append(f"Sequences ({res['sequence_count']}):")
            if not res["sequences"]:
                lines.append("  (none)")
            else:
                for ns, info in res["sequences"].items():
                    lines.append(
                        f"  - {ns}: next={info['next']} (last={info.get('last_allocated')})"
                    )
            _emit(res, as_json, lines)
            return 0

        if args.command == "check-conflicts":
            res = coord.check_conflicts(
                base=args.base,
                migration_dir=args.migration_dir,
                adr_dir=args.adr_dir,
                repo_root=args.repo_root,
            )
            conflict_count = len(res["conflicts"])
            status_text = (
                "OK (0 conflicts)" if res["ok"] else f"{conflict_count} conflict(s)"
            )
            lines = [
                f"Checked {len(res['checked_worktrees'])} worktree(s) against "
                f"{res['base']}: {status_text}"
            ]
            for conflict in res["conflicts"]:
                lines.append(f"  [CONFLICT] {conflict.get('message', conflict)}")
            _emit(res, as_json, lines)
            return 0 if res["ok"] else 1

    except ValueError as exc:
        err_payload = {"ok": False, "error": "INVALID_ARGUMENT", "message": str(exc)}
        _emit(err_payload, as_json, [f"ERROR: {exc}"])
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
