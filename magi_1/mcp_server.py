#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - CANONICAL MODEL CONTEXT PROTOCOL (MCP) STDIO SERVER
# ==============================================================================
# PROGRAM:       magi_1/mcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Canonical zero-dependency Python 3.9+ stdlib JSON-RPC 2.0 MCP
#                stdio server (v2.3.0) supporting both MAGI_0 and MAGI_1 rooms
#                (--edition auto|magi_0|magi_1). Exposes 11 strictly read-only
#                tools (core status/seats/claims/inbox/static, resources +
#                cross-worktree conflict scans, sequences, DDD AST guard, and
#                fsmcp bounded fs_list/fs_read) plus MCP resources/list and
#                resources/read, structuredContent, ToolAnnotations, strict
#                root containment, and fail-closed comms/STOP.
#
# CHANGE HISTORY:
#   2026-12-06  Magi 6  Initial zero-dependency MCP stdio server with 5
#                       read-only tools, strict root containment, and
#                       MCP ToolAnnotations (readOnlyHint=true).
#   2026-12-07  Magi 2  Unified canonical 6-tool server adding magi_check_claim,
#                       pure-Python room readers, symlink/traversal guards,
#                       --room/MAGI_ROOM support, and fail-closed comms/STOP.
#   2026-12-07  Magi    Added logical resource leases, sequence watermarks, and
#                       optional read-only cross-worktree conflict detection.
#   2026-12-07  Magi 2  Upgraded to v2.3.0: unified magi_0/magi_1 edition
#                       detection, MCP resources/list + resources/read, 5 new
#                       read-only tools (magi_resources, magi_seq_list,
#                       magi_check_ddd, magi_fs_list, magi_fs_read), and
#                       structuredContent responses.
# ==============================================================================

"""Canonical zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0 & MAGI_1.

Security & Containment
----------------------
- **Read-Only Surface**: Every exposed tool is strictly read-only and annotated
  with MCP ``ToolAnnotations`` (``readOnlyHint: true``, ``destructiveHint: false``,
  ``idempotentHint: true``, ``openWorldHint: false``) and strict JSON schemas
  (``additionalProperties: false``). Every ``tools/call`` returns both ``content``
  text and ``structuredContent`` JSON dict.
- **Unified Edition Support**: ``--edition auto|magi_0|magi_1`` auto-detects
  ``magi_1`` (``comms/seats/`` or ``magi_config.json``) versus ``magi_0``
  (``check_magi0.py`` or ``comms/agent*``).
- **MCP Resources**: Advertises ``resources: {}`` and implements
  ``resources/list`` and ``resources/read`` for ``pact://handoff``,
  ``pact://seats``, ``pact://claims``, ``pact://resources``,
  ``pact://sequences``, and ``pact://ddd/contexts``.
- **Fail-Closed on comms/STOP**: Operational tools refuse execution immediately
  when ``comms/STOP`` exists (or if ``comms/`` or ``comms/STOP`` is a symlink).
  ``magi_status`` (and alias ``magi_room_status``) reports ``stop_active: true``
  and ``stopped: true`` explicitly.
- **Strict Root & Path Containment**: Rejects absolute paths, ``..`` traversal,
  null bytes, Windows drive prefixes, private directories (``.magi_local``,
  ``.git``), and symlinks anywhere in the path chain.
- **No Shell Execution**: Subprocesses always run with ``shell=False``,
  explicit argument lists, validated inputs, and bounded timeouts.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Set, Tuple

# ------------------------------------------------------------------------------
# Protocol Constants & Validation Rules
# ------------------------------------------------------------------------------
# Default MCP protocol version advertised during initialize handshake.
DEFAULT_PROTOCOL_VERSION: str = "2025-03-26"

# Server identity metadata returned in MCP initialize responses.
SERVER_NAME: str = "magi-pact-mcp"
SERVER_VERSION: str = "2.3.0"

# Supported JSON-RPC 2.0 version tag.
JSONRPC_VERSION: str = "2.0"

# Supported edition selector values for --edition CLI flag and server init.
VALID_EDITIONS: Tuple[str, ...] = ("auto", "magi_0", "magi_1")

# Standard JSON-RPC 2.0 error codes used for malformed or invalid requests.
ERR_PARSE: int = -32700
ERR_INVALID_REQUEST: int = -32600
ERR_METHOD_NOT_FOUND: int = -32601
ERR_INVALID_PARAMS: int = -32602
ERR_INTERNAL: int = -32603

# Canonical room work modes recognized by MAGI_1.
VALID_WORK_MODES: Tuple[str, ...] = ("solo", "pair", "group")

# Default seat inactivity timeout in minutes (matches magi.py).
DEFAULT_IDLE_TIMEOUT_MINUTES: int = 120

# Maximum bytes read from any room JSON or text file (2 MiB OOM guard).
MAX_READ_BYTES: int = 2 * 1024 * 1024

# Maximum sequence formatting width (matches magi.py).
MAX_SEQUENCE_WIDTH: int = 16

# Bounded fsmcp limits for magi_fs_list and magi_fs_read.
DEFAULT_FS_LIST_MAX_ENTRIES: int = 100
HARD_FS_LIST_MAX_ENTRIES: int = 200
DEFAULT_FS_READ_MAX_BYTES: int = 32768
HARD_FS_READ_MAX_BYTES: int = 65536

# Sensitive top-level room directories that must never be claimed or probed.
SENSITIVE_TOP_LEVEL_PREFIXES: Set[str] = {".magi_local", ".git", "comms"}

# Private directories strictly blocked from bounded filesystem listing/reading.
FS_FORBIDDEN_TOP_LEVEL: Set[str] = {".magi_local", ".git"}

# Pattern matching Windows drive-letter prefixes such as "C:" or "D:/foo".
WINDOWS_DRIVE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")

# Strict seat identifier pattern preventing CLI flag injection or traversal.
SEAT_ID_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Pattern matching MAGI_0 agent seat directories (e.g., agent1, agent2).
MAGI0_SEAT_DIR_RE: re.Pattern[str] = re.compile(r"^agent[0-9]+$", re.IGNORECASE)

# Safe git ref pattern preventing CLI flag injection in read-only git checks.
GIT_REF_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@~^-]{0,127}$")

# Shared lockfile and schema basenames checked during optional conflict scans.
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
SHARED_SCHEMA_FILES: Set[str] = {
    "schema.prisma",
    "schema.sql",
    "schema.graphql",
    "structure.sql",
    "alembic.ini",
}

# Bounded subprocess timeout (seconds) to prevent hung MCP tool calls.
DEFAULT_TOOL_TIMEOUT_SECONDS: int = 30

# Canonical MAGI_1 script directory (directory containing this server script).
DEFAULT_ROOT_DIR: Path = Path(__file__).resolve().parent


# ------------------------------------------------------------------------------
# Time, Edition & Path Security Helpers
# ------------------------------------------------------------------------------
def utc_now() -> datetime:
    """Return the current UTC datetime with timezone info.

    Returns:
        datetime: Current timezone-aware UTC timestamp.
    """
    return datetime.now(timezone.utc)


def parse_iso(value: str) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp string safely.

    Args:
        value: Timestamp string (supports trailing 'Z' or explicit offset).

    Returns:
        Optional[datetime]: Timezone-aware UTC datetime, or None if invalid.
    """
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def seat_prefix_of(seat_id: str) -> str:
    """Extract the lowercased human handle prefix from a seat ID.

    Args:
        seat_id: Seat identifier such as ``alice-1``.

    Returns:
        str: Lowercased handle prefix (e.g. ``alice``).
    """
    if "-" in seat_id:
        return seat_id.rsplit("-", 1)[0].lower()
    return seat_id.lower()


def validate_root_dir(root_dir: Path) -> Path:
    """Validate that the target room root directory exists and is not a symlink.

    Args:
        root_dir: Candidate MAGI room root directory.

    Returns:
        Path: Resolved canonical directory path.

    Raises:
        ValueError: If root_dir is a symlink, missing, or not a directory.
    """
    # Refuse symlinks at the root boundary so targets cannot be redirected.
    if root_dir.is_symlink():
        raise ValueError("Refusing symlinked MAGI room root directory.")
    resolved = root_dir.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError("MAGI room root directory does not exist or is not a directory.")
    return resolved


def detect_edition(root_dir: Path, requested: str = "auto") -> str:
    """Resolve the room edition ('magi_0' or 'magi_1') safely.

    When ``requested`` is ``"auto"``, detects ``magi_1`` via ``comms/seats/``,
    ``magi_config.json``, or ``check_magi1.py``, and ``magi_0`` via
    ``check_magi0.py`` or ``comms/agent*`` directories.

    Args:
        root_dir: Validated canonical room root directory.
        requested: Requested edition mode ('auto', 'magi_0', or 'magi_1').

    Returns:
        str: Resolved edition ('magi_0' or 'magi_1').

    Raises:
        ValueError: If ``requested`` is not in ``VALID_EDITIONS``.
    """
    if requested not in VALID_EDITIONS:
        raise ValueError(f"Invalid edition {requested!r}; expected one of {VALID_EDITIONS}.")
    if requested in ("magi_0", "magi_1"):
        return requested

    # Step 1: Check explicit MAGI_1 layout indicators without following symlinks.
    seats_dir = root_dir / "comms" / "seats"
    cfg_file = root_dir / "magi_config.json"
    check1_file = root_dir / "check_magi1.py"
    if (
        (seats_dir.exists() and not seats_dir.is_symlink() and seats_dir.is_dir())
        or (cfg_file.exists() and not cfg_file.is_symlink() and cfg_file.is_file())
        or (check1_file.exists() and not check1_file.is_symlink() and check1_file.is_file())
    ):
        return "magi_1"

    # Step 2: Check MAGI_0 layout indicators (check_magi0.py or comms/agent*).
    check0_file = root_dir / "check_magi0.py"
    if check0_file.exists() and not check0_file.is_symlink() and check0_file.is_file():
        return "magi_0"

    comms_dir = root_dir / "comms"
    if comms_dir.exists() and not comms_dir.is_symlink() and comms_dir.is_dir():
        for entry in comms_dir.iterdir():
            if not entry.is_symlink() and entry.is_dir() and entry.name.lower().startswith("agent"):
                return "magi_0"

    # Default to magi_1 for empty/uninitialized rooms.
    return "magi_1"


