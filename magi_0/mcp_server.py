#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - ZERO-DEPENDENCY MODEL CONTEXT PROTOCOL (MCP) STDIO SERVER
# ==============================================================================
# PROGRAM:       magi_0/mcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Zero-dependency Python 3.9+ stdlib JSON-RPC 2.0 MCP stdio
#                server for MAGI_0 (Solo / Personal Multi-Agent Fleet). Exposes
#                read-only resources (magi0://seats, magi0://claims,
#                magi0://handoff, magi0://room) and 4 strictly read-only tools
#                (magi0_status, magi0_who, magi0_claims, magi0_inbox_peek) with
#                MCP ToolAnnotations (readOnlyHint=true), strict root/path
#                containment, symlink rejection, and fail-closed comms/STOP.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial zero-dependency MAGI_0 stdio MCP server with
#                       resources/list, resources/read, and 4 read-only tools.
# ==============================================================================

"""Zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0 personal fleets.

Security & Containment
----------------------
- **Strictly Read-Only Surface**: Every exposed tool and resource is read-only.
  All 4 tools declare MCP ``ToolAnnotations`` (``readOnlyHint: true``,
  ``destructiveHint: false``, ``idempotentHint: true``, ``openWorldHint: false``)
  and strict JSON schemas (``additionalProperties: false``).
- **Fail-Closed on comms/STOP**: Operational tools (``magi0_who``,
  ``magi0_claims``, ``magi0_inbox_peek``) and ``resources/read`` refuse access
  immediately when ``comms/STOP`` exists (or if ``comms/`` or ``comms/STOP`` is
  a symlink). ``magi0_status`` remains callable so clients can inspect
  ``stop_active: true``.
- **Strict Path Containment**: All filesystem access validates lexical
  containment beneath ``root_dir``, rejects any symlink in the path chain, and
  enforces bounded byte read caps.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Set, Tuple

# Ensure sibling magi.py is importable for shared sanitization and time helpers.
SCRIPT_ROOT: Path = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

import magi  # noqa: E402

# ------------------------------------------------------------------------------
# MCP Protocol Constants & Safety Bounds
# ------------------------------------------------------------------------------
DEFAULT_PROTOCOL_VERSION: str = "2025-03-26"
SERVER_NAME: str = "magi0-solo-mcp"
SERVER_VERSION: str = "1.0.0"
JSONRPC_VERSION: str = "2.0"

# Standard JSON-RPC 2.0 error codes.
ERR_PARSE: int = -32700
ERR_INVALID_REQUEST: int = -32600
ERR_METHOD_NOT_FOUND: int = -32601
ERR_INVALID_PARAMS: int = -32602
ERR_INTERNAL: int = -32603

# Maximum bytes read from MASTER_HANDOFF.md and JSON/JSONL files.
MAX_HANDOFF_BYTES: int = 256 * 1024
MAX_JSON_BYTES: int = magi.MAX_JSON_BYTES
MAX_OUTBOX_BYTES: int = magi.MAX_OUTBOX_BYTES

# Default number of recent messages returned by magi0://room.
DEFAULT_ROOM_LIMIT: int = 50

# Canonical MCP ToolAnnotations shared by all 4 read-only tools.
READ_ONLY_ANNOTATIONS: Dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}


# ------------------------------------------------------------------------------
# Strict Root Containment & Symlink-Safe Read Helpers
# ------------------------------------------------------------------------------
def validate_root_dir(root_dir: Path) -> Path:
    """Validate that the MAGI_0 root directory exists and is not a symlink.

    Args:
        root_dir: Candidate MAGI_0 workspace root directory.

    Returns:
        Path: Resolved canonical directory path.

    Raises:
        ValueError: If root_dir is a symlink, missing, or not a directory.
    """
    if root_dir.is_symlink():
        raise ValueError("Security error: MAGI_0 root directory cannot be a symlink.")
    resolved = root_dir.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError("MAGI_0 root directory does not exist or is not a directory.")
    return resolved


def _require_contained(path: Path, root: Path) -> Path:
    """Validate and return a normalized path strictly contained within root.

    Splits exact-root return before the startswith() containment guard so
    static analysis (CodeQL) proves every returned subpath is strictly contained.

    Args:
        path: Candidate path to validate.
        root: Canonical root directory.

    Returns:
        Path: Normalized path guaranteed to lie at or beneath root.

    Raises:
        ValueError: If path escapes root.
    """
    norm_root = os.path.normpath(os.path.abspath(str(root)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    if norm_target == norm_root:
        return Path(norm_root)
    if not norm_target.startswith(norm_root + os.sep):
        raise ValueError(f"Security error: path '{path}' escapes MAGI_0 root.")
    return Path(norm_target)


def _has_symlink_in_chain(path: Path, root: Path) -> bool:
    """Return True if root, path, or any intermediate component is a symlink.

    Also returns True if path lexically escapes root.

    Args:
        path: Candidate path to check.
        root: Canonical root directory.

    Returns:
        bool: True if a symlink or root escape is detected.
    """
    norm_root = os.path.normpath(os.path.abspath(str(root)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    if norm_target == norm_root:
        return Path(norm_root).is_symlink()
    if not norm_target.startswith(norm_root + os.sep):
        return True
    safe_base = Path(norm_root)
    safe_target = Path(norm_target)
    if safe_base.is_symlink() or safe_target.is_symlink():
        return True
    try:
        rel = safe_target.relative_to(safe_base)
    except ValueError:
        return True
    cur = safe_base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _read_json_contained(path: Path, root: Path) -> Optional[Any]:
    """Read a JSON file safely inside root, returning None if unsafe or invalid.

    Args:
        path: Target JSON file path.
        root: Canonical MAGI_0 root directory.

    Returns:
        Optional[Any]: Parsed JSON value, or None if missing/symlinked/oversized/invalid.
    """
    if _has_symlink_in_chain(path, root):
        return None
    try:
        safe_path = _require_contained(path, root)
    except ValueError:
        return None
    if not safe_path.exists():
        return None
    try:
        if safe_path.stat().st_size > MAX_JSON_BYTES:
            return None
        return json.loads(safe_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _read_text_contained(path: Path, root: Path, max_bytes: int) -> Optional[str]:
    """Read a UTF-8 text file safely inside root with symlink and size guards.

    Args:
        path: Target text file path.
        root: Canonical MAGI_0 root directory.
        max_bytes: Maximum allowed file size in bytes.

    Returns:
        Optional[str]: File text, or None if missing/symlinked/oversized/unreadable.
    """
    if _has_symlink_in_chain(path, root):
        return None
    try:
        safe_path = _require_contained(path, root)
    except ValueError:
        return None
    if not safe_path.exists() or not safe_path.is_file():
        return None
    try:
        if safe_path.stat().st_size > max_bytes:
            return None
        return safe_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def is_room_stopped(root: Path) -> bool:
    """Return True if comms/STOP exists or if comms/ or comms/STOP is a symlink.

    Fails closed when symlink tampering is detected on comms/ or comms/STOP.

    Args:
        root: Canonical MAGI_0 root directory.

    Returns:
        bool: True if STOP is active or tampered.
    """
    comms_dir = root / "comms"
    stop_file = comms_dir / "STOP"
    if _has_symlink_in_chain(comms_dir, root) or _has_symlink_in_chain(stop_file, root):
        return True
    return stop_file.exists() or stop_file.is_symlink()


def _stop_refusal_payload() -> Dict[str, Any]:
    """Build a canonical fail-closed payload when comms/STOP is active.

    Returns:
        Dict[str, Any]: Structured STOP refusal object.
    """
    return {
        "ok": False,
        "stop_active": True,
        "error": "STOP_ACTIVE: comms/STOP exists; operational reads are halted.",
    }


# ------------------------------------------------------------------------------
# Pure-Python Read-Only MAGI_0 Data Collectors (Scoped to root_dir)
# ------------------------------------------------------------------------------
def read_seats(root: Path, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Collect a read-only summary of all occupied seats (1..32) inside root.

    Args:
        root: Canonical MAGI_0 root directory.
        now: Optional reference UTC datetime.

    Returns:
        List[Dict[str, Any]]: Sanitized seat records (omitting token_sha256).
    """
    ref_now = now or magi.utc_now()
    comms_dir = root / "comms"
    seats: List[Dict[str, Any]] = []
    for num in magi.SEAT_NUMBERS:
        p = _read_json_contained(comms_dir / f"agent{num}" / "presence.json", root)
        if not isinstance(p, dict):
            continue
        raw_status = str(p.get("status", "?"))
        stale = magi.is_seat_stale(p, now=ref_now)
        seats.append(
            {
                "seat": num,
                "status": "stale" if stale else raw_status,
                "raw_status": raw_status,
                "stale": stale,
                "cli": magi.sanitize_display_text(str(p.get("cli", "?"))),
                "host": magi.sanitize_display_text(str(p.get("host", "?"))),
                "joined_at": magi.sanitize_display_text(str(p.get("joined_at", ""))),
                "last_seen": magi.sanitize_display_text(str(p.get("last_seen", "?"))),
            }
        )
    return seats


