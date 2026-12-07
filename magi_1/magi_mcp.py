#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - ZERO-DEPENDENCY STDLIB STDIO MCP SERVER
# ==============================================================================
# PROGRAM:       magi_1/magi_mcp.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Pure Python 3.9+ stdlib JSON-RPC 2.0 stdio Model Context
#                Protocol (MCP) server for MAGI_1 rooms. Exposes read-only room
#                status, active seat roster, active file claims, and safe
#                claim-collision checks with zero stdout pollution, strict
#                schema validation, symlink/path-traversal protection, and
#                fail-closed comms/STOP enforcement.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial zero-dependency stdio MCP server for MAGI_1.
# ==============================================================================

"""Zero-dependency Python stdlib JSON-RPC 2.0 stdio MCP server for MAGI_1.

This server lets MCP-compatible AI coding clients (Claude Code, Codex CLI,
Cursor, VS Code, Antigravity, and local Ollama agents) inspect any MAGI_1 room
without third-party packages or daemons.

Design invariants:
- **Zero stdout pollution**: Only newline-delimited JSON-RPC 2.0 messages are
  written to stdout. Diagnostics go strictly to stderr.
- **Read-only room inspection**: Never mutates peer seat files, claims, or room
  directories on disk.
- **Fail-closed on comms/STOP**: Operational tools refuse execution immediately
  when ``comms/STOP`` is present; ``magi_room_status`` reports ``stopped: true``.
- **Strict input & path safety**: All tool schemas enforce
  ``additionalProperties: false``, and every filesystem path is checked for
  traversal, absolute prefixes, sensitive directories, and symlink chains.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, TextIO, Tuple

# ------------------------------------------------------------------------------
# Protocol & Room Constants
# ------------------------------------------------------------------------------
# Supported MCP protocol revision negotiated during initialize.
MCP_PROTOCOL_VERSION: str = "2024-11-05"

# Server identity metadata returned in the MCP initialize handshake.
SERVER_NAME: str = "magi-pact-mcp"
SERVER_VERSION: str = "1.0.0"

# Canonical room work modes recognized by MAGI_1.
VALID_WORK_MODES: Tuple[str, ...] = ("solo", "pair", "group")

# Default seat inactivity timeout in minutes (matches magi.py).
DEFAULT_IDLE_TIMEOUT_MINUTES: int = 120

# Maximum bytes read from any room JSON or text file (2 MiB OOM guard).
MAX_READ_BYTES: int = 2 * 1024 * 1024

# Sensitive top-level room directories that must never be claimed or probed.
SENSITIVE_TOP_LEVEL_PREFIXES: Set[str] = {".magi_local", ".git", "comms"}

# Pattern matching Windows drive-letter prefixes such as "C:" or "D:/foo".
WINDOWS_DRIVE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")

# Standard JSON-RPC 2.0 error codes.
JSONRPC_PARSE_ERROR: int = -32700
JSONRPC_INVALID_REQUEST: int = -32600
JSONRPC_METHOD_NOT_FOUND: int = -32601
JSONRPC_INVALID_PARAMS: int = -32602
JSONRPC_INTERNAL_ERROR: int = -32603


# ------------------------------------------------------------------------------
# MCP Tool Definitions (Strict additionalProperties: false Schemas)
# ------------------------------------------------------------------------------
TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "magi_room_status",
        "description": (
            "Return MAGI_1 room work mode (solo/pair/group), active seat count, "
            "active file claim count, and comms/STOP status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_who",
        "description": (
            "Return the list of active, non-stale, non-blocked seats in the "
            "MAGI_1 room (seat, cli, host, last_seen)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_claims",
        "description": (
            "Return all active, non-expired file claims across active seats "
            "(path, seat, chunk)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_check_claim",
        "description": (
            "Check whether a room-relative file path is free or claimed by an "
            "active seat, returning the owning seat and candidate-lane hint."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "Relative file path inside the MAGI_1 room "
                        "(e.g. 'workspace/app.py'). Absolute paths and '..' "
                        "traversal are rejected."
                    ),
                }
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
]

# Lookup map from tool name to its schema definition for fast validation.
TOOL_SCHEMA_MAP: Dict[str, Dict[str, Any]] = {
    tool["name"]: tool for tool in TOOL_DEFINITIONS
}


# ------------------------------------------------------------------------------
# Time & Path Security Helpers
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


def assert_no_symlink_in_chain(path: Path, root: Path) -> Path:
    """Verify that root and every component down to path are non-symlinks.

    Also verifies lexical containment and that the resolved parent stays
    strictly inside ``root.resolve()``.

    Args:
        path: Candidate path inside ``root``.
        root: Canonical MAGI_1 room root directory.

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
        room_root: Canonical MAGI_1 room root directory.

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
        raise ValueError("Security error: path must be relative to the MAGI_1 room.")

    candidate = Path(cleaned)
    if candidate.is_absolute() or not candidate.parts or ".." in candidate.parts:
        raise ValueError("Security error: path traversal ('..') and absolute paths are forbidden.")

    # Step 3: Verify no symlink exists anywhere along the candidate path chain.
    full_candidate = room_root / candidate
    safe_full = assert_no_symlink_in_chain(full_candidate, room_root)

    # Step 4: Verify resolved target stays within room_root and is not root itself.
    resolved = safe_full.resolve()
    try:
        rel = resolved.relative_to(room_root.resolve())
    except ValueError as exc:
        raise ValueError("Security error: resolved path escapes MAGI_1 room.") from exc

    rel_posix = rel.as_posix()
    if not rel_posix or rel_posix == "." or not rel.parts:
        raise ValueError("Invalid path: path cannot resolve to the room root.")

    # Step 5: Reject protected internal directories (.magi_local, .git, comms).
    if rel.parts[0].lower() in SENSITIVE_TOP_LEVEL_PREFIXES:
        raise ValueError(
            f"Security error: path targets protected directory '{rel.parts[0]}'."
        )
    return rel_posix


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
# Read-Only MAGI_1 Room State Readers
# ------------------------------------------------------------------------------
def read_json_safe(path: Path, room_root: Path) -> Optional[Any]:
    """Read and parse a JSON file inside room_root without following symlinks.

    Args:
        path: Target JSON file path.
        room_root: Canonical MAGI_1 room root directory.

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


def is_room_stopped(room_root: Path) -> bool:
    """Return True if the emergency comms/STOP brake file exists.

    Fails closed (returns True) if comms/ or comms/STOP is a symlink.

    Args:
        room_root: Canonical MAGI_1 room root directory.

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
    """Load magi_config.json with safe MAGI_1 defaults.

    Args:
        room_root: Canonical MAGI_1 room root directory.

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
        room_root: Canonical MAGI_1 room root directory.

    Returns:
        Set[str]: Set of lowercased blocked handles/seat IDs.
    """
    blocked_path = room_root / "comms" / "BLOCKED.txt"
    try:
        safe_path = assert_no_symlink_in_chain(blocked_path, room_root)
    except ValueError:
        return set()
    if not safe_path.exists() or not safe_path.is_file():
        return set()
    try:
        if safe_path.stat().st_size > MAX_READ_BYTES:
            return set()
        lines = safe_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    handles: Set[str] = set()
    for line in lines:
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