def assert_no_symlink_in_chain(path: Path, root: Path) -> Path:
    """Verify that root and every component down to path are non-symlinks.

    Also verifies lexical containment and that the resolved parent stays
    strictly inside ``root.resolve()``.

    Args:
        path: Candidate path inside ``root``.
        root: Canonical room root directory.

    Returns:
        Path: Normalized path guaranteed to stay inside ``root``.

    Raises:
        ValueError: If any component is a symlink or escapes ``root``.
    """
    # Step 1: Reject symlinked room roots immediately.
    if root.is_symlink():
        raise ValueError("Security error: room root directory cannot be a symlink.")
    root_resolved = root.resolve()

    # Step 2: Confirm lexical containment without following symlinks.
    norm_root = os.path.normpath(os.path.abspath(str(root)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    if norm_target != norm_root and not norm_target.startswith(norm_root + os.sep):
        raise ValueError(f"Security error: path '{path}' escapes room root.")

    # Step 3: Walk every relative path segment and reject any symlink.
    rel = Path(norm_target).relative_to(Path(norm_root))
    if ".." in rel.parts:
        raise ValueError(f"Security error: path '{path}' contains parent traversal.")
    current = Path(norm_root)
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Security error: symlink detected in path chain: {part}")

    # Step 4: Confirm resolved parent directory stays inside resolved root.
    safe_path = Path(norm_target)
    if safe_path != Path(norm_root):
        parent_resolved = safe_path.parent.resolve()
        try:
            parent_resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("Security error: resolved parent escapes room root.") from exc
    return safe_path


def normalize_rel_path(raw_path: str, room_root: Path) -> str:
    """Validate and normalize a room-relative path for claim lookups.

    Rejects null bytes, empty strings, '.', '..', absolute paths, Windows drive
    prefixes, symlinks in the path chain, and sensitive top-level directories.

    Args:
        raw_path: Caller-supplied relative path string.
        room_root: Canonical room root directory.

    Returns:
        str: Clean POSIX-style relative path inside ``room_root``.

    Raises:
        ValueError: If the path fails any security or normalization rule.
    """
    # Step 1: Validate type and reject null bytes before any string operations.
    if not isinstance(raw_path, str):
        raise ValueError("Security error: path must be a string.")
    if "\x00" in raw_path:
        raise ValueError("Security error: path cannot contain null bytes.")

    # Step 2: Normalize slashes and reject empty, '.', or absolute inputs.
    cleaned = raw_path.replace("\\", "/").strip()
    if not cleaned or cleaned == ".":
        raise ValueError("Invalid path: path cannot be empty or '.'.")
    if cleaned.startswith("/") or WINDOWS_DRIVE_RE.match(cleaned):
        raise ValueError("Security error: path must be relative to the MAGI room.")

    candidate = Path(cleaned)
    if candidate.is_absolute() or not candidate.parts or ".." in candidate.parts:
        raise ValueError(
            "Security error: path traversal ('..') and absolute paths are forbidden."
        )

    # Step 3: Verify no symlink exists anywhere along the candidate path chain.
    full_candidate = room_root / candidate
    safe_full = assert_no_symlink_in_chain(full_candidate, room_root)

    # Step 4: Verify resolved target stays within room_root and is not root itself.
    resolved = safe_full.resolve()
    try:
        rel = resolved.relative_to(room_root.resolve())
    except ValueError as exc:
        raise ValueError("Security error: resolved path escapes MAGI room.") from exc

    rel_posix = rel.as_posix()
    if not rel_posix or rel_posix == "." or not rel.parts:
        raise ValueError("Invalid path: path cannot resolve to the room root.")

    # Step 5: Reject protected internal directories (.magi_local, .git, comms).
    if rel.parts[0].lower() in SENSITIVE_TOP_LEVEL_PREFIXES:
        raise ValueError(
            f"Security error: path targets protected directory '{rel.parts[0]}'."
        )
    return rel_posix


def resolve_bounded_fs_path(
    raw_path: str, room_root: Path, allow_root: bool = False
) -> Tuple[Path, str]:
    """Resolve a bounded filesystem subpath strictly inside ``room_root``.

    Used by ``magi_fs_list`` and ``magi_fs_read``. Rejects ``..``, absolute
    paths, Windows drive prefixes, null bytes, symlinks anywhere in the chain,
    and private directories (``.magi_local``, ``.git``).

    Args:
        raw_path: Caller-supplied relative path string.
        room_root: Canonical room root directory.
        allow_root: If True, allows ``""`` or ``"."`` to address ``room_root``.

    Returns:
        Tuple[Path, str]: ``(safe_abs_path, normalized_posix_rel_path)``.

    Raises:
        ValueError: If the path fails any containment or security check.
    """
    if not isinstance(raw_path, str):
        raise ValueError("Security error: path must be a string.")
    if "\x00" in raw_path:
        raise ValueError("Security error: path cannot contain null bytes.")

    cleaned = raw_path.replace("\\", "/").strip()
    if cleaned in ("", "."):
        if allow_root:
            return room_root, "."
        raise ValueError("Invalid path: file path cannot be empty or '.'.")

    if cleaned.startswith("/") or WINDOWS_DRIVE_RE.match(cleaned):
        raise ValueError("Security error: path must be relative to the confined root.")

    candidate = Path(cleaned)
    if candidate.is_absolute() or not candidate.parts or ".." in candidate.parts:
        raise ValueError("Security error: parent traversal ('..') and absolute paths are forbidden.")

    # Verify symlink-free containment along every path segment.
    safe_full = assert_no_symlink_in_chain(room_root / candidate, room_root)
    resolved = safe_full.resolve()
    try:
        rel = resolved.relative_to(room_root.resolve())
    except ValueError as exc:
        raise ValueError("Security error: resolved path escapes confined root.") from exc

    rel_posix = rel.as_posix()
    if rel_posix == ".":
        if allow_root:
            return room_root, "."
        raise ValueError("Invalid path: path resolves to root directory.")

    # Never expose private local session tokens or raw VCS internals.
    if rel.parts and rel.parts[0].lower() in FS_FORBIDDEN_TOP_LEVEL:
        raise ValueError(
            f"Security error: access to private directory '{rel.parts[0]}' is forbidden."
        )
    return safe_full, rel_posix


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Check case-insensitively whether two relative paths match or nest.

    Args:
        path_a: First normalized POSIX relative path.
        path_b: Second normalized POSIX relative path.

    Returns:
        bool: True if exact match or one path is an ancestor of the other.
    """
    a = path_a.replace("\\", "/").strip().rstrip("/").lower()
    b = path_b.replace("\\", "/").strip().rstrip("/").lower()
    if not a or not b:
        return False
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


# ------------------------------------------------------------------------------
# Read-Only MAGI_0 & MAGI_1 Room State Readers
# ------------------------------------------------------------------------------
def read_json_safe(path: Path, room_root: Path) -> Optional[Any]:
    """Read and parse a JSON file inside room_root without following symlinks.

    Args:
        path: Target JSON file path.
        room_root: Canonical room root directory.

    Returns:
        Optional[Any]: Parsed JSON value, or None if missing/invalid/unsafe.
    """
    try:
        safe_path = assert_no_symlink_in_chain(path, room_root)
    except ValueError:
        return None
    if not safe_path.exists() or not safe_path.is_file():
        return None
    try:
        if safe_path.stat().st_size > MAX_READ_BYTES:
            return None
        return json.loads(safe_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def read_text_safe(path: Path, room_root: Path) -> Optional[str]:
    """Read a UTF-8 text file inside room_root without following symlinks.

    Args:
        path: Target text file path.
        room_root: Canonical room root directory.

    Returns:
        Optional[str]: File text content, or None if missing/unreadable/unsafe.
    """
    try:
        safe_path = assert_no_symlink_in_chain(path, room_root)
    except ValueError:
        return None
    if not safe_path.exists() or not safe_path.is_file():
        return None
    try:
        if safe_path.stat().st_size > MAX_READ_BYTES:
            return None
        return safe_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def is_room_stopped(room_root: Path) -> bool:
    """Return True if the emergency comms/STOP brake file exists.

    Fails closed (returns True) if comms/ or comms/STOP is a symlink.

    Args:
        room_root: Canonical room root directory.

    Returns:
        bool: True when STOP is active or STOP path integrity is compromised.
    """
    stop_path = room_root / "comms" / "STOP"
    try:
        safe_stop = assert_no_symlink_in_chain(stop_path, room_root)
    except ValueError:
        # Fail closed if comms/ or comms/STOP has been tampered with via symlink.
        return True
    return safe_stop.exists()


def load_room_config(room_root: Path) -> Dict[str, Any]:
    """Load magi_config.json with safe defaults.

    Args:
        room_root: Canonical room root directory.

    Returns:
        Dict[str, Any]: Merged room configuration dictionary.
    """
    config: Dict[str, Any] = {
        "work_mode": "group",
        "collaboration_mode": "group",
        "idle_timeout_minutes": DEFAULT_IDLE_TIMEOUT_MINUTES,
    }
    loaded = read_json_safe(room_root / "magi_config.json", room_root)
    if isinstance(loaded, dict):
        config.update(loaded)
    return config


def get_room_mode(config: Dict[str, Any]) -> str:
    """Extract and validate the room work mode ('solo', 'pair', or 'group').

    Args:
        config: Loaded room configuration dictionary.

    Returns:
        str: Validated work mode string.
    """
    raw = str(
        config.get("work_mode") or config.get("collaboration_mode") or "group"
    ).strip().lower()
    if raw in VALID_WORK_MODES:
        return raw
    return "group"


def load_blocked_handles(room_root: Path) -> Set[str]:
    """Read lowercased blocked handles from comms/BLOCKED.txt safely.

    Args:
        room_root: Canonical room root directory.

    Returns:
        Set[str]: Set of lowercased blocked handles/seat IDs.
    """
    text = read_text_safe(room_root / "comms" / "BLOCKED.txt", room_root)
    if text is None:
        return set()
    handles: Set[str] = set()
    for line in text.splitlines():
        cleaned = line.split("#", 1)[0].strip().lower()
        if cleaned:
            handles.add(cleaned)
    return handles


def is_seat_stale(presence: Dict[str, Any], idle_minutes: int) -> bool:
    """Return True if an active seat has exceeded the room idle timeout.

    Args:
        presence: Parsed seat ``presence.json`` dictionary.
        idle_minutes: Room idle timeout in minutes.

    Returns:
        bool: True if seat is stale.
    """
    if presence.get("status") != "active":
        return False
    cutoff = utc_now() - timedelta(minutes=max(1, idle_minutes))
    last_seen_raw = str(presence.get("last_seen") or presence.get("joined_at") or "")
    last_seen = parse_iso(last_seen_raw)
    return last_seen is None or last_seen <= cutoff


def _iter_seat_dirs(room_root: Path, edition: str = "magi_1") -> List[Tuple[str, Path]]:
    """Return sorted ``(seat_id, seat_dir_path)`` pairs for the given edition.

    Args:
        room_root: Canonical room root directory.
        edition: Resolved room edition ('magi_0' or 'magi_1').

    Returns:
        List[Tuple[str, Path]]: Validated non-symlink seat directories.
    """
    if edition == "magi_0":
        base_dir = room_root / "comms"
        try:
            safe_base = assert_no_symlink_in_chain(base_dir, room_root)
        except ValueError:
            return []
        if not safe_base.exists() or not safe_base.is_dir():
            return []
        pairs: List[Tuple[str, Path]] = []
        for entry in sorted(safe_base.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if MAGI0_SEAT_DIR_RE.match(entry.name) or entry.name.lower().startswith("agent"):
                pairs.append((entry.name, entry))
        return pairs

    # Default MAGI_1 layout: comms/seats/<seat_id>/
    seats_dir = room_root / "comms" / "seats"
    try:
        safe_seats_dir = assert_no_symlink_in_chain(seats_dir, room_root)
    except ValueError:
        return []
    if not safe_seats_dir.exists() or not safe_seats_dir.is_dir():
        return []
    return [
        (entry.name, entry)
        for entry in sorted(safe_seats_dir.iterdir(), key=lambda p: p.name)
        if entry.is_dir() and not entry.is_symlink()
    ]


def collect_active_seats(room_root: Path, edition: str = "magi_1") -> List[Dict[str, Any]]:
    """Collect active, non-stale, non-blocked seats for MAGI_0 or MAGI_1.

    Never exposes private ``token_sha256`` fields and never mutates disk.

    Args:
        room_root: Canonical room root directory.
        edition: Resolved room edition ('magi_0' or 'magi_1').

    Returns:
        List[Dict[str, Any]]: Sorted list of active seat summary dictionaries.
    """
    config = load_room_config(room_root)
    raw_idle = config.get("idle_timeout_minutes", DEFAULT_IDLE_TIMEOUT_MINUTES)
    try:
        idle_limit = max(1, int(raw_idle))
    except (TypeError, ValueError):
        idle_limit = DEFAULT_IDLE_TIMEOUT_MINUTES
    blocked = load_blocked_handles(room_root) if edition == "magi_1" else set()

    active_seats: List[Dict[str, Any]] = []
    for seat_id, seat_dir in _iter_seat_dirs(room_root, edition):
        presence = read_json_safe(seat_dir / "presence.json", room_root)
        if not isinstance(presence, dict):
            continue
        if presence.get("status") != "active" or is_seat_stale(presence, idle_limit):
            continue
        handle = str(presence.get("handle", "")).strip().lower()
        prefix = seat_prefix_of(seat_id)
        if blocked and (handle in blocked or prefix in blocked or seat_id.lower() in blocked):
            continue
        active_seats.append(
            {
                "seat": seat_id,
                "cli": str(presence.get("cli", "unknown")),
                "host": str(presence.get("host", "unknown")),
                "last_seen": str(
                    presence.get("last_seen") or presence.get("joined_at") or ""
                ),
            }
        )
    return active_seats


def collect_active_claims(room_root: Path, edition: str = "magi_1") -> List[Dict[str, Any]]:
    """Collect all non-expired claims owned by active, non-stale seats.

    Args:
        room_root: Canonical room root directory.
        edition: Resolved room edition ('magi_0' or 'magi_1').

    Returns:
        List[Dict[str, Any]]: List of active claim records (path, seat, chunk, expires_at).
    """
    now = utc_now()
    active_ids = {s["seat"] for s in collect_active_seats(room_root, edition)}
    active_claims: List[Dict[str, Any]] = []

    for seat_id, seat_dir in _iter_seat_dirs(room_root, edition):
        if seat_id not in active_ids:
            continue
        claims_data = read_json_safe(seat_dir / "claims.json", room_root)
        if not isinstance(claims_data, dict):
            continue
        raw_claims = claims_data.get("claims")
        if not isinstance(raw_claims, list):
            continue
        for item in raw_claims:
            if not isinstance(item, dict):
                continue
            expires_raw = str(item.get("expires_at", ""))
            expires_dt = parse_iso(expires_raw)
            if expires_dt and expires_dt > now:
                active_claims.append(
                    {
                        "path": str(item.get("path", "")),
                        "seat": seat_id,
                        "chunk": str(item.get("chunk", "")),
                        "expires_at": expires_raw,
                    }
                )
    return active_claims


def collect_active_resources(
    room_root: Path, edition: str = "magi_1", prefix: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Collect all non-expired non-file resource reservations across active seats.

    Reads ``resources.json`` per seat directory without mutating disk, filtering
    out expired TTL leases and optionally filtering by case-insensitive key prefix.

    Args:
        room_root: Canonical room root directory.
        edition: Resolved room edition ('magi_0' or 'magi_1').
        prefix: Optional lowercase prefix filter applied to resource ``key``.

    Returns:
        List[Dict[str, Any]]: Sorted list of active resource reservation dicts.
    """
    # Snapshot current UTC timestamp and active seat set before scanning seats.
    now = utc_now()
    active_ids = {s["seat"] for s in collect_active_seats(room_root, edition)}
    # Normalize optional prefix filter to lowercase for case-insensitive matching.
    norm_prefix = prefix.strip().lower() if isinstance(prefix, str) and prefix.strip() else None
    active_resources: List[Dict[str, Any]] = []

    # Iterate over edition-appropriate seat directories strictly read-only.
    for seat_id, seat_dir in _iter_seat_dirs(room_root, edition):
        # Skip stale or released seats so expired owners never block queries.
        if seat_id not in active_ids:
            continue
        # Safely read per-seat resources.json with symlink and size guards.
        res_data = read_json_safe(seat_dir / "resources.json", room_root)
        if not isinstance(res_data, dict):
            continue
        raw_resources = res_data.get("resources")
        if not isinstance(raw_resources, list):
            continue
        # Filter each reservation for valid dict shape, unexpired TTL, and prefix.
        for item in raw_resources:
            if not isinstance(item, dict):
                continue
            expires_raw = str(item.get("expires_at", ""))
            expires_dt = parse_iso(expires_raw)
            # Exclude expired or unparseable TTL leases from active listings.
            if not (expires_dt and expires_dt > now):
                continue
            key = str(item.get("key", "")).strip()
            if norm_prefix is not None and not key.lower().startswith(norm_prefix):
                continue
            # Append sanitized resource metadata for deterministic sorting.
            active_resources.append(
                {
                    "key": key,
                    "seat": seat_id,
                    "note": str(item.get("note", "")),
                    "reserved_at": str(item.get("reserved_at", "")),
                    "expires_at": expires_raw,
                }
            )
    # Sort deterministically by lowercase resource key and owning seat ID.
    active_resources.sort(key=lambda r: (r["key"].lower(), r["seat"]))
    return active_resources


def collect_sequences(room_root: Path) -> List[Dict[str, Any]]:
    """Read current monotonic sequence counters from ``comms/sequences/*.json``.

    Skips dot-prefixed lockfiles, non-JSON files, and symlinks without mutating disk.

    Args:
        room_root: Canonical room root directory.

    Returns:
        List[Dict[str, Any]]: Sorted list of sequence namespace records.
    """
    # Verify comms/sequences directory exists and has no symlinks in its chain.
    seq_dir = room_root / "comms" / "sequences"
    try:
        safe_seq_dir = assert_no_symlink_in_chain(seq_dir, room_root)
    except ValueError:
        return []
    if not safe_seq_dir.exists() or not safe_seq_dir.is_dir():
        return []

    # Collect valid sequence counter JSON files in deterministic filename order.
    items: List[Dict[str, Any]] = []
    for entry in sorted(safe_seq_dir.iterdir(), key=lambda p: p.name):
        # Ignore hidden lockfiles, non-JSON files, and any symlink entries.
        if entry.name.startswith(".") or entry.suffix != ".json" or entry.is_symlink():
            continue
        data = read_json_safe(entry, room_root)
        if not isinstance(data, dict) or not isinstance(data.get("value"), int):
            continue
        # Clamp display width to [0, MAX_SEQUENCE_WIDTH] to prevent huge zero-pads.
        ns = str(data.get("namespace") or entry.stem)
        val = int(data["value"])
        raw_width = data.get("width", 0)
        try:
            width = max(0, min(MAX_SEQUENCE_WIDTH, int(raw_width)))
        except (TypeError, ValueError):
            width = 0
        # Format both current and next sequence numbers using the clamped width.
        fmt_cur = str(val).zfill(width) if width > 0 else str(val)
        fmt_next = str(val + 1).zfill(width) if width > 0 else str(val + 1)
        items.append(
            {
                "namespace": ns,
                "value": val,
                "next_value": val + 1,
                "formatted": fmt_cur,
                "next_formatted": fmt_next,
                "width": width,
                "updated_at": str(data.get("updated_at", "")),
                "last_seat": str(data.get("last_seat", "")),
            }
        )
    return items


def _run_git_readonly(
    args: List[str], cwd: Path, timeout_seconds: int
) -> Tuple[int, str, str]:
    """Execute a strictly read-only git subcommand without shell execution.

    Args:
        args: Explicit git argument list.
        cwd: Working directory inside the validated room root.
        timeout_seconds: Bounded execution timeout in seconds.

    Returns:
        Tuple[int, str, str]: (returncode, stdout, stderr).
    """
    # Run git with shell=False and explicit argument list to block command injection.
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _read_resource_state_readonly(
    room_root: Path, timeout_seconds: int
) -> Tuple[Optional[Path], Dict[str, Any]]:
    """Read active resource leases and sequence watermarks without mutating disk.

    Searches contained room paths (``board/resources.json``, ``comms/resources.json``)
    first, then falls back to ``<git-common-dir>/magi_resources.json`` if the room
    resides inside a git repository. Never creates files or follows symlinks.

    Args:
        room_root: Canonical MAGI_1 room root directory.
        timeout_seconds: Bounded subprocess timeout for git common-dir lookup.

    Returns:
        Tuple[Optional[Path], Dict[str, Any]]: (state_path, parsed_state_dict).
    """
    # Step 1: Prefer room-contained resource files checked via symlink-safe reader.
    # Checking board/ and comms/ inside room_root keeps standalone MAGI_1 rooms self-contained.
    for rel_candidate in (Path("board") / "resources.json", Path("comms") / "resources.json"):
        candidate = room_root / rel_candidate
        loaded = read_json_safe(candidate, room_root)
        if isinstance(loaded, dict):
            return candidate, loaded

    # Step 2: Fallback to shared <git-common-dir>/magi_resources.json (read-only).
    # All local git worktrees share a single common git directory on disk.
    rc, out, _ = _run_git_readonly(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=room_root,
        timeout_seconds=timeout_seconds,
    )
    # Fallback for older Git builds that do not support --path-format=absolute.
    if rc != 0 or not out.strip():
        rc, out, _ = _run_git_readonly(
            ["rev-parse", "--git-common-dir"],
            cwd=room_root,
            timeout_seconds=timeout_seconds,
        )
    if rc == 0 and out.strip():
        # Resolve relative git-common-dir paths against room_root safely.
        common_dir = Path(out.strip())
        if not common_dir.is_absolute():
            common_dir = (room_root / common_dir).resolve()
        else:
            common_dir = common_dir.resolve()
        # Reject symlinked common dir or resource file and cap read size.
        state_file = common_dir / "magi_resources.json"
        if not common_dir.is_symlink() and not state_file.is_symlink() and state_file.is_file():
            try:
                # Enforce the 2 MiB OOM guard before reading the JSON payload.
                if state_file.stat().st_size <= MAX_READ_BYTES:
                    loaded = json.loads(state_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        return state_file, loaded
            except (OSError, json.JSONDecodeError):
                # Corrupt or unreadable state degrades safely to empty defaults.
                pass
        return state_file, {"schema": 1, "leases": {}, "sequences": {}}

    # Return an empty structure when no resource state file exists yet.
    return None, {"schema": 1, "leases": {}, "sequences": {}}


def _validate_safe_rel_subdir(raw_dir: Any, field_name: str) -> str:
    """Validate an optional repo-relative directory name for conflict checks.

    Args:
        raw_dir: Caller-supplied directory string.
        field_name: Parameter name used in validation errors.

    Returns:
        str: Clean POSIX-style relative directory path.

    Raises:
        ValueError: If the directory is absolute, contains traversal, or is invalid.
    """
    # Reject non-strings and null bytes before path normalization.
    if not isinstance(raw_dir, str) or "\x00" in raw_dir:
        raise ValueError(f"Invalid {field_name}: must be a string without null bytes.")
    cleaned = raw_dir.replace("\\", "/").strip().strip("/")
    if not cleaned or cleaned.startswith("/") or cleaned.startswith("-") or WINDOWS_DRIVE_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name}: must be a safe relative directory path.")
    parts = Path(cleaned).parts
    if not parts or ".." in parts:
        raise ValueError(f"Invalid {field_name}: parent traversal ('..') is forbidden.")
    return "/".join(parts)


def _check_worktree_conflicts_readonly(
    room_root: Path,
    active_leases: Dict[str, Any],
    base: str,
    migration_dir: Optional[str],
    adr_dir: Optional[str],
    timeout_seconds: int,
) -> Dict[str, Any]:
    """Run a read-only cross-worktree conflict scan bounded to room_root's git repo.

    Args:
        room_root: Canonical MAGI_1 room root directory.
        active_leases: Currently active (non-expired) logical resource leases.
        base: Validated base git ref (e.g., ``origin/main``).
        migration_dir: Optional relative migrations directory to check.
        adr_dir: Optional relative ADR directory to check.
        timeout_seconds: Subprocess timeout in seconds.

    Returns:
        Dict[str, Any]: Structured ``{ok, base, conflicts, checked_worktrees}`` result.
    """
    # List git worktrees using machine-readable porcelain format.
    rc, wt_out, wt_err = _run_git_readonly(
        ["worktree", "list", "--porcelain"], cwd=room_root, timeout_seconds=timeout_seconds
    )
    if rc != 0:
        return {
            "ok": False,
            "base": base,
            "error": f"Unable to inspect git worktrees: {wt_err.strip()}",
            "conflicts": [],
            "checked_worktrees": [],
        }

    # Resolve fallback base ref if default origin/main is absent locally.
    effective_base = base
    rc_base, _, _ = _run_git_readonly(
        ["rev-parse", "--verify", "--quiet", effective_base],
        cwd=room_root,
        timeout_seconds=timeout_seconds,
    )
    if rc_base != 0 and base == "origin/main":
        for fallback in ("main", "master"):
            rc_fb, _, _ = _run_git_readonly(
                ["rev-parse", "--verify", "--quiet", fallback],
                cwd=room_root,
                timeout_seconds=timeout_seconds,
            )
            if rc_fb == 0:
                effective_base = fallback
                break

    # Parse porcelain worktree records into (path, branch) dicts.
    # Each worktree stanza is separated by a blank line in git porcelain output.
    worktrees: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for raw_line in wt_out.splitlines():
        line = raw_line.strip()
        if not line:
            if current.get("path"):
                worktrees.append(current)
            current = {}
            continue
        # Extract worktree filesystem path, checked-out branch, or detached state.
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            bref = line[len("branch "):].strip()
            current["branch"] = bref[len("refs/heads/"):] if bref.startswith("refs/heads/") else bref
        elif line == "detached":
            current["branch"] = "DETACHED"
    # Flush the final stanza if the output did not end with a blank line.
    if current.get("path"):
        worktrees.append(current)

    # Accumulators for cross-worktree numeric prefix and shared-file checks.
    mig_prefixes: Dict[int, List[Dict[str, str]]] = {}
    adr_prefixes: Dict[int, List[Dict[str, str]]] = {}
    conflicts: List[Dict[str, Any]] = []
    checked_worktrees: List[Dict[str, Any]] = []

    # Inspect committed and uncommitted file changes in each live worktree.
    for wt in worktrees:
        wt_path = Path(wt["path"])
        branch = wt.get("branch", "HEAD")
        # Skip pruned or missing worktree directories gracefully.
        if not wt_path.exists() or not wt_path.is_dir():
            continue

        added: Set[str] = set()
        modified: Set[str] = set()
        # Collect committed branch additions and modifications vs effective_base.
        rc_d, diff_out, _ = _run_git_readonly(
            ["diff", "--name-status", f"{effective_base}...HEAD"],
            cwd=wt_path,
            timeout_seconds=timeout_seconds,
        )
        if rc_d == 0:
            for dline in diff_out.splitlines():
                parts = dline.split("\t")
                if len(parts) >= 2:
                    st_code = parts[0].strip()
                    rel = parts[-1].replace("\\", "/").strip()
                    if st_code.startswith("A"):
                        added.add(rel)
                    elif st_code.startswith(("M", "R", "T")):
                        modified.add(rel)

        # Also inspect uncommitted staged, unstaged, and untracked files.
        rc_s, st_out, _ = _run_git_readonly(
            ["status", "--porcelain", "--untracked-files=all"],
            cwd=wt_path,
            timeout_seconds=timeout_seconds,
        )
        if rc_s == 0:
            for sline in st_out.splitlines():
                if len(sline) < 4:
                    continue
                code = sline[:2]
                rel = sline[3:].strip()
                # Normalize renamed paths ("old -> new") to their target path.
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip()
                rel = rel.strip('"').replace("\\", "/")
                if code == "??" or "A" in code:
                    added.add(rel)
                elif "M" in code or "R" in code:
                    modified.add(rel)

        # Record summary metadata for each inspected worktree.
        checked_worktrees.append(
            {
                "path": str(wt_path),
                "branch": branch,
                "added_count": len(added),
                "modified_count": len(modified),
            }
        )

        # Collect numeric prefixes for added migration and ADR files.
        for dir_filter, bucket in ((migration_dir, mig_prefixes), (adr_dir, adr_prefixes)):
            if not dir_filter:
                continue
            prefix_slash = dir_filter + "/"
            for rel_file in sorted(added):
                if rel_file.startswith(prefix_slash):
                    fname = Path(rel_file).name
                    # Match plain numeric prefixes (0001_) or Flyway-style (V0001__).
                    m = re.match(r"^(?:[Vv])?(\d+)", fname)
                    if m:
                        bucket.setdefault(int(m.group(1)), []).append(
                            {
                                "worktree": str(wt_path),
                                "branch": branch,
                                "file": rel_file,
                                "prefix": m.group(1),
                            }
                        )

        # Flag unreserved edits to shared lockfiles or schema files.
        for rel_file in sorted(added | modified):
            bname = Path(rel_file).name.lower()
            res_kind = (
                "lockfile"
                if bname in SHARED_LOCKFILES
                else ("schema" if bname in SHARED_SCHEMA_FILES else None)
            )
            if res_kind:
                # Accept either basename or repo-relative path leases.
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
                        }
                    )

    # Emit duplicate prefix conflicts for migrations and ADRs.
    # Collisions occur when >=2 worktrees or distinct files claim the same number.
    for kind_name, dir_label, bucket in (
        ("duplicate_migration_prefix", migration_dir, mig_prefixes),
        ("duplicate_adr_prefix", adr_dir, adr_prefixes),
    ):
        for num, entries in sorted(bucket.items()):
            if len({e["worktree"] for e in entries}) >= 2 or len({(e["worktree"], e["file"]) for e in entries}) >= 2:
                conflicts.append(
                    {
                        "kind": kind_name,
                        "number": num,
                        "prefix": entries[0]["prefix"],
                        "directory": dir_label,
                        "entries": entries,
                    }
                )

    # Return structured read-only conflict check report.
    return {
        "ok": len(conflicts) == 0,
        "base": effective_base,
        "conflicts": conflicts,
        "checked_worktrees": checked_worktrees,
    }


