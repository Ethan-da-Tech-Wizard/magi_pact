#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - MODEL CONTEXT PROTOCOL (MCP) STDIO SERVER
# ==============================================================================
# PROGRAM:       magi_1/mcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-06
# PURPOSE:       Zero-dependency Python 3.9+ stdlib JSON-RPC 2.0 MCP stdio
#                server exposing read-only MAGI_1 coordination tools
#                (magi_who, magi_claims, magi_inbox_peek, magi_check_static,
#                magi_status) for Claude Code, Cursor, Codex, and VS Code
#                native subagents with strict root containment.
#
# CHANGE HISTORY:
#   2026-12-06  Magi 6  Initial zero-dependency MCP stdio server with 5
#                       read-only tools, strict root containment, and
#                       MCP ToolAnnotations (readOnlyHint=true).
# ==============================================================================

"""Zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_1 rooms.

Security & Containment
----------------------
- **Read-Only Surface**: Every exposed tool is strictly read-only and annotated
  with MCP ``ToolAnnotations`` (``readOnlyHint: true``, ``destructiveHint: false``,
  ``idempotentHint: true``, ``openWorldHint: false``).
- **Strict Root Containment**: Tool execution resolves ``magi.py`` and
  ``check_magi1.py`` strictly inside the validated MAGI_1 root directory,
  rejecting symlinks and path traversal escapes.
- **No Shell Execution**: Subprocesses always run with ``shell=False``,
  explicit argument lists, validated inputs, and bounded timeouts.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Tuple

# ------------------------------------------------------------------------------
# Protocol Constants & Validation Rules
# ------------------------------------------------------------------------------
# Default MCP protocol version advertised during initialize handshake.
DEFAULT_PROTOCOL_VERSION: str = "2025-03-26"

# Server identity metadata returned in MCP initialize responses.
SERVER_NAME: str = "magi-pact-mcp"
SERVER_VERSION: str = "1.0.0"

# Supported JSON-RPC 2.0 version tag.
JSONRPC_VERSION: str = "2.0"

# Standard JSON-RPC 2.0 error codes used for malformed or invalid requests.
ERR_PARSE: int = -32700
ERR_INVALID_REQUEST: int = -32600
ERR_METHOD_NOT_FOUND: int = -32601
ERR_INVALID_PARAMS: int = -32602
ERR_INTERNAL: int = -32603

# Strict seat identifier pattern preventing CLI flag injection or traversal.
SEAT_ID_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Bounded subprocess timeout (seconds) to prevent hung MCP tool calls.
DEFAULT_TOOL_TIMEOUT_SECONDS: int = 30

# Canonical MAGI_1 root directory (directory containing this server script).
DEFAULT_ROOT_DIR: Path = Path(__file__).resolve().parent


# ------------------------------------------------------------------------------
# Root Containment & Safe Subprocess Helpers
# ------------------------------------------------------------------------------
def validate_root_dir(root_dir: Path) -> Path:
    """Validate that the MAGI_1 root directory exists and is not a symlink.

    Args:
        root_dir: Candidate MAGI_1 room root directory.

    Returns:
        Path: Resolved canonical directory path.

    Raises:
        ValueError: If root_dir is a symlink, missing, or not a directory.
    """
    # Refuse symlinks at the root boundary so targets cannot be redirected.
    if root_dir.is_symlink():
        raise ValueError("Refusing symlinked MAGI_1 root directory.")
    resolved = root_dir.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError("MAGI_1 root directory does not exist or is not a directory.")
    return resolved


def resolve_contained_script(root_dir: Path, script_name: str) -> Path:
    """Resolve a whitelisted MAGI_1 script strictly inside root_dir.

    Args:
        root_dir: Validated canonical MAGI_1 root directory.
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
        raise ValueError(f"Script path escapes MAGI_1 root: {script_name}") from exc

    if not resolved_script.is_file():
        raise ValueError(f"Required MAGI_1 script not found: {script_name}")
    return resolved_script