def collect_active_seats(room_root: Path) -> List[Dict[str, Any]]:
    """Collect active, non-stale, non-blocked seats from comms/seats/.

    Never exposes private ``token_sha256`` fields and never mutates disk.

    Args:
        room_root: Canonical MAGI_1 room root directory.

    Returns:
        List[Dict[str, Any]]: Sorted list of active seat summary dictionaries.
    """
    seats_dir = room_root / "comms" / "seats"
    try:
        safe_seats_dir = assert_no_symlink_in_chain(seats_dir, room_root)
    except ValueError:
        return []
    if not safe_seats_dir.exists() or not safe_seats_dir.is_dir():
        return []

    config = load_room_config(room_root)
    raw_idle = config.get("idle_timeout_minutes", DEFAULT_IDLE_TIMEOUT_MINUTES)
    try:
        idle_limit = max(1, int(raw_idle))
    except (TypeError, ValueError):
        idle_limit = DEFAULT_IDLE_TIMEOUT_MINUTES
    blocked = load_blocked_handles(room_root)

    active_seats: List[Dict[str, Any]] = []
    for entry in sorted(safe_seats_dir.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        presence = read_json_safe(entry / "presence.json", room_root)
        if not isinstance(presence, dict):
            continue
        if presence.get("status") != "active" or is_seat_stale(presence, idle_limit):
            continue
        seat_id = entry.name
        handle = str(presence.get("handle", "")).strip().lower()
        prefix = seat_prefix_of(seat_id)
        if handle in blocked or prefix in blocked or seat_id.lower() in blocked:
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


def collect_active_claims(room_root: Path) -> List[Dict[str, Any]]:
    """Collect all non-expired claims owned by active, non-stale seats.

    Args:
        room_root: Canonical MAGI_1 room root directory.

    Returns:
        List[Dict[str, Any]]: List of active claim records (path, seat, chunk, expires_at).
    """
    now = utc_now()
    active_seats = collect_active_seats(room_root)
    active_claims: List[Dict[str, Any]] = []
    seats_dir = room_root / "comms" / "seats"

    for seat_info in active_seats:
        seat_id = seat_info["seat"]
        claims_data = read_json_safe(seats_dir / seat_id / "claims.json", room_root)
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


# ------------------------------------------------------------------------------
# MCP Tool Handlers
# ------------------------------------------------------------------------------
def _tool_result(payload: Dict[str, Any], is_error: bool = False) -> Dict[str, Any]:
    """Format a structured MCP tool call result payload.

    Args:
        payload: JSON-serializable response dictionary.
        is_error: Whether the tool call failed or was refused.

    Returns:
        Dict[str, Any]: MCP-compliant ``tools/call`` result object.
    """
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, sort_keys=True),
            }
        ],
        "isError": is_error,
    }