# ------------------------------------------------------------------------------
# Contained Subprocess Execution Helpers
# ------------------------------------------------------------------------------
def resolve_contained_script(root_dir: Path, script_name: str) -> Path:
    """Resolve a whitelisted MAGI script strictly inside root_dir.

    Args:
        root_dir: Validated canonical room root directory.
        script_name: Basename of the script (e.g., 'magi.py').

    Returns:
        Path: Resolved script path guaranteed to reside inside root_dir.

    Raises:
        ValueError: If the script name escapes root_dir, is a symlink, or is missing.
    """
    # Only allow simple basenames without directory separators or parent hops.
    if "/" in script_name or "\\" in script_name or script_name in ("", ".", ".."):
        raise ValueError(f"Invalid script name: {script_name!r}")

    candidate = root_dir / script_name
    if candidate.is_symlink():
        raise ValueError(f"Refusing symlinked script: {script_name}")

    resolved_root = validate_root_dir(root_dir)
    resolved_script = candidate.resolve()

    # Enforce strict path containment inside the canonical root directory.
    try:
        resolved_script.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"Script path escapes MAGI root: {script_name}") from exc

    if not resolved_script.is_file():
        raise ValueError(f"Required MAGI script not found: {script_name}")
    return resolved_script


def run_contained_script(
    root_dir: Path,
    script_name: str,
    args: List[str],
    timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> Tuple[int, str, str]:
    """Execute a contained MAGI Python script safely without a shell.

    Args:
        root_dir: Validated canonical room root directory.
        script_name: Whitelisted script filename inside root_dir.
        args: Explicit list of CLI arguments to pass to the script.
        timeout_seconds: Maximum execution time in seconds.

    Returns:
        Tuple[int, str, str]: (returncode, stdout, stderr).
    """
    resolved_root = validate_root_dir(root_dir)
    script_path = resolve_contained_script(resolved_root, script_name)

    # Always disable bytecode writes (-B) and avoid shell interpretation.
    cmd = [sys.executable, "-B", str(script_path), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(resolved_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _parse_json_or_raw(text: str) -> Any:
    """Parse JSON output when possible, falling back to raw text.

    Args:
        text: Captured stdout string.

    Returns:
        Any: Parsed JSON value or the original string.
    """
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


# ------------------------------------------------------------------------------
# MCP Resource & Tool Specifications
# ------------------------------------------------------------------------------
def _readonly_annotations(title: str) -> Dict[str, Any]:
    """Build standard MCP ToolAnnotations marking a tool strictly read-only.

    Args:
        title: Human-readable display title for the tool.

    Returns:
        Dict[str, Any]: MCP ToolAnnotations dictionary.
    """
    return {
        "title": title,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


def _stop_refusal_payload() -> Dict[str, Any]:
    """Build the fail-closed error payload returned when comms/STOP is active.

    Returns:
        Dict[str, Any]: Structured STOP_ACTIVE refusal dictionary.
    """
    return {
        "ok": False,
        "error": "STOP_ACTIVE",
        "stopped": True,
        "message": (
            "STOP ACTIVE: comms/STOP exists. All operational room tool calls are "
            "paused fail-closed until STOP is cleared."
        ),
    }


def build_resource_specs() -> List[Dict[str, Any]]:
    """Return the deterministic MCP ``resources/list`` specification.

    Exposes 6 strictly read-only ``pact://`` URIs with explicit MIME types and
    assistant audience priority annotations.

    Returns:
        List[Dict[str, Any]]: Ordered list of 6 MCP Resource descriptors.
    """
    return [
        # Resource 1: Pillar 5 master handoff markdown document.
        {
            "uri": "pact://handoff",
            "name": "MASTER_HANDOFF.md",
            "description": "Room master handoff document (Pillar 5 concise summary).",
            "mimeType": "text/markdown",
            "annotations": {"audience": ["assistant"], "priority": 1.0},
        },
        # Resource 2: Live non-stale seat roster for the resolved edition.
        {
            "uri": "pact://seats",
            "name": "Active Seats",
            "description": "Active non-stale seats in the MAGI room.",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.9},
        },
        # Resource 3: Active non-expired file and folder claims.
        {
            "uri": "pact://claims",
            "name": "Active Claims",
            "description": "Active non-expired file and folder claims across seats.",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.9},
        },
        # Resource 4: Active non-file resource reservations across seats.
        {
            "uri": "pact://resources",
            "name": "Active Resource Leases",
            "description": "Active non-file resource reservations across seats.",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.8},
        },
        # Resource 5: Current atomic monotonic sequence counters.
        {
            "uri": "pact://sequences",
            "name": "Sequence Counters",
            "description": "Current atomic monotonic sequence counters (comms/sequences).",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.8},
        },
        # Resource 6: Executable DDD bounded-context manifest if present.
        {
            "uri": "pact://ddd/contexts",
            "name": "DDD Bounded Contexts",
            "description": "Executable DDD bounded-context manifest (ddd_contexts.json).",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.7},
        },
    ]


