#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - UNIT TESTS FOR MCP STDIO SERVER
# ==============================================================================
# PROGRAM:       magi_1/test_mcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-06
# PURPOSE:       Stdlib unittest suite verifying magi_1/mcp_server.py over
#                JSON-RPC 2.0 stdio (initialize, tools/list with readOnlyHint
#                ToolAnnotations, tools/call for all 5 safe read-only tools,
#                strict root containment, and protocol error handling).
#
# CHANGE HISTORY:
#   2026-12-06  Magi 6  Initial stdio JSON-RPC 2.0 test suite for mcp_server.py.
# ==============================================================================

"""Unit tests for the zero-dependency MAGI_1 MCP stdio server.

Coverage
--------
- MCP ``initialize`` handshake, silent ``notifications/initialized``, and ``ping``.
- ``tools/list`` verifying all 5 safe tools carry ``readOnlyHint: true``.
- ``tools/call`` over real stdio subprocess pipes for all 5 read-only tools.
- Fail-closed protocol errors (-32700, -32601, -32602) and seat validation.
- Strict root containment rejecting traversal paths and symlinked scripts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

# Ensure magi_1/ is on sys.path whether invoked from repo root or magi_1/.
MAGI1_DIR: Path = Path(__file__).resolve().parent
if str(MAGI1_DIR) not in sys.path:
    sys.path.insert(0, str(MAGI1_DIR))

import mcp_server  # noqa: E402

# Canonical set of 7 safe read-only MCP tools exposed by mcp_server.py.
EXPECTED_TOOLS = {
    "magi_status",
    "magi_who",
    "magi_claims",
    "magi_check_claim",
    "magi_inbox_peek",
    "magi_check_static",
    "magi_resources",
}


# ------------------------------------------------------------------------------
# Stdio Subprocess Harness
# ------------------------------------------------------------------------------
def run_stdio_session(
    messages: List[str], root_dir: Path = MAGI1_DIR
) -> List[Dict[str, Any]]:
    """Spawn mcp_server.py over real stdio pipes and return decoded JSON-RPC replies.

    Args:
        messages: Raw newline-delimited JSON-RPC request strings to feed on stdin.
        root_dir: MAGI_1 room directory passed via --root.

    Returns:
        List[Dict[str, Any]]: Decoded JSON-RPC response objects emitted on stdout.
    """
    # Join all newline-delimited JSON-RPC messages with a trailing newline.
    payload = "\n".join(messages) + "\n"
    # Launch mcp_server.py with -B (no bytecode writes) and explicit UTF-8 pipes.
    proc = subprocess.run(
        [sys.executable, "-B", str(MAGI1_DIR / "mcp_server.py"), "--root", str(root_dir)],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    # Fail fast with stderr diagnostics if the MCP stdio server exits non-zero.
    if proc.returncode != 0:
        raise AssertionError(
            f"mcp_server.py exited {proc.returncode}; stderr={proc.stderr!r}"
        )
    # Parse each non-empty stdout line as a JSON-RPC 2.0 response object.
    responses: List[Dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            responses.append(json.loads(stripped))
    return responses


# ------------------------------------------------------------------------------
# End-to-End JSON-RPC 2.0 Stdio Test Cases
# ------------------------------------------------------------------------------
class TestMagiMcpServerStdio(unittest.TestCase):
    """End-to-end JSON-RPC 2.0 stdio tests for magi_1/mcp_server.py."""

    def test_initialize_notification_ping_and_tools_list(self) -> None:
        """Verify MCP initialize, silent notification, ping, and readOnlyHint annotations."""
        # Build a standard MCP client startup sequence over stdio.
        reqs = [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "0.1.0"},
                    },
                }
            ),
            # Notifications omit 'id' and must not emit any stdout response.
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            # Ping verifies transport liveness after initialization.
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            # List all tools exposed by the server.
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        ]
        # Expect exactly 3 replies because the notification produces no output.
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 3)

        # Verify initialize response metadata, capabilities, and protocol version.
        init_res = replies[0]
        self.assertEqual(init_res["id"], 1)
        self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "magi-pact-mcp")
        self.assertIn("tools", init_res["result"]["capabilities"])

        # Verify ping returns an empty JSON object per MCP specification.
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

        # Verify all 5 expected tools exist with strict read-only ToolAnnotations.
        tools = replies[2]["result"]["tools"]
        tool_names = {tool["name"] for tool in tools}
        self.assertEqual(tool_names, EXPECTED_TOOLS)
        for tool in tools:
            annotations = tool.get("annotations", {})
            self.assertTrue(annotations.get("readOnlyHint"), tool["name"])
            self.assertFalse(annotations.get("destructiveHint"), tool["name"])
            self.assertTrue(annotations.get("idempotentHint"), tool["name"])
            self.assertFalse(annotations.get("openWorldHint"), tool["name"])

    def test_tools_call_all_seven_safe_tools_over_stdio(self) -> None:
        """Invoke all 7 read-only tools over stdio and validate structured JSON replies."""
        # Queue one JSON-RPC tools/call request for each of the 7 safe tools.
        reqs = [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "magi_who", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "magi_claims", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "magi_inbox_peek", "arguments": {"seat": "alice-1"}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "tools/call",
                    "params": {"name": "magi_check_static", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 14,
                    "method": "tools/call",
                    "params": {"name": "magi_status", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 15,
                    "method": "tools/call",
                    "params": {
                        "name": "magi_check_claim",
                        "arguments": {"path": "workspace/example.py"},
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 16,
                    "method": "tools/call",
                    "params": {"name": "magi_resources", "arguments": {}},
                }
            ),
        ]
        # Execute all 7 tool calls in a single stdio session.
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 7)

        # Index results by JSON-RPC request ID for clean assertions.
        by_id = {reply["id"]: reply["result"] for reply in replies}

        # Verify magi_who succeeds and returns a seats field.
        who_data = json.loads(by_id[10]["content"][0]["text"])
        self.assertFalse(by_id[10]["isError"])
        self.assertTrue(who_data["ok"])
        self.assertIn("seats", who_data)

        # Verify magi_claims succeeds and returns a claims field.
        claims_data = json.loads(by_id[11]["content"][0]["text"])
        self.assertFalse(by_id[11]["isError"])
        self.assertTrue(claims_data["ok"])
        self.assertIn("claims", claims_data)

        # Verify magi_inbox_peek echoes seat and returns structured output safely.
        inbox_data = json.loads(by_id[12]["content"][0]["text"])
        self.assertEqual(inbox_data["seat"], "alice-1")
        self.assertIn("returncode", inbox_data)

        # Verify magi_check_static passes Rule 16 and all static gates cleanly.
        static_data = json.loads(by_id[13]["content"][0]["text"])
        self.assertFalse(by_id[13]["isError"])
        self.assertTrue(static_data["ok"])
        self.assertIn("[PASS] Rule 16", static_data["output"])

        # Verify magi_status aggregates mode, doctor health, and STOP state.
        status_data = json.loads(by_id[14]["content"][0]["text"])
        self.assertFalse(by_id[14]["isError"])
        self.assertTrue(status_data["ok"])
        self.assertTrue(status_data["doctor_ok"])
        self.assertIn("stop_active", status_data)
        self.assertIn("stopped", status_data)

        # Verify magi_check_claim reports free/claimed status safely.
        check_data = json.loads(by_id[15]["content"][0]["text"])
        self.assertFalse(by_id[15]["isError"])
        self.assertTrue(check_data["ok"])
        self.assertEqual(check_data["status"], "free")

        # Verify magi_resources returns active leases and sequence watermarks read-only.
        # Both leases and sequences dictionaries must always be present in the JSON payload.
        res_data = json.loads(by_id[16]["content"][0]["text"])
        self.assertFalse(by_id[16]["isError"])
        self.assertTrue(res_data["ok"])
        # Confirm top-level resource and sequence containers are returned.
        self.assertIn("leases", res_data)
        self.assertIn("sequences", res_data)
        self.assertIn("active_lease_count", res_data)
        self.assertIn("sequence_count", res_data)

    def test_comms_stop_fail_closed_and_path_traversal_guard(self) -> None:
        """Verify comms/STOP refuses operational tools fail-closed while magi_status reports STOP."""
        # Create an isolated temporary MAGI_1 room containing an active comms/STOP brake.
        with tempfile.TemporaryDirectory() as tmp:
            room = Path(tmp)
            # Populate comms/STOP to trigger the emergency fail-closed halt.
            (room / "comms").mkdir(parents=True, exist_ok=True)
            (room / "comms" / "STOP").write_text("halt\n", encoding="utf-8")

            # Queue status plus two operational tools that must refuse under STOP.
            reqs = [
                # Status remains readable so clients can inspect STOP state.
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 30,
                        "method": "tools/call",
                        "params": {"name": "magi_status", "arguments": {}},
                    }
                ),
                # Operational seat listing must fail closed when STOP exists.
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 31,
                        "method": "tools/call",
                        "params": {"name": "magi_who", "arguments": {}},
                    }
                ),
                # Claim collision checks must also fail closed when STOP exists.
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 32,
                        "method": "tools/call",
                        "params": {
                            "name": "magi_check_claim",
                            "arguments": {"path": "workspace/app.py"},
                        },
                    }
                ),
            ]
            # Execute the stdio session against the temporary halted room.
            replies = run_stdio_session(reqs, root_dir=room)
            self.assertEqual(len(replies), 3)

            # magi_status remains readable and reports STOP_ACTIVE explicitly.
            status_data = json.loads(replies[0]["result"]["content"][0]["text"])
            self.assertFalse(replies[0]["result"]["isError"])
            self.assertTrue(status_data["stop_active"])
            self.assertTrue(status_data["stopped"])
            self.assertEqual(status_data["stop_status"], "STOP_ACTIVE")

            # Operational tools refuse fail-closed with STOP_ACTIVE.
            for reply in replies[1:]:
                self.assertTrue(reply["result"]["isError"])
                err_data = json.loads(reply["result"]["content"][0]["text"])
                self.assertEqual(err_data["error"], "STOP_ACTIVE")
                self.assertTrue(err_data["stopped"])

            # Clear STOP and confirm traversal path is rejected with INVALID_PATH.
            (room / "comms" / "STOP").unlink()
            # Attempt a parent-directory traversal outside the MAGI_1 room root.
            bad_req = [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 33,
                        "method": "tools/call",
                        "params": {
                            "name": "magi_check_claim",
                            "arguments": {"path": "../etc/passwd"},
                        },
                    }
                )
            ]
            # Verify traversal fails closed with isError=True and INVALID_PATH.
            bad_replies = run_stdio_session(bad_req, root_dir=room)
            self.assertTrue(bad_replies[0]["result"]["isError"])
            bad_data = json.loads(bad_replies[0]["result"]["content"][0]["text"])
            self.assertEqual(bad_data["error"], "INVALID_PATH")

    def test_protocol_errors_and_seat_injection_rejection(self) -> None:
        """Reject malformed JSON, unknown methods, unknown tools, and flag-injected seats."""
        # Exercise each error branch over a live stdio session.
        reqs = [
            # Malformed JSON must return JSON-RPC Parse Error (-32700).
            "{not valid json",
            # Unrecognized method must return Method Not Found (-32601).
            json.dumps({"jsonrpc": "2.0", "id": 20, "method": "unknown/method"}),
            # Unknown tool name must return Invalid Params (-32602).
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 21,
                    "method": "tools/call",
                    "params": {"name": "magi_nonexistent", "arguments": {}},
                }
            ),
            # Leading hyphen seat value simulates CLI flag injection (--all).
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 22,
                    "method": "tools/call",
                    "params": {"name": "magi_inbox_peek", "arguments": {"seat": "--all"}},
                }
            ),
        ]
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 4)

        # Assert exact JSON-RPC 2.0 error codes for malformed/invalid requests.
        self.assertEqual(replies[0]["error"]["code"], mcp_server.ERR_PARSE)
        self.assertEqual(replies[1]["error"]["code"], mcp_server.ERR_METHOD_NOT_FOUND)
        self.assertEqual(replies[2]["error"]["code"], mcp_server.ERR_INVALID_PARAMS)

        # Flag injection in seat argument must fail closed with isError=True.
        self.assertTrue(replies[3]["result"]["isError"])
        err_payload = json.loads(replies[3]["result"]["content"][0]["text"])
        self.assertIn("Invalid seat ID", err_payload["error"])


# ------------------------------------------------------------------------------
# Root Containment Security Unit Tests
# ------------------------------------------------------------------------------
class TestRootContainment(unittest.TestCase):
    """Unit tests enforcing strict MAGI_1 root containment and symlink refusal."""

    def test_rejects_traversal_and_symlink_scripts(self) -> None:
        """Refuse parent traversal names and symlinked scripts inside root_dir."""
        # Parent directory traversal must always be rejected.
        with self.assertRaises(ValueError):
            mcp_server.resolve_contained_script(MAGI1_DIR, "../magi.py")

        # Subdirectory separators must always be rejected for whitelisted scripts.
        with self.assertRaises(ValueError):
            mcp_server.resolve_contained_script(MAGI1_DIR, "sub/magi.py")

        # Verify symlinked script inside a temporary room directory is refused.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            target = tmp_root / "real_target.py"
            target.write_text("# target\n", encoding="utf-8")
            link_path = tmp_root / "magi.py"
            try:
                os.symlink(target, link_path)
            except OSError:
                # Skip only on platforms/policies that disallow symlink creation.
                self.skipTest("Symlink creation not permitted in this environment.")
            with self.assertRaises(ValueError):
                mcp_server.resolve_contained_script(tmp_root, "magi.py")


if __name__ == "__main__":
    unittest.main()