def _stop_refusal_result() -> Dict[str, Any]:
    """Build a fail-closed MCP error result when comms/STOP is active.

    Returns:
        Dict[str, Any]: MCP error result refusing tool execution.
    """
    return _tool_result(
        {
            "error": "STOP_ACTIVE",
            "stopped": True,
            "message": (
                "STOP ACTIVE: comms/STOP exists. All room tool calls are "
                "paused fail-closed until STOP is cleared."
            ),
        },
        is_error=True,
    )


def handle_tool_call(
    room_root: Path, tool_name: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """Validate arguments and execute one of the four MAGI_1 MCP tools.

    Args:
        room_root: Canonical MAGI_1 room root directory.
        tool_name: Registered MCP tool name.
        arguments: Tool input dictionary validated against inputSchema.

    Returns:
        Dict[str, Any]: MCP ``tools/call`` result object.

    Raises:
        KeyError: If ``tool_name`` is unknown.
        ValueError: If arguments violate strict schema constraints.
    """
    # Step 1: Reject unknown tools immediately.
    schema_def = TOOL_SCHEMA_MAP.get(tool_name)
    if schema_def is None:
        raise KeyError(f"Unknown tool: {tool_name}")

    # Step 2: Enforce additionalProperties: false and required fields strictly.
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    input_schema = schema_def["inputSchema"]
    allowed_keys = set(input_schema.get("properties", {}).keys())
    extra_keys = set(arguments.keys()) - allowed_keys
    if extra_keys:
        raise ValueError(
            f"Unexpected argument(s) for {tool_name}: {sorted(extra_keys)}"
        )
    for req_key in input_schema.get("required", []):
        if req_key not in arguments:
            raise ValueError(f"Missing required argument '{req_key}' for {tool_name}.")

    # Step 3: Check emergency STOP brake status.
    stopped = is_room_stopped(room_root)

    # Step 4: Dispatch magi_room_status (reports STOP status explicitly).
    if tool_name == "magi_room_status":
        config = load_room_config(room_root)
        seats = collect_active_seats(room_root)
        claims = collect_active_claims(room_root)
        return _tool_result(
            {
                "mode": get_room_mode(config),
                "active_seats": len(seats),
                "active_claims": len(claims),
                "stopped": stopped,
                "stop_status": "STOP_ACTIVE" if stopped else "running",
            },
            is_error=False,
        )

    # Step 5: Fail closed on all operational tools when comms/STOP is active.
    if stopped:
        return _stop_refusal_result()

    # Step 6: Dispatch magi_who.
    if tool_name == "magi_who":
        seats = collect_active_seats(room_root)
        return _tool_result({"seats": seats, "count": len(seats)})

    # Step 7: Dispatch magi_claims.
    if tool_name == "magi_claims":
        claims = collect_active_claims(room_root)
        return _tool_result({"claims": claims, "count": len(claims)})

    # Step 8: Dispatch magi_check_claim with strict path-traversal & symlink guard.
    if tool_name == "magi_check_claim":
        raw_path = arguments["path"]
        try:
            norm_path = normalize_rel_path(raw_path, room_root)
        except ValueError as exc:
            return _tool_result(
                {"error": "INVALID_PATH", "message": str(exc)},
                is_error=True,
            )

        claims = collect_active_claims(room_root)
        for claim in claims:
            if paths_overlap(norm_path, claim["path"]):
                chunk = claim["chunk"] or "<chunk>"
                owner = claim["seat"]
                return _tool_result(
                    {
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
                    }
                )
        return _tool_result(
            {
                "path": norm_path,
                "status": "free",
                "owner_seat": None,
                "hint": (
                    f"Path is free. Create a plan in plans/ then run: "
                    f"python3 magi.py claim <chunk> {norm_path}"
                ),
            }
        )

    raise KeyError(f"Unknown tool: {tool_name}")


# ------------------------------------------------------------------------------
# JSON-RPC 2.0 Message Dispatcher & Stdio Server Loop
# ------------------------------------------------------------------------------
def _jsonrpc_error(
    req_id: Any, code: int, message: str
) -> Dict[str, Any]:
    """Construct a JSON-RPC 2.0 error response object.

    Args:
        req_id: Request identifier (or None for parse/invalid-request errors).
        code: Standard JSON-RPC 2.0 integer error code.
        message: Human-readable error description.

    Returns:
        Dict[str, Any]: JSON-RPC 2.0 error envelope.
    """
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def handle_rpc_message(
    message: Any, room_root: Path
) -> Optional[Dict[str, Any]]:
    """Process a single decoded JSON-RPC 2.0 request or notification.

    Notifications (messages without an ``id`` field) return ``None`` per
    JSON-RPC 2.0 so the transport emits no response.

    Args:
        message: Decoded JSON object from stdin.
        room_root: Canonical MAGI_1 room root directory.

    Returns:
        Optional[Dict[str, Any]]: JSON-RPC response dict, or None for notifications.
    """
    # Step 1: Validate JSON-RPC 2.0 envelope structure.
    if not isinstance(message, dict):
        return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Request must be a JSON object.")

    req_id = message.get("id")
    is_notification = "id" not in message

    if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        if is_notification:
            return None
        return _jsonrpc_error(
            req_id, JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request."
        )

    method = message["method"]
    params = message.get("params")
    if params is None:
        params = {}

    # Step 2: Silently acknowledge MCP lifecycle notifications.
    if is_notification:
        return None

    # Step 3: Handle MCP initialize handshake.
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        }

    # Step 4: Handle lightweight health ping.
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    # Step 5: Handle tools/list discovery.
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": TOOL_DEFINITIONS},
        }

    # Step 6: Handle tools/call execution.
    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "tools/call params must be an object."
            )
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "Missing or invalid tool 'name'."
            )
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        try:
            result = handle_tool_call(room_root, tool_name, arguments)
        except KeyError as exc:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))
        except ValueError as exc:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001
            return _jsonrpc_error(
                req_id, JSONRPC_INTERNAL_ERROR, f"Internal server error: {exc}"
            )
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    # Step 7: Reject unsupported JSON-RPC methods cleanly.
    return _jsonrpc_error(
        req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"
    )