def run_contained_script(
    root_dir: Path,
    script_name: str,
    args: List[str],
    timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> Tuple[int, str, str]:
    """Execute a contained MAGI_1 Python script safely without a shell.

    Args:
        root_dir: Validated canonical MAGI_1 root directory.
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
# Tool Definitions & Read-Only Handlers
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


def build_tool_specs() -> List[Dict[str, Any]]:
    """Return the MCP tools/list specification for all 5 safe MAGI_1 tools.

    Returns:
        List[Dict[str, Any]]: List of MCP Tool definitions with schemas and annotations.
    """
    return [
        {
            "name": "magi_who",
            "description": "List all active and released MAGI_1 seats in the room (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Who (Seats)"),
        },
        {
            "name": "magi_claims",
            "description": "List all active file and folder claims across all MAGI_1 seats (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Active Claims"),
        },
        {
            "name": "magi_inbox_peek",
            "description": "Peek at MAGI_1 inbox messages without acknowledging or mutating cursors (read-only).",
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
        {
            "name": "magi_check_static",
            "description": "Run the MAGI_1 static verification gate (Rule 16, collisions, handoff budget, PII/secrets, threats/YARA) without executing tests.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Static Gate"),
        },
        {
            "name": "magi_status",
            "description": "Return a consolidated read-only snapshot of MAGI_1 mode, doctor health, seats, claims, and STOP state.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": _readonly_annotations("MAGI Room Status"),
        },
    ]


class MagiMcpServer:
    """Zero-dependency JSON-RPC 2.0 MCP stdio server for a MAGI_1 room."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
    ) -> None:
        """Initialize the MCP server bound to a validated MAGI_1 room root.

        Args:
            root_dir: Optional path to the MAGI_1 directory (defaults to script dir).
            timeout_seconds: Subprocess timeout in seconds for each tool invocation.
        """
        self.root_dir: Path = validate_root_dir(
            root_dir if root_dir is not None else DEFAULT_ROOT_DIR
        )
        self.timeout_seconds: int = timeout_seconds
        self.tools: List[Dict[str, Any]] = build_tool_specs()
        self._tool_names: set[str] = {tool["name"] for tool in self.tools}

    # --------------------------------------------------------------------------
    # Individual Read-Only Tool Implementations
    # --------------------------------------------------------------------------
    def _tool_magi_who(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Run ``magi.py who --json`` and return parsed seat information."""
        if arguments:
            return {"error": "magi_who accepts no arguments."}, True
        rc, stdout, stderr = run_contained_script(
            self.root_dir, "magi.py", ["who", "--json"], self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
            "returncode": rc,
            "seats": _parse_json_or_raw(stdout),
        }
        if stderr:
            payload["stderr"] = stderr
        return payload, rc != 0

    def _tool_magi_claims(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Run ``magi.py claims --json`` and return parsed active claim data."""
        if arguments:
            return {"error": "magi_claims accepts no arguments."}, True
        rc, stdout, stderr = run_contained_script(
            self.root_dir, "magi.py", ["claims", "--json"], self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
            "returncode": rc,
            "claims": _parse_json_or_raw(stdout),
        }
        if stderr:
            payload["stderr"] = stderr
        return payload, rc != 0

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

        rc, stdout, stderr = run_contained_script(
            self.root_dir, "magi.py", cli_args, self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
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
        """Run ``check_magi1.py --skip-tests`` and return static gate status."""
        if arguments:
            return {"error": "magi_check_static accepts no arguments."}, True
        rc, stdout, stderr = run_contained_script(
            self.root_dir, "check_magi1.py", ["--skip-tests"], self.timeout_seconds
        )
        payload: Dict[str, Any] = {
            "ok": rc == 0,
            "returncode": rc,
            "output": stdout,
        }
        if stderr:
            payload["stderr"] = stderr
        return payload, rc != 0

    def _tool_magi_status(self, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Collect a consolidated read-only status snapshot of the MAGI_1 room."""
        if arguments:
            return {"error": "magi_status accepts no arguments."}, True

        # Query mode, doctor, who, and claims via contained read-only invocations.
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

        # Check emergency STOP file existence safely without following symlinks.
        stop_file = self.root_dir / "comms" / "STOP"
        stop_active = stop_file.exists() and not stop_file.is_symlink()

        seats_data = _parse_json_or_raw(who_out)
        claims_data = _parse_json_or_raw(claims_out)
        overall_ok = mode_rc == 0 and doc_rc == 0 and who_rc == 0 and claims_rc == 0

        payload: Dict[str, Any] = {
            "ok": overall_ok,
            "mode_output": mode_out,
            "doctor_ok": doc_rc == 0,
            "doctor_output": doc_out,
            "stop_active": stop_active,
            "seats": seats_data,
            "claims": claims_data,
        }
        if mode_err or doc_err:
            payload["stderr"] = "\n".join(x for x in (mode_err, doc_err) if x)
        return payload, not overall_ok

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Dispatch an MCP tools/call invocation to the matching read-only handler.

        Args:
            name: Tool name requested by the MCP client.
            arguments: Optional dictionary of tool arguments.

        Returns:
            Dict[str, Any]: MCP CallToolResult object with content list and isError flag.
        """
        args = arguments if arguments is not None else {}
        handlers = {
            "magi_who": self._tool_magi_who,
            "magi_claims": self._tool_magi_claims,
            "magi_inbox_peek": self._tool_magi_inbox_peek,
            "magi_check_static": self._tool_magi_check_static,
            "magi_status": self._tool_magi_status,
        }
        handler = handlers[name]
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
                    "capabilities": {"tools": {"listChanged": False}},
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
    """Parse CLI options and start the MAGI_1 MCP stdio server.

    Args:
        argv: Optional argument list (defaults to sys.argv[1:]).

    Returns:
        int: 0 on clean shutdown, 1 on startup validation failure.
    """
    parser = argparse.ArgumentParser(
        description="Zero-dependency JSON-RPC 2.0 MCP stdio server for MAGI_1."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Optional path to a MAGI_1 room directory (defaults to this script's folder).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TOOL_TIMEOUT_SECONDS,
        help="Subprocess timeout in seconds per tool call (default: 30).",
    )
    args = parser.parse_args(argv)

    try:
        server = MagiMcpServer(root_dir=args.root, timeout_seconds=args.timeout)
    except ValueError as exc:
        print(f"magi-pact-mcp startup error: {exc}", file=sys.stderr)
        return 1

    return server.serve_streams(sys.stdin, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
