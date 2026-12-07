#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - COMPATIBILITY SHIM FOR CANONICAL STDLIB STDIO MCP SERVER
# ==============================================================================
# PROGRAM:       magi_1/magi_mcp.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Backwards-compatible 4-tool stdio MCP shim delegating all
#                room-state reading, path-traversal/symlink guards, and
#                fail-closed comms/STOP enforcement to the canonical server
#                in magi_1/mcp_server.py. New integrations should invoke
#                magi_1/mcp_server.py directly.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial zero-dependency stdio MCP server for MAGI_1.
#   2026-12-07  Magi 2  Unified shared logic into magi_1/mcp_server.py and
#                       retained magi_mcp.py as a documented compatibility shim.
# ==============================================================================

"""Backwards-compatible 4-tool stdio MCP shim for MAGI_1 rooms.

Canonical Entrypoint
--------------------
New MCP client configurations (Claude Code, Codex CLI, Cursor, VS Code,
Antigravity) should point directly at ``magi_1/mcp_server.py``, which exposes
all 6 read-only MAGI_1 tools (``magi_status``, ``magi_who``, ``magi_claims``,
``magi_check_claim``, ``magi_inbox_peek``, and ``magi_check_static``).

This module remains supported as a lightweight compatibility alias for
existing ``--room`` integrations and unit tests expecting the original 4-tool
pure-Python surface (``magi_room_status``, ``magi_who``, ``magi_claims``,
``magi_check_claim``). All room readers, path/symlink guards, and
``comms/STOP`` checks are imported directly from ``mcp_server.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, TextIO

# Ensure sibling canonical module mcp_server.py is importable from any CWD.
_MAGI1_DIR: Path = Path(__file__).resolve().parent
if str(_MAGI1_DIR) not in sys.path:
    sys.path.insert(0, str(_MAGI1_DIR))

from mcp_server import (  # noqa: E402
    DEFAULT_IDLE_TIMEOUT_MINUTES,
    ERR_INTERNAL as JSONRPC_INTERNAL_ERROR,
    ERR_INVALID_PARAMS as JSONRPC_INVALID_PARAMS,
    ERR_INVALID_REQUEST as JSONRPC_INVALID_REQUEST,
    ERR_METHOD_NOT_FOUND as JSONRPC_METHOD_NOT_FOUND,
    ERR_PARSE as JSONRPC_PARSE_ERROR,
    MAX_READ_BYTES,
    SENSITIVE_TOP_LEVEL_PREFIXES,
    SERVER_NAME,
    SERVER_VERSION,
    VALID_WORK_MODES,
    WINDOWS_DRIVE_RE,
    _readonly_annotations,
    assert_no_symlink_in_chain,
    collect_active_claims,
    collect_active_seats,
    get_room_mode,
    is_room_stopped,
    is_seat_stale,
    load_blocked_handles,
    load_room_config,
    normalize_rel_path,
    parse_iso,
    paths_overlap,
    read_json_safe,
    seat_prefix_of,
    utc_now,
)

# ------------------------------------------------------------------------------
# Legacy 4-Tool Compatibility Definitions (Annotated Read-Only + Strict Schemas)
# ------------------------------------------------------------------------------
# Supported MCP protocol revision negotiated by this compatibility shim.
MCP_PROTOCOL_VERSION: str = "2024-11-05"

# Legacy 4-tool MCP surface preserved for backwards compatibility.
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
        "annotations": _readonly_annotations("MAGI Room Status"),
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
        "annotations": _readonly_annotations("MAGI Who (Seats)"),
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
        "annotations": _readonly_annotations("MAGI Active Claims"),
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
        "annotations": _readonly_annotations("MAGI Check Claim"),
    },
]

# Lookup map from tool name to its schema definition for fast validation.
TOOL_SCHEMA_MAP: Dict[str, Dict[str, Any]] = {
    tool["name"]: tool for tool in TOOL_DEFINITIONS
}


# ------------------------------------------------------------------------------
# Compatibility Tool Handlers & JSON-RPC 2.0 Dispatcher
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
    """Validate arguments and execute one of the four compatibility MCP tools.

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

    # Step 3: Check emergency STOP brake status via canonical mcp_server helper.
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


def _jsonrpc_error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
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
    """Parse CLI arguments and start the compatibility MAGI_1 stdio MCP shim.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(
        description="Backwards-compatible stdio MCP shim for MAGI_1 (canonical: magi_1/mcp_server.py)."
    )
    parser.add_argument(
        "--room",
        "--root",
        dest="room",
        default=None,
        help="Path to the MAGI_1 room directory (defaults to MAGI_ROOM env or script dir).",
    )
    args = parser.parse_args(argv)
    room_root = resolve_room_root(args.room)
    return serve_stdio(room_root)


if __name__ == "__main__":
    raise SystemExit(main())