def serve_stdio(
    room_root: Path,
    in_stream: Optional[TextIO] = None,
    out_stream: Optional[TextIO] = None,
) -> int:
    """Run the newline-delimited JSON-RPC 2.0 MCP server loop on stdio.

    Args:
        room_root: Canonical MAGI_1 room root directory.
        in_stream: Optional input text stream (defaults to ``sys.stdin``).
        out_stream: Optional output text stream (defaults to ``sys.stdout``).

    Returns:
        int: Process exit code (0 on clean EOF).
    """
    reader = in_stream if in_stream is not None else sys.stdin
    writer = out_stream if out_stream is not None else sys.stdout

    for raw_line in reader:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            err = _jsonrpc_error(
                None, JSONRPC_PARSE_ERROR, f"Parse error: {exc.msg}"
            )
            writer.write(json.dumps(err) + "\n")
            writer.flush()
            continue

        response = handle_rpc_message(payload, room_root)
        if response is not None:
            writer.write(json.dumps(response) + "\n")
            writer.flush()
    return 0


def resolve_room_root(cli_room: Optional[str] = None) -> Path:
    """Resolve and validate the MAGI_1 room root directory.

    Precedence: ``--room`` CLI argument > ``MAGI_ROOM`` env var > script parent.

    Args:
        cli_room: Optional path string passed via ``--room``.

    Returns:
        Path: Validated room root Path.

    Raises:
        SystemExit: If the target room root is missing or a symlink.
    """
    raw = cli_room or os.environ.get("MAGI_ROOM")
    root = Path(raw) if raw else Path(__file__).resolve().parent
    if root.is_symlink():
        print("Security error: MAGI_1 room root cannot be a symlink.", file=sys.stderr)
        raise SystemExit(2)
    if not root.exists() or not root.is_dir():
        print(f"Error: MAGI_1 room directory not found: {root}", file=sys.stderr)
        raise SystemExit(2)
    return root


def main(argv: Optional[List[str]] = None) -> int:
    """Parse CLI arguments and start the MAGI_1 stdio MCP server.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(
        description="Zero-dependency Python stdlib stdio MCP server for MAGI_1 rooms."
    )
    parser.add_argument(
        "--room",
        default=None,
        help="Path to the MAGI_1 room directory (defaults to MAGI_ROOM env or script dir).",
    )
    args = parser.parse_args(argv)
    room_root = resolve_room_root(args.room)
    return serve_stdio(room_root)


if __name__ == "__main__":
    raise SystemExit(main())