def build_tool_specs() -> List[Dict[str, Any]]:
    """Return the deterministic MCP ``tools/list`` specification for all 11 safe tools.

    Every tool is strictly read-only, rejects unknown arguments via
    ``additionalProperties: false``, and carries complete MCP ``ToolAnnotations``.

    Returns:
        List[Dict[str, Any]]: Ordered list of 11 MCP Tool definitions.
    """
    return [
        # Tool 1: Consolidated room health, edition, mode, seats, claims, and STOP.
        {
            "name": "magi_status",
            "description": (
                "Return a consolidated read-only snapshot of MAGI edition, mode, "
                "doctor health, active seats, active claims, and comms/STOP state."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Room Status"),
        },
        # Tool 2: Active seat roster without exposing private session hashes.
        {
            "name": "magi_who",
            "description": "List all active seats in the MAGI room (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Who (Seats)"),
        },
        # Tool 3: Active non-expired file and folder claims across all live seats.
        {
            "name": "magi_claims",
            "description": "List all active file and folder claims across seats (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Active Claims"),
        },
        # Tool 4: Single-path claim ownership check with candidate-lane guidance.
        {
            "name": "magi_check_claim",
            "description": (
                "Check whether a room-relative file path is free or claimed by an active "
                "seat, returning the owning seat and zero-overwrite candidate-lane hint."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Relative file path inside the MAGI room "
                            "(e.g. 'workspace/app.py'). Absolute paths and '..' "
                            "traversal are rejected."
                        ),
                    }
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Check Claim"),
        },
        # Tool 5: Non-mutating inbox peek for an optional validated seat ID.
        {
            "name": "magi_inbox_peek",
            "description": "Peek at inbox messages without acknowledging or mutating cursors (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "seat": {
                        "type": "string",
                        "description": "Optional seat ID (e.g., alice-1) to inspect.",
                        "pattern": SEAT_ID_RE.pattern,
                    }
                },
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Inbox Peek"),
        },
        # Tool 6: Edition-aware static verification gate (--skip-tests).
        {
            "name": "magi_check_static",
            "description": (
                "Run the room static verification gate (check_magi1.py or check_magi0.py "
                "with --skip-tests) without executing tests."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Static Gate"),
        },
        # Tool 7: Active non-file resource leases, sequence watermarks & optional conflict scan.
        {
            "name": "magi_resources",
            "description": (
                "Read active non-file resource reservations (per-seat resources.json "
                "and shared logical leases), monotonic sequence watermarks, with "
                "optional key prefix filtering and read-only cross-worktree conflict detection."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prefix": {
                        "type": "string",
                        "description": "Optional case-insensitive resource key prefix filter (e.g. 'port:').",
                    },
                    "check_conflicts": {
                        "type": "boolean",
                        "description": (
                            "Optional. When true, also run a read-only cross-worktree "
                            "conflict scan for duplicate migration/ADR prefixes and "
                            "unreserved shared lockfile/schema edits."
                        ),
                    },
                    "base": {
                        "type": "string",
                        "description": "Optional git base ref for conflict scan (default: 'origin/main').",
                    },
                    "migration_dir": {
                        "type": "string",
                        "description": "Optional repo-relative migrations directory to scan.",
                    },
                    "adr_dir": {
                        "type": "string",
                        "description": "Optional repo-relative ADR directory to scan.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Resources & Sequences"),
        },
        # Tool 8: Current monotonic sequence counters from comms/sequences/*.json.
        {
            "name": "magi_seq_list",
            "description": (
                "List current atomic monotonic sequence counters from comms/sequences/*.json "
                "without allocating or mutating state (read-only)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Sequence List"),
        },
        # Tool 9: Executable DDD bounded-context AST guard (ddd_guard.py).
        {
            "name": "magi_check_ddd",
            "description": (
                "Run the executable DDD bounded-context AST guard (ddd_guard.py) on the "
                "room root and return structured boundary violations or no_manifest status."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI DDD Boundary Check"),
        },
        # Tool 10: fsmcp bounded read-only directory listing (max 200 entries).
        {
            "name": "magi_fs_list",
            "description": (
                "Bounded read-only filesystem listing inside the confined room root. "
                "Rejects '..' traversal, symlinks, and private dirs; caps max_entries at 200."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional relative directory subpath (default '.').",
                    },
                    "max_entries": {
                        "type": "integer",
                        "description": "Maximum entries to return (1..200, default 100).",
                        "minimum": 1,
                        "maximum": HARD_FS_LIST_MAX_ENTRIES,
                    },
                },
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Bounded FS List"),
        },
        # Tool 11: fsmcp bounded read-only UTF-8 file reader (max 65536 bytes).
        {
            "name": "magi_fs_read",
            "description": (
                "Bounded read-only UTF-8 text file reader inside the confined room root. "
                "Rejects symlinks, traversal, binary/invalid UTF-8; caps max_bytes at 65536."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Required relative file path inside the confined room root.",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Optional 1-based inclusive start line.",
                        "minimum": 1,
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Optional 1-based inclusive end line.",
                        "minimum": 1,
                    },
                    "max_bytes": {
                        "type": "integer",
                        "description": "Optional UTF-8 byte cap (1..65536, default 32768).",
                        "minimum": 1,
                        "maximum": HARD_FS_READ_MAX_BYTES,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Bounded FS Read"),
        },
    ]


# ------------------------------------------------------------------------------
# MCP Server Class
# ------------------------------------------------------------------------------
class MagiMcpServer:
    """Canonical zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0/MAGI_1."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
        edition: str = "auto",
    ) -> None:
        """Initialize the MCP server bound to a validated MAGI room root.

        Args:
            root_dir: Optional path to the MAGI room directory (defaults to script dir).
            timeout_seconds: Subprocess timeout in seconds for each tool invocation.
            edition: Edition selector ('auto', 'magi_0', or 'magi_1').
        """
        self.root_dir: Path = validate_root_dir(
            root_dir if root_dir is not None else DEFAULT_ROOT_DIR
        )
        self.edition: str = detect_edition(self.root_dir, edition)
        self.timeout_seconds: int = timeout_seconds
        self.tools: List[Dict[str, Any]] = build_tool_specs()
        self.resources: List[Dict[str, Any]] = build_resource_specs()
        self._resource_by_uri: Dict[str, Dict[str, Any]] = {
            res["uri"]: res for res in self.resources
        }
        self._tool_names: Set[str] = {tool["name"] for tool in self.tools}
        # Accept legacy magi_room_status alias during tools/call dispatch.
        self._accepted_tool_names: Set[str] = self._tool_names | {"magi_room_status"}

    # --------------------------------------------------------------------------
    # MCP Resource Reader (resources/read)
    # --------------------------------------------------------------------------
    def read_resource(self, uri: str) -> Dict[str, Any]:
        """Read one of the 6 advertised ``pact://`` MCP resources safely.

        Never follows symlinks and never mutates room state on disk.

        Args:
            uri: Resource URI from ``resources/list``.

        Returns:
            Dict[str, Any]: MCP ``ReadResourceResult`` dictionary with ``contents``.
        """
        spec = self._resource_by_uri[uri]
        mime_type = spec["mimeType"]

        # Dispatch each pact:// URI to its corresponding read-only room reader.
        if uri == "pact://handoff":
            # Read MASTER_HANDOFF.md safely, defaulting to empty string if absent.
            handoff_text = read_text_safe(self.root_dir / "MASTER_HANDOFF.md", self.root_dir)
            text = handoff_text if handoff_text is not None else ""
        elif uri == "pact://seats":
            # Serialize active non-stale seats for the resolved edition.
            text = json.dumps(
                collect_active_seats(self.root_dir, self.edition), indent=2, sort_keys=True
            )
        elif uri == "pact://claims":
            # Serialize active non-expired file/folder claims across seats.
            text = json.dumps(
                collect_active_claims(self.root_dir, self.edition), indent=2, sort_keys=True
            )
        elif uri == "pact://resources":
            # Serialize active non-file resource reservations across seats.
            text = json.dumps(
                collect_active_resources(self.root_dir, self.edition), indent=2, sort_keys=True
            )
        elif uri == "pact://sequences":
            # Serialize current monotonic sequence counters from comms/sequences/.
            text = json.dumps(collect_sequences(self.root_dir), indent=2, sort_keys=True)
        elif uri == "pact://ddd/contexts":
            # Return ddd_contexts.json if configured, else explicit no_manifest JSON.
            manifest_data = read_json_safe(self.root_dir / "ddd_contexts.json", self.root_dir)
            if isinstance(manifest_data, dict):
                text = json.dumps(manifest_data, indent=2, sort_keys=True)
            else:
                text = json.dumps(
                    {"status": "no_manifest", "contexts": {}}, indent=2, sort_keys=True
                )
        else:
            raise ValueError(f"Unknown resource URI: {uri!r}")

        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": mime_type,
                    "text": text,
                }
            ]
        }

    # --------------------------------------------------------------------------
    # Individual Read-Only Tool Implementations
    # --------------------------------------------------------------------------
    def _has_local_script(self, script_name: str) -> bool:
        """Return True if script_name is a non-symlink file inside self.root_dir."""
        candidate = self.root_dir / script_name
        return candidate.is_file() and not candidate.is_symlink()

    def _tool_magi_who(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """List active seats via magi.py (MAGI_1) or pure-Python reader (MAGI_0/minimal)."""
        if arguments:
            return {"error": "magi_who accepts no arguments."}, True
        if self.edition == "magi_1" and self._has_local_script("magi.py"):
            rc, stdout, stderr = run_contained_script(
                self.root_dir, "magi.py", ["who", "--json"], self.timeout_seconds
            )
            payload: Dict[str, Any] = {
                "ok": rc == 0,
                "edition": self.edition,
                "returncode": rc,
                "seats": _parse_json_or_raw(stdout),
            }
            if stderr:
                payload["stderr"] = stderr
            return payload, rc != 0

        seats = collect_active_seats(self.root_dir, self.edition)
        return {"ok": True, "edition": self.edition, "returncode": 0, "seats": seats}, False

    def _tool_magi_claims(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """List active claims via magi.py (MAGI_1) or pure-Python reader (MAGI_0/minimal)."""
        if arguments:
            return {"error": "magi_claims accepts no arguments."}, True
        if self.edition == "magi_1" and self._has_local_script("magi.py"):
            rc, stdout, stderr = run_contained_script(
                self.root_dir, "magi.py", ["claims", "--json"], self.timeout_seconds
            )
            payload: Dict[str, Any] = {
                "ok": rc == 0,
                "edition": self.edition,
                "returncode": rc,
                "claims": _parse_json_or_raw(stdout),
            }
            if stderr:
                payload["stderr"] = stderr
            return payload, rc != 0

        claims = collect_active_claims(self.root_dir, self.edition)
        return {"ok": True, "edition": self.edition, "returncode": 0, "claims": claims}, False

    def _tool_magi_check_claim(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Check whether a room-relative path is free or claimed by an active seat."""
        unknown_keys = set(arguments.keys()) - {"path"}
        if unknown_keys:
            return {"error": f"Unexpected arguments: {sorted(unknown_keys)}"}, True
        if "path" not in arguments:
            return {"error": "Missing required argument 'path'."}, True

        raw_path = arguments["path"]
        try:
            norm_path = normalize_rel_path(raw_path, self.root_dir)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}, True

        claims = collect_active_claims(self.root_dir, self.edition)
        for claim in claims:
            if paths_overlap(norm_path, claim["path"]):
                chunk = claim["chunk"] or "<chunk>"
                owner = claim["seat"]
                return (
                    {
                        "ok": True,
                        "edition": self.edition,
                        "path": norm_path,
                        "status": "claimed",
                        "owner_seat": owner,
                        "chunk": claim["chunk"],
                        "claimed_path": claim["path"],
                        "expires_at": claim["expires_at"],
                        "hint": (
                            f"Path is claimed by {owner}. Use the zero-overwrite "
                            f"candidate lane: python3 magi.py candidate {chunk} {norm_path}"
                        ),
                    },
                    False,
                )

        return (
            {
                "ok": True,
                "edition": self.edition,
                "path": norm_path,
                "status": "free",
                "owner_seat": None,
                "hint": (
                    f"Path is free. Create a plan in plans/ then run: "
                    f"python3 magi.py claim <chunk> {norm_path}"
                ),
            },
            False,
        )

    def _tool_magi_inbox_peek(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Run ``magi.py inbox --peek [--seat <seat>]`` safely without mutating state."""
        unknown_keys = set(arguments.keys()) - {"seat"}
        if unknown_keys:
            return {"error": f"Unexpected arguments: {sorted(unknown_keys)}"}, True

        cli_args: List[str] = ["inbox", "--peek"]
        seat = arguments.get("seat")
        if seat is not None:
            if not isinstance(seat, str) or not SEAT_ID_RE.match(seat):
                return {
                    "error": "Invalid seat ID: must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$."
                }, True
            cli_args.extend(["--seat", seat])

        if not self._has_local_script("magi.py"):
            return {
                "ok": True,
                "edition": self.edition,
                "returncode": 0,
                "seat": seat,
                "output": "",
            }, False

        rc, stdout, stderr = run_contained_script(
            self.root_dir, "magi.py", cli_args, self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
            "edition": self.edition,
            "returncode": rc,
            "seat": seat,
            "output": stdout,
        }
        if stderr:
            payload["stderr"] = stderr
        return payload, rc != 0

    def _tool_magi_check_static(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Run the edition's static verification gate (--skip-tests)."""
        if arguments:
            return {"error": "magi_check_static accepts no arguments."}, True
        gate_script = "check_magi0.py" if self.edition == "magi_0" else "check_magi1.py"
        rc, stdout, stderr = run_contained_script(
            self.root_dir, gate_script, ["--skip-tests"], self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
            "edition": self.edition,
            "script": gate_script,
            "returncode": rc,
            "output": stdout,
        }
        if stderr:
            payload["stderr"] = stderr
        return payload, rc != 0

    def _tool_magi_resources(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Read per-seat resource leases, shared leases/sequences, and optional conflicts."""
        # Step 1: Reject any unexpected argument keys (strict schema enforcement).
        allowed_keys = {"prefix", "check_conflicts", "base", "migration_dir", "adr_dir"}
        unknown_keys = set(arguments.keys()) - allowed_keys
        if unknown_keys:
            return {"ok": False, "error": f"Unexpected arguments: {sorted(unknown_keys)}"}, True

        # Step 2: Validate optional prefix and conflict-check parameters before any I/O.
        # Prefix must be a bounded string without null bytes to prevent abuse.
        prefix = arguments.get("prefix")
        if prefix is not None:
            if not isinstance(prefix, str) or "\x00" in prefix or len(prefix) > 64:
                return {"ok": False, "error": "Invalid prefix: must be a string <= 64 chars."}, True

        # Ensure check_conflicts is strictly boolean (never truthy string coercion).
        check_conflicts = arguments.get("check_conflicts", False)
        if not isinstance(check_conflicts, bool):
            return {"ok": False, "error": "check_conflicts must be a boolean."}, True

        # Reject git refs with leading dashes, traversal, null bytes, or unsafe chars.
        raw_base = arguments.get("base", "origin/main")
        if (
            not isinstance(raw_base, str)
            or not raw_base
            or raw_base.startswith("-")
            or ".." in raw_base
            or "\x00" in raw_base
            or not GIT_REF_RE.match(raw_base)
        ):
            return {"ok": False, "error": f"Invalid git base ref: {raw_base!r}"}, True

        # Validate optional migration_dir and adr_dir as safe repo-relative subdirs.
        try:
            mig_dir = (
                _validate_safe_rel_subdir(arguments["migration_dir"], "migration_dir")
                if arguments.get("migration_dir") is not None
                else None
            )
            adr_dir = (
                _validate_safe_rel_subdir(arguments["adr_dir"], "adr_dir")
                if arguments.get("adr_dir") is not None
                else None
            )
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}, True

        # Step 3: Collect per-seat active resource reservations (filtered by optional prefix).
        seat_resources = collect_active_resources(self.root_dir, self.edition, prefix=prefix)

        # Step 4: Read shared resource state strictly read-only and filter expired leases.
        # No lockfile or state file is created or modified during MCP reads.
        state_path, raw_state = _read_resource_state_readonly(
            self.root_dir, self.timeout_seconds
        )
        now_epoch = utc_now().timestamp()
        norm_prefix = prefix.strip().lower() if isinstance(prefix, str) and prefix.strip() else None
        active_leases: Dict[str, Any] = {}
        raw_leases = raw_state.get("leases")
        if isinstance(raw_leases, dict):
            # Include only non-expired leases with a computed expires_in countdown.
            for key, rec in sorted(raw_leases.items()):
                if not isinstance(rec, dict):
                    continue
                # Apply the same optional prefix filter to shared logical leases.
                if norm_prefix is not None and not str(key).strip().lower().startswith(norm_prefix):
                    continue
                try:
                    exp = float(rec.get("expires_epoch", 0))
                except (TypeError, ValueError):
                    continue
                if exp > now_epoch:
                    entry = dict(rec)
                    entry["expires_in"] = max(0, int(exp - now_epoch))
                    active_leases[key] = entry

        # Summarize sequence watermarks (next counter, width, prefix, last allocated).
        sequences_out: Dict[str, Any] = {}
        raw_sequences = raw_state.get("sequences")
        if isinstance(raw_sequences, dict):
            for ns, seq_rec in sorted(raw_sequences.items()):
                if not isinstance(seq_rec, dict):
                    continue
                sequences_out[ns] = {
                    "next": int(seq_rec.get("next", 1)),
                    "width": int(seq_rec.get("width", 4)),
                    "prefix": str(seq_rec.get("prefix", "")),
                    "last_allocated": seq_rec.get("last_allocated"),
                }

        # Assemble the unified read-only response payload covering both per-seat and shared state.
        payload: Dict[str, Any] = {
            "ok": True,
            "edition": self.edition,
            "prefix": prefix,
            "count": len(seat_resources),
            "resources": seat_resources,
            "state_path": str(state_path) if state_path is not None else None,
            "leases": active_leases,
            "sequences": sequences_out,
            "active_lease_count": len(active_leases),
            "sequence_count": len(sequences_out),
        }

        # Step 5: Optionally attach read-only cross-worktree conflict report.
        if check_conflicts:
            conflict_report = _check_worktree_conflicts_readonly(
                room_root=self.root_dir,
                active_leases=active_leases,
                base=raw_base,
                migration_dir=mig_dir,
                adr_dir=adr_dir,
                timeout_seconds=self.timeout_seconds,
            )
            payload["conflict_check"] = conflict_report
            if not conflict_report.get("ok", False):
                payload["ok"] = False

        return payload, False

    def _tool_magi_status(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Collect a consolidated read-only status snapshot of the MAGI room."""
        if arguments:
            return {"error": "magi_status accepts no arguments."}, True

        # Check emergency STOP file safely without following symlinks.
        stop_active = is_room_stopped(self.root_dir)
        config = load_room_config(self.root_dir)
        active_seats_list = collect_active_seats(self.root_dir, self.edition)
        active_claims_list = collect_active_claims(self.root_dir, self.edition)

        # Query mode, doctor, who, and claims via contained invocations for full MAGI_1 rooms.
        if self.edition == "magi_1" and self._has_local_script("magi.py"):
            mode_rc, mode_out, mode_err = run_contained_script(
                self.root_dir, "magi.py", ["mode"], self.timeout_seconds
            )
            doc_rc, doc_out, doc_err = run_contained_script(
                self.root_dir, "magi.py", ["doctor"], self.timeout_seconds
            )
            who_rc, who_out, _ = run_contained_script(
                self.root_dir, "magi.py", ["who", "--json"], self.timeout_seconds
            )
            claims_rc, claims_out, _ = run_contained_script(
                self.root_dir, "magi.py", ["claims", "--json"], self.timeout_seconds
            )
            seats_data = _parse_json_or_raw(who_out)
            claims_data = _parse_json_or_raw(claims_out)
            overall_ok = mode_rc == 0 and doc_rc == 0 and who_rc == 0 and claims_rc == 0
            doctor_ok = doc_rc == 0
        else:
            # Pure-Python fallback for MAGI_0 rooms and minimal/test room directories.
            mode_out = "personal" if self.edition == "magi_0" else get_room_mode(config)
            mode_err = ""
            doc_out = ""
            doc_err = ""
            seats_data = active_seats_list
            claims_data = active_claims_list
            overall_ok = True
            doctor_ok = True

        payload: Dict[str, Any] = {
            "ok": overall_ok,
            "edition": self.edition,
            "mode": "personal" if self.edition == "magi_0" else get_room_mode(config),
            "mode_output": mode_out,
            "doctor_ok": doctor_ok,
            "doctor_output": doc_out,
            "stop_active": stop_active,
            "stopped": stop_active,
            "stop_status": "STOP_ACTIVE" if stop_active else "running",
            "active_seats": len(active_seats_list),
            "active_claims": len(active_claims_list),
            "seats": seats_data,
            "claims": claims_data,
        }
        if mode_err or doc_err:
            payload["stderr"] = "\n".join(x for x in (mode_err, doc_err) if x)
        return payload, not overall_ok

    def _tool_magi_seq_list(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """List current monotonic sequence counters from comms/sequences/*.json.

        Args:
            arguments: Empty dictionary (rejects any unexpected keys).

        Returns:
            Tuple[Dict[str, Any], bool]: (payload, is_error).
        """
        # Reject unexpected arguments and read sequence counters without mutation.
        if arguments:
            return {"error": "magi_seq_list accepts no arguments."}, True
        sequences = collect_sequences(self.root_dir)
        return (
            {
                "ok": True,
                "edition": self.edition,
                "count": len(sequences),
                "sequences": sequences,
            },
            False,
        )

    def _tool_magi_check_ddd(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Run ddd_guard.py on the room root and return structured DDD results.

        Args:
            arguments: Empty dictionary (rejects any unexpected keys).

        Returns:
            Tuple[Dict[str, Any], bool]: (payload, is_error).
        """
        if arguments:
            return {"error": "magi_check_ddd accepts no arguments."}, True

        # Resolve ddd_guard.py from room root if present, else from canonical script dir.
        guard_root = self.root_dir if self._has_local_script("ddd_guard.py") else DEFAULT_ROOT_DIR
        guard_path = resolve_contained_script(guard_root, "ddd_guard.py")

        # Execute ddd_guard.py without a shell and capture structured JSON output.
        proc = subprocess.run(
            [sys.executable, "-B", str(guard_path), "--root", str(self.root_dir), "--json"],
            cwd=str(self.root_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout_seconds,
            check=False,
        )
        # Merge subprocess returncode with parsed JSON report for structuredContent.
        parsed = _parse_json_or_raw(proc.stdout.strip())
        if isinstance(parsed, dict):
            payload = dict(parsed)
            payload["returncode"] = proc.returncode
            payload["ok"] = proc.returncode == 0
        else:
            payload = {
                "ok": proc.returncode == 0,
                "status": "pass" if proc.returncode == 0 else "error",
                "returncode": proc.returncode,
                "output": parsed,
                "violations": [],
                "cycles": [],
            }
        if proc.stderr.strip():
            payload["stderr"] = proc.stderr.strip()
        return payload, proc.returncode != 0

    def _tool_magi_fs_list(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Bounded read-only filesystem listing inside the confined room root.

        Validates optional ``path`` and ``max_entries`` (capped at 200), rejects
        symlinks and traversal, and skips private directories (.git, .magi_local).

        Args:
            arguments: Tool call argument dictionary.

        Returns:
            Tuple[Dict[str, Any], bool]: (payload, is_error).
        """
        # Step 1: Reject unexpected parameters and validate max_entries bounds.
        unknown_keys = set(arguments.keys()) - {"path", "max_entries"}
        if unknown_keys:
            return {"error": f"Unexpected arguments: {sorted(unknown_keys)}"}, True

        raw_path = arguments.get("path", ".")
        raw_max = arguments.get("max_entries", DEFAULT_FS_LIST_MAX_ENTRIES)
        if isinstance(raw_max, bool) or not isinstance(raw_max, int):
            return {"ok": False, "error": "INVALID_PARAMS", "message": "max_entries must be an integer."}, True
        if raw_max < 1:
            return {"ok": False, "error": "INVALID_PARAMS", "message": "max_entries must be >= 1."}, True
        limit = min(raw_max, HARD_FS_LIST_MAX_ENTRIES)

        # Step 2: Resolve directory strictly inside the confined room root.
        try:
            target_dir, rel_dir = resolve_bounded_fs_path(raw_path, self.root_dir, allow_root=True)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}, True

        if not target_dir.exists() or not target_dir.is_dir():
            return {
                "ok": False,
                "error": "NOT_A_DIRECTORY",
                "message": f"Directory not found: {rel_dir}",
            }, True

        # Step 3: Collect sorted direct children up to limit, skipping symlinks.
        entries: List[Dict[str, Any]] = []
        truncated = False
        for child in sorted(target_dir.iterdir(), key=lambda p: p.name):
            # Skip symlinks and private top-level directories cleanly.
            if child.is_symlink():
                continue
            if rel_dir == "." and child.name.lower() in FS_FORBIDDEN_TOP_LEVEL:
                continue
            if len(entries) >= limit:
                truncated = True
                break
            child_rel = child.relative_to(self.root_dir).as_posix()
            if child.is_dir():
                entries.append({"name": child.name, "path": child_rel, "type": "dir"})
            elif child.is_file():
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                entries.append(
                    {"name": child.name, "path": child_rel, "type": "file", "size": size}
                )

        return (
            {
                "ok": True,
                "path": rel_dir,
                "count": len(entries),
                "max_entries": limit,
                "truncated": truncated,
                "entries": entries,
            },
            False,
        )

    def _tool_magi_fs_read(
        self, arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], bool]:
        """Bounded read-only UTF-8 text file reader inside the confined room root.

        Enforces strict path containment, rejects symlinks and binary/non-UTF-8
        files, supports optional 1-based ``start_line``/``end_line`` slicing,
        and caps output at ``max_bytes`` (<= 65536).

        Args:
            arguments: Tool call argument dictionary.

        Returns:
            Tuple[Dict[str, Any], bool]: (payload, is_error).
        """
        # Step 1: Validate parameter keys and numeric line/byte bounds.
        unknown_keys = set(arguments.keys()) - {"path", "start_line", "end_line", "max_bytes"}
        if unknown_keys:
            return {"error": f"Unexpected arguments: {sorted(unknown_keys)}"}, True
        if "path" not in arguments:
            return {"ok": False, "error": "INVALID_PARAMS", "message": "Missing required argument 'path'."}, True

        start_line = arguments.get("start_line")
        end_line = arguments.get("end_line")
        raw_max_bytes = arguments.get("max_bytes", DEFAULT_FS_READ_MAX_BYTES)

        # Validate optional integer bounds without accepting booleans.
        if isinstance(raw_max_bytes, bool) or not isinstance(raw_max_bytes, int) or raw_max_bytes < 1:
            return {"ok": False, "error": "INVALID_PARAMS", "message": "max_bytes must be a positive integer."}, True
        max_bytes = min(raw_max_bytes, HARD_FS_READ_MAX_BYTES)

        for label, val in (("start_line", start_line), ("end_line", end_line)):
            if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 1):
                return {"ok": False, "error": "INVALID_PARAMS", "message": f"{label} must be an integer >= 1."}, True
        if start_line is not None and end_line is not None and end_line < start_line:
            return {"ok": False, "error": "INVALID_PARAMS", "message": "end_line must be >= start_line."}, True

        # Step 2: Resolve file path strictly inside confined root without symlinks.
        try:
            target_file, rel_path = resolve_bounded_fs_path(
                arguments["path"], self.root_dir, allow_root=False
            )
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}, True

        if not target_file.exists() or not target_file.is_file():
            return {"ok": False, "error": "NOT_FOUND", "message": f"File not found: {rel_path}"}, True

        # Step 3: Read bounded raw bytes and fail closed on binary or non-UTF-8 data.
        try:
            file_size = target_file.stat().st_size
            with open(target_file, "rb") as handle:
                raw_bytes = handle.read(MAX_READ_BYTES + 1)
        except OSError as exc:
            return {"ok": False, "error": "READ_ERROR", "message": str(exc)}, True

        if len(raw_bytes) > MAX_READ_BYTES:
            return {
                "ok": False,
                "error": "FILE_TOO_LARGE",
                "message": f"File exceeds {MAX_READ_BYTES} byte safety cap.",
            }, True
        if b"\x00" in raw_bytes:
            return {
                "ok": False,
                "error": "BINARY_FILE",
                "message": f"Refusing binary file containing NUL bytes: {rel_path}",
            }, True
        try:
            full_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return {
                "ok": False,
                "error": "INVALID_UTF8",
                "message": f"Refusing non-UTF-8 file: {rel_path}",
            }, True

        # Step 4: Slice optional 1-based inclusive line range and apply max_bytes cap.
        lines = full_text.splitlines(keepends=True)
        total_lines = len(lines)
        eff_start = start_line if start_line is not None else 1
        eff_end = min(end_line, total_lines) if end_line is not None else total_lines
        sliced_text = "".join(lines[eff_start - 1 : eff_end]) if total_lines > 0 else ""

        encoded = sliced_text.encode("utf-8")
        truncated = len(encoded) > max_bytes
        if truncated:
            # Trim cleanly on a UTF-8 character boundary.
            content_out = encoded[:max_bytes].decode("utf-8", errors="ignore")
        else:
            content_out = sliced_text
        bytes_read = len(content_out.encode("utf-8"))

        return (
            {
                "ok": True,
                "path": rel_path,
                "content": content_out,
                "bytes_read": bytes_read,
                "file_size": file_size,
                "max_bytes": max_bytes,
                "truncated": truncated,
                "start_line": eff_start,
                "end_line": eff_end,
                "total_lines": total_lines,
            },
            False,
        )

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Dispatch an MCP tools/call invocation to the matching read-only handler.

        Operational tools fail closed immediately when ``comms/STOP`` is active.
        ``magi_status`` (and legacy alias ``magi_room_status``) remains callable
        so clients can inspect ``stop_active`` / ``stopped`` status.

        Args:
            name: Tool name requested by the MCP client.
            arguments: Optional dictionary of tool arguments.

        Returns:
            Dict[str, Any]: MCP CallToolResult with ``content``, ``structuredContent``,
                and ``isError``.
        """
        args = arguments if arguments is not None else {}
        handlers = {
            "magi_status": self._tool_magi_status,
            "magi_room_status": self._tool_magi_status,
            "magi_who": self._tool_magi_who,
            "magi_claims": self._tool_magi_claims,
            "magi_check_claim": self._tool_magi_check_claim,
            "magi_inbox_peek": self._tool_magi_inbox_peek,
            "magi_check_static": self._tool_magi_check_static,
            "magi_resources": self._tool_magi_resources,
            "magi_seq_list": self._tool_magi_seq_list,
            "magi_check_ddd": self._tool_magi_check_ddd,
            "magi_fs_list": self._tool_magi_fs_list,
            "magi_fs_read": self._tool_magi_fs_read,
        }
        handler = handlers[name]

        # Enforce fail-closed comms/STOP brake on all operational tools.
        if name not in ("magi_status", "magi_room_status") and is_room_stopped(self.root_dir):
            data = _stop_refusal_payload()
            is_error = True
        else:
            try:
                data, is_error = handler(args)
            except (ValueError, subprocess.TimeoutExpired, OSError) as exc:
                data = {"ok": False, "error": str(exc)}
                is_error = True

        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(data, indent=2, sort_keys=True),
                }
            ],
            "structuredContent": data,
            "isError": is_error,
        }

    # --------------------------------------------------------------------------
    # JSON-RPC 2.0 Request Dispatcher & Stdio Loop
    # --------------------------------------------------------------------------
    @staticmethod
    def _error_response(
        req_id: Any, code: int, message: str
    ) -> Dict[str, Any]:
        """Format a standard JSON-RPC 2.0 error response."""
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _result_response(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        """Format a standard JSON-RPC 2.0 success response."""
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": req_id,
            "result": result,
        }

    def handle_message(self, message: Any) -> Optional[Dict[str, Any]]:
        """Process a single decoded JSON-RPC 2.0 message object.

        Notifications (messages without an ``id`` field) return ``None`` so no
        response is emitted on stdout per JSON-RPC 2.0 and MCP specifications.

        Args:
            message: Decoded JSON value from stdin.

        Returns:
            Optional[Dict[str, Any]]: Response dictionary, or None for notifications.
        """
        if not isinstance(message, dict):
            return self._error_response(None, ERR_INVALID_REQUEST, "Request must be a JSON object.")

        req_id = message.get("id")
        is_notification = "id" not in message
        method = message.get("method")

        if message.get("jsonrpc") != JSONRPC_VERSION or not isinstance(method, str):
            if is_notification:
                return None
            return self._error_response(req_id, ERR_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request.")

        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if is_notification:
                return None
            return self._error_response(req_id, ERR_INVALID_PARAMS, "Params must be a JSON object.")

        # Handle MCP notifications silently without emitting a response.
        if is_notification:
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion")
            protocol_version = (
                client_version
                if isinstance(client_version, str) and client_version.strip()
                else DEFAULT_PROTOCOL_VERSION
            )
            return self._result_response(
                req_id,
                {
                    "protocolVersion": protocol_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            )

        if method == "ping":
            return self._result_response(req_id, {})

        if method == "tools/list":
            return self._result_response(req_id, {"tools": self.tools})

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            if not isinstance(tool_name, str) or tool_name not in self._accepted_tool_names:
                return self._error_response(
                    req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"
                )
            if not isinstance(tool_args, dict):
                return self._error_response(
                    req_id, ERR_INVALID_PARAMS, "Tool arguments must be a JSON object."
                )
            return self._result_response(req_id, self.call_tool(tool_name, tool_args))

        if method == "resources/list":
            return self._result_response(req_id, {"resources": self.resources})

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or uri not in self._resource_by_uri:
                return self._error_response(
                    req_id, ERR_INVALID_PARAMS, f"Unknown resource URI: {uri!r}"
                )
            try:
                return self._result_response(req_id, self.read_resource(uri))
            except ValueError as exc:
                return self._error_response(req_id, ERR_INVALID_PARAMS, str(exc))

        return self._error_response(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve_streams(self, stdin: IO[str], stdout: IO[str]) -> int:
        """Serve newline-delimited JSON-RPC 2.0 messages until EOF.

        Args:
            stdin: Input text stream yielding one JSON-RPC message per line.
            stdout: Output text stream for JSON-RPC response lines.

        Returns:
            int: Process exit code (0 on clean EOF).
        """
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                decoded = json.loads(line)
            except ValueError:
                response = self._error_response(None, ERR_PARSE, "Parse error: invalid JSON.")
                stdout.write(json.dumps(response) + "\n")
                stdout.flush()
                continue

            response = self.handle_message(decoded)
            if response is not None:
                stdout.write(json.dumps(response) + "\n")
                stdout.flush()
        return 0


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    """Parse CLI options and start the canonical MAGI MCP stdio server.

    Args:
        argv: Optional argument list (defaults to sys.argv[1:]).

    Returns:
        int: 0 on clean shutdown, 1 on startup validation failure.
    """
    parser = argparse.ArgumentParser(
        description="Canonical zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0 & MAGI_1."
    )
    parser.add_argument(
        "--root",
        "--room",
        dest="root",
        type=Path,
        default=None,
        help="Optional path to a MAGI room directory (defaults to MAGI_ROOM env or script dir).",
    )
    parser.add_argument(
        "--edition",
        choices=VALID_EDITIONS,
        default="auto",
        help="Room edition mode: auto (detect magi_0 vs magi_1), magi_0, or magi_1.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TOOL_TIMEOUT_SECONDS,
        help="Subprocess timeout in seconds per tool call (default: 30).",
    )
    args = parser.parse_args(argv)

    env_room = os.environ.get("MAGI_ROOM")
    selected_root = args.root if args.root is not None else (Path(env_room) if env_room else None)

    try:
        server = MagiMcpServer(
            root_dir=selected_root,
            timeout_seconds=args.timeout,
            edition=args.edition,
        )
    except ValueError as exc:
        print(f"magi-pact-mcp startup error: {exc}", file=sys.stderr)
        return 1

    return server.serve_streams(sys.stdin, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