def read_active_claims(root: Path, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Collect active, non-expired claims across non-stale seats inside root.

    Args:
        root: Canonical MAGI_0 root directory.
        now: Optional reference UTC datetime.

    Returns:
        List[Dict[str, Any]]: Active claim records sorted by (seat, path).
    """
    ref_now = now or magi.utc_now()
    comms_dir = root / "comms"
    active: List[Dict[str, Any]] = []
    for num in magi.SEAT_NUMBERS:
        sdir = comms_dir / f"agent{num}"
        presence = _read_json_contained(sdir / "presence.json", root)
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        if magi.is_seat_stale(presence, now=ref_now):
            continue
        claims = _read_json_contained(sdir / "claims.json", root)
        if not isinstance(claims, dict):
            continue
        raw_claims = claims.get("claims")
        if not isinstance(raw_claims, list):
            continue
        for item in raw_claims:
            if not isinstance(item, dict):
                continue
            path_val = item.get("path")
            if not isinstance(path_val, str) or not path_val.strip():
                continue
            exp = magi.parse_iso(str(item.get("expires_at", "")))
            if exp and exp > ref_now:
                active.append(
                    {
                        "seat": num,
                        "path": magi.sanitize_display_text(path_val),
                        "claimed_at": magi.sanitize_display_text(str(item.get("claimed_at", ""))),
                        "expires_at": magi.sanitize_display_text(str(item.get("expires_at", ""))),
                    }
                )
    active.sort(key=lambda c: (int(c["seat"]), str(c["path"]).lower()))
    return active


def read_room_messages(root: Path, limit: int = DEFAULT_ROOM_LIMIT) -> List[Dict[str, Any]]:
    """Collect recent sanitized messages across all seats inside root (read-only).

    Args:
        root: Canonical MAGI_0 root directory.
        limit: Maximum number of recent messages to return.

    Returns:
        List[Dict[str, Any]]: Chronologically ordered sanitized messages.
    """
    cap = max(1, int(limit))
    comms_dir = root / "comms"
    events: List[Dict[str, Any]] = []
    for num in magi.SEAT_NUMBERS:
        raw_text = _read_text_contained(
            comms_dir / f"agent{num}" / "outbox.jsonl", root, MAX_OUTBOX_BYTES
        )
        if raw_text is None:
            continue
        for line in raw_text.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            events.append(
                {
                    "event_id": magi.sanitize_display_text(str(ev.get("event_id", "?"))),
                    "timestamp": magi.sanitize_display_text(str(ev.get("timestamp", ""))),
                    "from_seat": ev.get("from_seat", num),
                    "to": magi.sanitize_display_text(str(ev.get("to", "?"))),
                    "kind": magi.sanitize_display_text(str(ev.get("kind", "?"))),
                    "packet": magi.sanitize_display_text(str(ev.get("packet", "?"))),
                    "text": magi.sanitize_display_text(str(ev.get("text", ""))),
                }
            )
    events.sort(key=lambda e: (str(e.get("timestamp", "")), str(e.get("event_id", ""))))
    return events[-cap:]


def read_inbox_peek(root: Path, seat_num: int) -> List[Dict[str, Any]]:
    """Peek unread messages for seat_num without mutating cursor.json or presence.json.

    Args:
        root: Canonical MAGI_0 root directory.
        seat_num: Target seat number in range 1..32.

    Returns:
        List[Dict[str, Any]]: Chronologically ordered sanitized unread messages.
    """
    comms_dir = root / "comms"
    cursor = _read_json_contained(comms_dir / f"agent{seat_num}" / "cursor.json", root)
    raw_seen = cursor.get("seen_ids") if isinstance(cursor, dict) else []
    seen: Set[str] = {str(item) for item in raw_seen} if isinstance(raw_seen, list) else set()

    unread: List[Dict[str, Any]] = []
    for num in magi.SEAT_NUMBERS:
        if num == seat_num:
            continue
        raw_text = _read_text_contained(
            comms_dir / f"agent{num}" / "outbox.jsonl", root, MAX_OUTBOX_BYTES
        )
        if raw_text is None:
            continue
        for line in raw_text.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            if str(ev.get("to")) in (str(seat_num), f"agent{seat_num}", "all"):
                if str(ev.get("event_id")) not in seen:
                    unread.append(
                        {
                            "event_id": magi.sanitize_display_text(str(ev.get("event_id", "?"))),
                            "timestamp": magi.sanitize_display_text(str(ev.get("timestamp", ""))),
                            "from_seat": ev.get("from_seat", num),
                            "to": magi.sanitize_display_text(str(ev.get("to", "?"))),
                            "kind": magi.sanitize_display_text(str(ev.get("kind", "?"))),
                            "packet": magi.sanitize_display_text(str(ev.get("packet", "?"))),
                            "text": magi.sanitize_display_text(str(ev.get("text", ""))),
                        }
                    )
    unread.sort(key=lambda e: (str(e.get("timestamp", "")), str(e.get("event_id", ""))))
    return unread


def read_status_snapshot(root: Path) -> Dict[str, Any]:
    """Assemble a consolidated strictly read-only status snapshot for root.

    Args:
        root: Canonical MAGI_0 root directory.

    Returns:
        Dict[str, Any]: Consolidated status, seat/claim counts, collisions, and STOP state.
    """
    now = magi.utc_now()
    stop_active = is_room_stopped(root)
    seats = read_seats(root, now=now)
    claims = read_active_claims(root, now=now)
    collisions: List[Dict[str, Any]] = []
    for idx, claim_a in enumerate(claims):
        for claim_b in claims[idx + 1 :]:
            if claim_a["seat"] != claim_b["seat"] and magi.paths_overlap(
                str(claim_a["path"]), str(claim_b["path"])
            ):
                collisions.append(
                    {
                        "seat_a": claim_a["seat"],
                        "path_a": claim_a["path"],
                        "seat_b": claim_b["seat"],
                        "path_b": claim_b["path"],
                    }
                )
    active_count = sum(1 for s in seats if s["status"] == "active")
    stale_count = sum(1 for s in seats if s["status"] == "stale")
    return {
        "ok": (not stop_active) and len(collisions) == 0,
        "checked_at": magi.utc_iso(now),
        "stop_active": stop_active,
        "stop_status": "STOP_ACTIVE" if stop_active else "running",
        "active_seats": active_count,
        "stale_seats": stale_count,
        "active_claims": len(claims),
        "claim_collisions": collisions,
        "seats": seats,
        "claims": claims,
    }


# ------------------------------------------------------------------------------
# MAGI_0 MCP Server Implementation
# ------------------------------------------------------------------------------
class Magi0McpServer:
    """Zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0 personal fleets."""

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        """Initialize the MAGI_0 MCP server anchored to a validated root directory.

        Args:
            root_dir: Optional MAGI_0 workspace root; defaults to script directory.

        Raises:
            ValueError: If root_dir is missing, not a directory, or a symlink.
        """
        self.root_dir: Path = validate_root_dir(root_dir or SCRIPT_ROOT)
        self.resources: List[Dict[str, Any]] = [
            {
                "uri": "magi0://seats",
                "name": "MAGI_0 Seats",
                "description": "Read-only 32-seat presence grid snapshot (excluding token hashes).",
                "mimeType": "application/json",
            },
            {
                "uri": "magi0://claims",
                "name": "MAGI_0 Active Claims",
                "description": "Read-only list of active, non-expired file claims across seats.",
                "mimeType": "application/json",
            },
            {
                "uri": "magi0://handoff",
                "name": "MAGI_0 Master Handoff",
                "description": "Current MASTER_HANDOFF.md snapshot for this personal fleet.",
                "mimeType": "text/markdown",
            },
            {
                "uri": "magi0://room",
                "name": "MAGI_0 Room Feed",
                "description": "Chronological feed of recent sanitized messages across all seats.",
                "mimeType": "application/json",
            },
        ]
        self.tools: List[Dict[str, Any]] = [
            {
                "name": "magi0_status",
                "description": (
                    "Return consolidated read-only MAGI_0 fleet health, STOP latch state, "
                    "seat counts, active claims, and collision checks."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "magi0_who",
                "description": (
                    "List all occupied seats in the 32-seat MAGI_0 grid with live staleness "
                    "(read-only; fails closed on comms/STOP)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "magi0_claims",
                "description": (
                    "List all active, non-expired file claims across non-stale seats "
                    "(read-only; fails closed on comms/STOP)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
            {
                "name": "magi0_inbox_peek",
                "description": (
                    "Peek unread messages addressed to a seat (1..32) or 'all' without "
                    "advancing cursor.json (read-only; fails closed on comms/STOP)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "seat": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 32,
                            "description": "Target seat number (1..32).",
                        }
                    },
                    "required": ["seat"],
                    "additionalProperties": False,
                },
                "annotations": dict(READ_ONLY_ANNOTATIONS),
            },
        ]
        self._tool_names: Set[str] = {t["name"] for t in self.tools}

    # --------------------------------------------------------------------------
    # Resource Handlers
    # --------------------------------------------------------------------------
    def read_resource(self, uri: str) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
        """Serve an MCP resources/read request for a known magi0:// URI.

        Fails closed whenever comms/STOP is active.

        Args:
            uri: Requested resource URI.

        Returns:
            Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
                (result_payload, None) on success, or (None, (err_code, err_msg)).
        """
        if is_room_stopped(self.root_dir):
            return None, (
                ERR_INTERNAL,
                "STOP_ACTIVE: comms/STOP exists; resource reads are halted.",
            )

        if uri == "magi0://seats":
            text = json.dumps(read_seats(self.root_dir), indent=2, sort_keys=True)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}, None

        if uri == "magi0://claims":
            text = json.dumps(read_active_claims(self.root_dir), indent=2, sort_keys=True)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}, None

        if uri == "magi0://handoff":
            handoff_path = self.root_dir / "MASTER_HANDOFF.md"
            if _has_symlink_in_chain(handoff_path, self.root_dir):
                return None, (ERR_INTERNAL, "Security error: MASTER_HANDOFF.md is symlinked.")
            text = _read_text_contained(handoff_path, self.root_dir, MAX_HANDOFF_BYTES)
            if text is None:
                text = ""
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}, None

        if uri == "magi0://room":
            text = json.dumps(read_room_messages(self.root_dir), indent=2, sort_keys=True)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}, None

        return None, (ERR_INVALID_PARAMS, f"Unknown resource URI: {uri!r}")

    # --------------------------------------------------------------------------
    # Tool Handlers
    # --------------------------------------------------------------------------
    def _tool_status(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Handle magi0_status tool call (always callable to inspect STOP state)."""
        if arguments:
            return {"ok": False, "error": "magi0_status accepts no arguments."}, True
        snapshot = read_status_snapshot(self.root_dir)
        return snapshot, False

    def _tool_who(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Handle magi0_who tool call."""
        if arguments:
            return {"ok": False, "error": "magi0_who accepts no arguments."}, True
        seats = read_seats(self.root_dir)
        return {"ok": True, "count": len(seats), "seats": seats}, False

    def _tool_claims(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Handle magi0_claims tool call."""
        if arguments:
            return {"ok": False, "error": "magi0_claims accepts no arguments."}, True
        claims = read_active_claims(self.root_dir)
        return {"ok": True, "count": len(claims), "claims": claims}, False

    def _tool_inbox_peek(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Handle magi0_inbox_peek tool call with strict integer seat validation."""
        unknown = set(arguments.keys()) - {"seat"}
        if unknown:
            return {"ok": False, "error": f"Unexpected argument(s): {sorted(unknown)}"}, True
        seat_val = arguments.get("seat")
        # Reject booleans explicitly because bool is a subclass of int in Python.
        if isinstance(seat_val, bool) or not isinstance(seat_val, int):
            return {"ok": False, "error": "Argument 'seat' must be an integer 1..32."}, True
        if seat_val not in magi.SEAT_NUMBERS:
            return {"ok": False, "error": f"Argument 'seat' out of range (1..32): {seat_val}"}, True
        messages = read_inbox_peek(self.root_dir, seat_val)
        return {
            "ok": True,
            "seat": seat_val,
            "unread_count": len(messages),
            "messages": messages,
        }, False

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Dispatch an MCP tools/call invocation with fail-closed comms/STOP guard.

        Args:
            name: Tool name.
            arguments: Optional argument dictionary.

        Returns:
            Dict[str, Any]: MCP CallToolResult object.
        """
        args = arguments if arguments is not None else {}
        handlers = {
            "magi0_status": self._tool_status,
            "magi0_who": self._tool_who,
            "magi0_claims": self._tool_claims,
            "magi0_inbox_peek": self._tool_inbox_peek,
        }
        handler = handlers[name]

        # Operational tools fail closed on comms/STOP; magi0_status reports stop_active.
        if name != "magi0_status" and is_room_stopped(self.root_dir):
            data = _stop_refusal_payload()
            is_error = True
        else:
            try:
                data, is_error = handler(args)
            except (ValueError, OSError) as exc:
                data = {"ok": False, "error": str(exc)}
                is_error = True

        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(data, indent=2, sort_keys=True),
                }
            ],
            "isError": is_error,
        }

    # --------------------------------------------------------------------------
    # JSON-RPC 2.0 Dispatcher & Stdio Transport
    # --------------------------------------------------------------------------
    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> Dict[str, Any]:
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
        """Process one decoded JSON-RPC 2.0 message object.

        Notifications (messages lacking an ``id`` key) return ``None``.

        Args:
            message: Decoded JSON value.

        Returns:
            Optional[Dict[str, Any]]: JSON-RPC response dict or None.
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

        if is_notification:
            return None

        if method == "initialize":
            client_ver = params.get("protocolVersion")
            proto_ver = (
                client_ver
                if isinstance(client_ver, str) and client_ver.strip()
                else DEFAULT_PROTOCOL_VERSION
            )
            return self._result_response(
                req_id,
                {
                    "protocolVersion": proto_ver,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            )

        if method == "ping":
            return self._result_response(req_id, {})

        if method == "resources/list":
            return self._result_response(req_id, {"resources": self.resources})

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri.strip():
                return self._error_response(req_id, ERR_INVALID_PARAMS, "Missing resource 'uri'.")
            res, err = self.read_resource(uri.strip())
            if err is not None:
                return self._error_response(req_id, err[0], err[1])
            assert res is not None
            return self._result_response(req_id, res)

        if method == "tools/list":
            return self._result_response(req_id, {"tools": self.tools})

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            if not isinstance(tool_name, str) or tool_name not in self._tool_names:
                return self._error_response(
                    req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"
                )
            if not isinstance(tool_args, dict):
                return self._error_response(
                    req_id, ERR_INVALID_PARAMS, "Tool arguments must be a JSON object."
                )
            return self._result_response(req_id, self.call_tool(tool_name, tool_args))

        return self._error_response(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def serve_streams(self, stdin: IO[str], stdout: IO[str]) -> int:
        """Serve newline-delimited JSON-RPC 2.0 messages until EOF.

        Args:
            stdin: Input stream yielding one JSON-RPC message per line.
            stdout: Output stream for JSON-RPC response lines.

        Returns:
            int: 0 on clean EOF.
        """
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                decoded = json.loads(line)
            except ValueError:
                resp = self._error_response(None, ERR_PARSE, "Parse error: invalid JSON.")
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()
                continue

            resp = self.handle_message(decoded)
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()
        return 0


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    """Parse CLI options and start the MAGI_0 MCP stdio server.

    Args:
        argv: Optional CLI argument list.

    Returns:
        int: 0 on clean shutdown, 1 on startup validation failure.
    """
    parser = argparse.ArgumentParser(
        prog="mcp_server.py",
        description="Zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_0.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Optional path to a MAGI_0 directory (defaults to MAGI0_ROOT env or script dir).",
    )
    args = parser.parse_args(argv)

    env_root = os.environ.get("MAGI0_ROOT")
    selected_root = args.root if args.root is not None else (Path(env_root) if env_root else None)

    try:
        server = Magi0McpServer(root_dir=selected_root)
    except ValueError as exc:
        print(f"magi0-solo-mcp startup error: {exc}", file=sys.stderr)
        return 1

    return server.serve_streams(sys.stdin, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
