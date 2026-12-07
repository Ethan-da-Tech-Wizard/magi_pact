#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - UNIT TESTS FOR MCP STDIO SERVER (v2.3.0)
# ==============================================================================
# PROGRAM:       magi_1/test_mcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Stdlib unittest suite verifying magi_1/mcp_server.py v2.3.0
#                over JSON-RPC 2.0 stdio: initialize capabilities (tools +
#                resources), deterministic 11-tool tools/list with readOnlyHint
#                ToolAnnotations, resources/list & resources/read, tools/call
#                structuredContent for all 11 read-only tools, fsmcp symlink
#                and traversal rejection, unified --edition magi_0 support,
#                fail-closed comms/STOP, and protocol error handling.
#
# CHANGE HISTORY:
#   2026-12-06  Magi 6  Initial stdio JSON-RPC 2.0 test suite for mcp_server.py.
#   2026-12-07  Magi 2  Upgraded to v2.3.0: all 11 read-only tools, MCP
#                       resources/list + resources/read, structuredContent,
#                       fsmcp security tests, and --edition magi_0 coverage.
# ==============================================================================

"""Unit tests for the zero-dependency MAGI_0 & MAGI_1 MCP stdio server (v2.3.0).

Coverage
--------
- MCP ``initialize`` handshake (version 2.3.0, ``tools`` & ``resources``),
  silent ``notifications/initialized``, and ``ping``.
- ``tools/list`` verifying all 11 safe tools in deterministic order with
  ``readOnlyHint: true`` ToolAnnotations.
- ``resources/list`` and ``resources/read`` for ``pact://handoff``,
  ``pact://seats``, ``pact://claims``, ``pact://resources``,
  ``pact://sequences``, and ``pact://ddd/contexts``.
- ``tools/call`` over real stdio subprocess pipes verifying both ``content``
  and ``structuredContent`` for all 11 tools.
- Bounded filesystem security (symlink-escape, ``..`` traversal, binary file).
- Unified ``--edition magi_0`` verification against a temporary MAGI_0 room.
- Fail-closed ``comms/STOP``, protocol errors (-32700, -32601, -32602), and
  strict root containment.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure magi_1/ is on sys.path whether invoked from repo root or magi_1/.
MAGI1_DIR: Path = Path(__file__).resolve().parent
if str(MAGI1_DIR) not in sys.path:
    sys.path.insert(0, str(MAGI1_DIR))

import mcp_server  # noqa: E402

# Canonical deterministic order of all 11 safe read-only MCP tools.
EXPECTED_TOOLS_ORDER: List[str] = [
    "magi_status",
    "magi_who",
    "magi_claims",
    "magi_check_claim",
    "magi_inbox_peek",
    "magi_check_static",
    "magi_resources",
    "magi_seq_list",
    "magi_check_ddd",
    "magi_fs_list",
    "magi_fs_read",
]

# Canonical deterministic order of all 6 advertised MCP resource URIs.
EXPECTED_RESOURCE_URIS: List[str] = [
    "pact://handoff",
    "pact://seats",
    "pact://claims",
    "pact://resources",
    "pact://sequences",
    "pact://ddd/contexts",
]


# ------------------------------------------------------------------------------
# Stdio Subprocess & JSON-RPC Helper Functions
# ------------------------------------------------------------------------------
def _rpc(method: str, req_id: Optional[int] = None, params: Optional[Dict[str, Any]] = None) -> str:
    """Serialize a compact JSON-RPC 2.0 request or notification line.

    Args:
        method: JSON-RPC method name.
        req_id: Optional integer request ID (omitted for notifications).
        params: Optional JSON-RPC params dictionary.

    Returns:
        str: Single-line JSON-RPC 2.0 payload string.
    """
    msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        msg["id"] = req_id
    if params is not None:
        msg["params"] = params
    return json.dumps(msg)


def _tool_req(req_id: int, name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
    """Build a JSON-RPC 2.0 ``tools/call`` request string.

    Args:
        req_id: Integer JSON-RPC request ID.
        name: MCP tool name to invoke.
        arguments: Optional dictionary of tool arguments.

    Returns:
        str: Serialized JSON-RPC request line.
    """
    return _rpc("tools/call", req_id, {"name": name, "arguments": arguments or {}})


def run_stdio_session(
    messages: List[str],
    root_dir: Path = MAGI1_DIR,
    edition: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Spawn mcp_server.py over real stdio pipes and return decoded JSON-RPC replies.

    Args:
        messages: Raw newline-delimited JSON-RPC request strings to feed on stdin.
        root_dir: Room directory passed via --root.
        edition: Optional edition flag ('auto', 'magi_0', or 'magi_1').

    Returns:
        List[Dict[str, Any]]: Decoded JSON-RPC response objects emitted on stdout.
    """
    # Join newline-delimited JSON-RPC messages with a trailing newline.
    payload = "\n".join(messages) + "\n"
    cmd = [sys.executable, "-B", str(MAGI1_DIR / "mcp_server.py"), "--root", str(root_dir)]
    if edition is not None:
        cmd.extend(["--edition", edition])

    # Launch mcp_server.py with -B (no bytecode writes) and explicit UTF-8 pipes.
    proc = subprocess.run(
        cmd,
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    # Fail fast with stderr diagnostics if the stdio server exits non-zero.
    if proc.returncode != 0:
        raise AssertionError(
            f"mcp_server.py exited {proc.returncode}; stderr={proc.stderr!r}"
        )
    # Parse each non-empty stdout line as a JSON-RPC 2.0 response dictionary.
    responses: List[Dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            responses.append(json.loads(stripped))
    return responses


def _future_iso(minutes: int = 30) -> str:
    """Return an ISO-8601 UTC timestamp in the future for active test leases.

    Args:
        minutes: Number of minutes ahead of current UTC time.

    Returns:
        str: ISO-8601 formatted UTC timestamp string.
    """
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _now_iso() -> str:
    """Return the current ISO-8601 UTC timestamp for fresh seat presence.

    Returns:
        str: ISO-8601 formatted current UTC timestamp string.
    """
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------------------
# End-to-End JSON-RPC 2.0 Stdio Test Cases
# ------------------------------------------------------------------------------
class TestMagiMcpServerStdio(unittest.TestCase):
    """End-to-end JSON-RPC 2.0 stdio tests for magi_1/mcp_server.py v2.3.0."""

    def test_initialize_notification_ping_tools_and_resources_list(self) -> None:
        """Verify initialize v2.3.0, silent notification, ping, 11 tools, and 6 resources.

        Checks advertised capabilities (tools + resources), deterministic tool
        ordering, strict read-only ToolAnnotations, and resource annotations.
        """
        # Queue standard MCP startup handshake plus tools/list and resources/list.
        reqs = [
            _rpc(
                "initialize",
                1,
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "0.1.0"},
                },
            ),
            # Notifications omit 'id' and must not emit any stdout response.
            _rpc("notifications/initialized"),
            _rpc("ping", 2),
            _rpc("tools/list", 3),
            _rpc("resources/list", 4),
        ]
        # Expect exactly 4 replies because the notification produces no output.
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 4)

        # Verify initialize response metadata, version 2.3.0, and capabilities.
        init_res = replies[0]
        self.assertEqual(init_res["id"], 1)
        self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "magi-pact-mcp")
        self.assertEqual(init_res["result"]["serverInfo"]["version"], "2.3.0")
        self.assertIn("tools", init_res["result"]["capabilities"])
        self.assertIn("resources", init_res["result"]["capabilities"])

        # Verify ping returns an empty JSON object per MCP specification.
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

        # Verify all 11 tools exist in deterministic order with strict read-only annotations.
        tools = replies[2]["result"]["tools"]
        tool_names = [tool["name"] for tool in tools]
        self.assertEqual(tool_names, EXPECTED_TOOLS_ORDER)
        for tool in tools:
            annotations = tool.get("annotations", {})
            self.assertTrue(annotations.get("readOnlyHint"), tool["name"])
            self.assertFalse(annotations.get("destructiveHint"), tool["name"])
            self.assertTrue(annotations.get("idempotentHint"), tool["name"])
            self.assertFalse(annotations.get("openWorldHint"), tool["name"])

        # Verify all 6 MCP resources are advertised with mimeType and annotations.
        resources = replies[3]["result"]["resources"]
        uris = [res["uri"] for res in resources]
        self.assertEqual(uris, EXPECTED_RESOURCE_URIS)
        for res in resources:
            self.assertIn("mimeType", res)
            self.assertIn("annotations", res)
            self.assertEqual(res["annotations"].get("audience"), ["assistant"])

    def test_tools_call_all_seven_core_safe_tools_over_stdio(self) -> None:
        """Invoke all 7 core read-only tools and verify content + structuredContent.

        Ensures backwards compatibility for magi_who, magi_claims,
        magi_inbox_peek, magi_check_static, magi_status, magi_check_claim,
        and magi_resources (leases + sequences + per-seat resources).
        """
        # Queue all 7 core read-only tools in one stdio session.
        reqs = [
            _tool_req(10, "magi_who"),
            _tool_req(11, "magi_claims"),
            _tool_req(12, "magi_inbox_peek", {"seat": "alice-1"}),
            _tool_req(13, "magi_check_static"),
            _tool_req(14, "magi_status"),
            _tool_req(15, "magi_check_claim", {"path": "workspace/example.py"}),
            _tool_req(16, "magi_resources"),
        ]
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 7)
        by_id = {reply["id"]: reply["result"] for reply in replies}

        # Every tool call must provide both text content and structuredContent dict.
        for req_id, result in by_id.items():
            text_data = json.loads(result["content"][0]["text"])
            self.assertEqual(result["structuredContent"], text_data, f"id={req_id}")

        # Verify magi_who succeeds and exposes seats.
        self.assertFalse(by_id[10]["isError"])
        self.assertTrue(by_id[10]["structuredContent"]["ok"])
        self.assertIn("seats", by_id[10]["structuredContent"])

        # Verify magi_claims succeeds and exposes claims.
        self.assertFalse(by_id[11]["isError"])
        self.assertTrue(by_id[11]["structuredContent"]["ok"])
        self.assertIn("claims", by_id[11]["structuredContent"])

        # Verify magi_inbox_peek echoes the requested seat safely.
        self.assertEqual(by_id[12]["structuredContent"]["seat"], "alice-1")
        self.assertIn("returncode", by_id[12]["structuredContent"])

        # Verify magi_check_static passes Rule 16 and all static gates cleanly.
        self.assertFalse(by_id[13]["isError"])
        self.assertTrue(by_id[13]["structuredContent"]["ok"])
        self.assertIn("[PASS] Rule 16", by_id[13]["structuredContent"]["output"])

        # Verify magi_status aggregates edition, doctor health, and STOP state.
        self.assertFalse(by_id[14]["isError"])
        self.assertTrue(by_id[14]["structuredContent"]["ok"])
        self.assertTrue(by_id[14]["structuredContent"]["doctor_ok"])
        self.assertEqual(by_id[14]["structuredContent"]["edition"], "magi_1")

        # Verify magi_check_claim reports free status for an unclaimed workspace path.
        self.assertFalse(by_id[15]["isError"])
        self.assertTrue(by_id[15]["structuredContent"]["ok"])
        self.assertEqual(by_id[15]["structuredContent"]["status"], "free")

        # Verify magi_resources returns active leases, sequence watermarks, and per-seat resources.
        res_data = by_id[16]["structuredContent"]
        self.assertFalse(by_id[16]["isError"])
        self.assertTrue(res_data["ok"])
        # Confirm top-level resource and sequence containers are returned.
        self.assertIn("leases", res_data)
        self.assertIn("sequences", res_data)
        self.assertIn("active_lease_count", res_data)
        self.assertIn("sequence_count", res_data)
        self.assertIn("resources", res_data)

    def test_new_five_tools_and_resources_read_in_isolated_room(self) -> None:
        """Verify resources/read and all 5 new tools in an isolated temporary room.

        Exercises pact://handoff, pact://resources, pact://sequences,
        magi_resources (prefix filter), magi_seq_list, magi_check_ddd
        (exit-code-2 violation), magi_fs_list, and magi_fs_read (line slice).
        """
        with tempfile.TemporaryDirectory() as tmp:
            room = Path(tmp)
            # Step 1: Populate MASTER_HANDOFF.md and an active MAGI_1 seat with leases.
            (room / "MASTER_HANDOFF.md").write_text("# Handoff\nAll green.\n", encoding="utf-8")
            seat_dir = room / "comms" / "seats" / "alice-1"
            seat_dir.mkdir(parents=True, exist_ok=True)
            (seat_dir / "presence.json").write_text(
                json.dumps(
                    {
                        "seat_id": "alice-1",
                        "handle": "alice",
                        "cli": "codex",
                        "host": "workstation",
                        "status": "active",
                        "last_seen": _now_iso(),
                    }
                ),
                encoding="utf-8",
            )
            # Write two active non-file resource reservations for prefix filter testing.
            (seat_dir / "resources.json").write_text(
                json.dumps(
                    {
                        "resources": [
                            {
                                "key": "port:8080",
                                "note": "dev server",
                                "reserved_at": _now_iso(),
                                "expires_at": _future_iso(),
                            },
                            {
                                "key": "db:staging",
                                "note": "migration",
                                "reserved_at": _now_iso(),
                                "expires_at": _future_iso(),
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            # Step 2: Create a monotonic sequence file under comms/sequences/.
            seq_dir = room / "comms" / "sequences"
            seq_dir.mkdir(parents=True, exist_ok=True)
            (seq_dir / "pr.json").write_text(
                json.dumps(
                    {
                        "namespace": "pr",
                        "value": 7,
                        "width": 4,
                        "updated_at": _now_iso(),
                        "last_seat": "alice-1",
                    }
                ),
                encoding="utf-8",
            )
            # Step 3: Add a DDD manifest with an intentional forbidden_dependency hit.
            (room / "ddd_contexts.json").write_text(
                json.dumps(
                    {
                        "contexts": {
                            "core": {"paths": ["src/core"], "depends_on": []},
                            "billing": {
                                "paths": ["src/billing"],
                                "depends_on": [],
                                "forbidden": ["core"],
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            (room / "src" / "core").mkdir(parents=True, exist_ok=True)
            (room / "src" / "billing").mkdir(parents=True, exist_ok=True)
            (room / "src" / "core" / "api.py").write_text("X = 1\n", encoding="utf-8")
            (room / "src" / "billing" / "bad.py").write_text(
                "import src.core.api\n# line 2\n# line 3\n", encoding="utf-8"
            )

            # Step 4: Send resources/read and all 5 new tool requests over stdio.
            reqs = [
                _rpc("resources/read", 100, {"uri": "pact://handoff"}),
                _rpc("resources/read", 101, {"uri": "pact://resources"}),
                _rpc("resources/read", 102, {"uri": "pact://sequences"}),
                _tool_req(103, "magi_resources", {"prefix": "port:"}),
                _tool_req(104, "magi_seq_list"),
                _tool_req(105, "magi_check_ddd"),
                _tool_req(106, "magi_fs_list", {"path": "src", "max_entries": 10}),
                _tool_req(107, "magi_fs_read", {"path": "src/billing/bad.py", "start_line": 1, "end_line": 2}),
            ]
            replies = run_stdio_session(reqs, root_dir=room)
            by_id = {reply["id"]: reply["result"] for reply in replies}

            # Verify resources/read returns markdown handoff and JSON resources/sequences.
            handoff_res = by_id[100]["contents"][0]
            self.assertEqual(handoff_res["mimeType"], "text/markdown")
            self.assertIn("All green.", handoff_res["text"])
            self.assertEqual(len(json.loads(by_id[101]["contents"][0]["text"])), 2)
            seq_list = json.loads(by_id[102]["contents"][0]["text"])
            self.assertEqual(seq_list[0]["namespace"], "pr")
            self.assertEqual(seq_list[0]["formatted"], "0007")

            # Verify magi_resources prefix filter returns only port:8080.
            r_data = by_id[103]["structuredContent"]
            self.assertFalse(by_id[103]["isError"])
            self.assertEqual(r_data["count"], 1)
            self.assertEqual(r_data["resources"][0]["key"], "port:8080")

            # Verify magi_seq_list returns monotonic next_formatted counter.
            s_data = by_id[104]["structuredContent"]
            self.assertFalse(by_id[104]["isError"])
            self.assertEqual(s_data["sequences"][0]["next_formatted"], "0008")

            # Verify magi_check_ddd surfaces exit-code-2 violation in structuredContent.
            d_data = by_id[105]["structuredContent"]
            self.assertTrue(by_id[105]["isError"])
            self.assertEqual(d_data["returncode"], 2)
            self.assertEqual(d_data["violations"][0]["kind"], "forbidden_dependency")

            # Verify magi_fs_list lists bounded src/ subdirectories deterministically.
            l_data = by_id[106]["structuredContent"]
            self.assertFalse(by_id[106]["isError"])
            self.assertEqual([e["name"] for e in l_data["entries"]], ["billing", "core"])

            # Verify magi_fs_read slices lines 1..2 accurately and reports total_lines.
            f_data = by_id[107]["structuredContent"]
            self.assertFalse(by_id[107]["isError"])
            self.assertEqual(f_data["content"], "import src.core.api\n# line 2\n")
            self.assertEqual(f_data["total_lines"], 3)

    def test_fs_tools_reject_traversal_symlink_escape_and_binary(self) -> None:
        """Verify magi_fs_list and magi_fs_read reject '..', escaping symlinks, and binaries.

        Ensures bounded fsmcp tools fail closed on every path-escape and binary vector.
        """
        with tempfile.TemporaryDirectory() as outer_tmp:
            outer = Path(outer_tmp)
            room = outer / "room"
            room.mkdir()
            # Create a secret file outside the confined room and a binary file inside.
            secret = outer / "secret.txt"
            secret.write_text("TOP SECRET\n", encoding="utf-8")
            (room / "bin.dat").write_bytes(b"\x00\x01\x02\xff")

            # Attempt to create an escaping symlink inside the confined room.
            link_created = False
            try:
                os.symlink(secret, room / "escape.txt")
                link_created = True
            except OSError:
                link_created = False

            # Queue traversal, binary, and escaping-symlink requests.
            reqs = [
                _tool_req(200, "magi_fs_list", {"path": "../"}),
                _tool_req(201, "magi_fs_read", {"path": "../secret.txt"}),
                _tool_req(202, "magi_fs_read", {"path": "bin.dat"}),
            ]
            if link_created:
                reqs.append(_tool_req(203, "magi_fs_read", {"path": "escape.txt"}))

            replies = run_stdio_session(reqs, root_dir=room)
            by_id = {reply["id"]: reply["result"] for reply in replies}

            # Assert every disallowed path or binary file fails closed.
            self.assertTrue(by_id[200]["isError"])
            self.assertEqual(by_id[200]["structuredContent"]["error"], "INVALID_PATH")
            self.assertTrue(by_id[201]["isError"])
            self.assertEqual(by_id[201]["structuredContent"]["error"], "INVALID_PATH")
            self.assertTrue(by_id[202]["isError"])
            self.assertEqual(by_id[202]["structuredContent"]["error"], "BINARY_FILE")
            if link_created:
                self.assertTrue(by_id[203]["isError"])
                self.assertEqual(by_id[203]["structuredContent"]["error"], "INVALID_PATH")

    def test_edition_magi0_works_against_magi0_layout(self) -> None:
        """Verify --edition magi_0 (and auto-detection) works on a MAGI_0 room layout.

        Populates comms/agent1/ with presence.json and claims.json and verifies
        status, who, claims, and pact://seats over stdio.
        """
        with tempfile.TemporaryDirectory() as tmp:
            room = Path(tmp)
            # Construct a MAGI_0 layout using comms/agent1/ instead of comms/seats/.
            agent_dir = room / "comms" / "agent1"
            agent_dir.mkdir(parents=True, exist_ok=True)
            (room / "MASTER_HANDOFF.md").write_text("# MAGI_0 Fleet\n", encoding="utf-8")
            (agent_dir / "presence.json").write_text(
                json.dumps(
                    {
                        "seat": 1,
                        "cli": "claude",
                        "host": "laptop",
                        "status": "active",
                        "last_seen": _now_iso(),
                    }
                ),
                encoding="utf-8",
            )
            (agent_dir / "claims.json").write_text(
                json.dumps(
                    {
                        "claims": [
                            {
                                "path": "src/main.py",
                                "chunk": "fleet-01",
                                "expires_at": _future_iso(),
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Confirm auto-detection resolves magi_0 and test explicit --edition magi_0.
            self.assertEqual(mcp_server.detect_edition(room, "auto"), "magi_0")
            reqs = [
                _tool_req(300, "magi_status"),
                _tool_req(301, "magi_who"),
                _tool_req(302, "magi_claims"),
                _rpc("resources/read", 303, {"uri": "pact://seats"}),
            ]
            replies = run_stdio_session(reqs, root_dir=room, edition="magi_0")
            by_id = {reply["id"]: reply["result"] for reply in replies}

            # Verify magi_status reports magi_0 edition and accurate seat/claim counts.
            status_data = by_id[300]["structuredContent"]
            self.assertFalse(by_id[300]["isError"])
            self.assertEqual(status_data["edition"], "magi_0")
            self.assertEqual(status_data["active_seats"], 1)
            self.assertEqual(status_data["active_claims"], 1)

            # Verify magi_who, magi_claims, and pact://seats read agent1 cleanly.
            self.assertEqual(by_id[301]["structuredContent"]["seats"][0]["seat"], "agent1")
            self.assertEqual(by_id[302]["structuredContent"]["claims"][0]["path"], "src/main.py")
            seats_res = json.loads(by_id[303]["contents"][0]["text"])
            self.assertEqual(seats_res[0]["seat"], "agent1")

    def test_comms_stop_fail_closed_and_path_traversal_guard(self) -> None:
        """Verify comms/STOP refuses operational tools fail-closed while magi_status reports STOP.

        Also verifies magi_check_claim rejects parent-directory traversal after STOP clears.
        """
        with tempfile.TemporaryDirectory() as tmp:
            room = Path(tmp)
            # Activate emergency comms/STOP brake inside the temporary room.
            (room / "comms").mkdir(parents=True, exist_ok=True)
            (room / "comms" / "STOP").write_text("halt\n", encoding="utf-8")

            reqs = [
                _tool_req(30, "magi_status"),
                _tool_req(31, "magi_who"),
                _tool_req(32, "magi_check_claim", {"path": "workspace/app.py"}),
            ]
            replies = run_stdio_session(reqs, root_dir=room)
            self.assertEqual(len(replies), 3)

            # magi_status remains readable and explicitly reports STOP_ACTIVE.
            status_data = replies[0]["result"]["structuredContent"]
            self.assertFalse(replies[0]["result"]["isError"])
            self.assertTrue(status_data["stop_active"])
            self.assertEqual(status_data["stop_status"], "STOP_ACTIVE")

            # Operational tools refuse fail-closed with STOP_ACTIVE.
            for reply in replies[1:]:
                self.assertTrue(reply["result"]["isError"])
                err_data = reply["result"]["structuredContent"]
                self.assertEqual(err_data["error"], "STOP_ACTIVE")
                self.assertTrue(err_data["stopped"])

            # Clear STOP and confirm parent traversal is rejected with INVALID_PATH.
            (room / "comms" / "STOP").unlink()
            bad_replies = run_stdio_session(
                [_tool_req(33, "magi_check_claim", {"path": "../etc/passwd"})], root_dir=room
            )
            self.assertTrue(bad_replies[0]["result"]["isError"])
            self.assertEqual(bad_replies[0]["result"]["structuredContent"]["error"], "INVALID_PATH")

    def test_protocol_errors_and_seat_injection_rejection(self) -> None:
        """Reject malformed JSON, unknown methods, unknown tools, bad URIs, and flag-injected seats.

        Verifies exact JSON-RPC 2.0 error codes (-32700, -32601, -32602).
        """
        reqs = [
            # Malformed JSON triggers Parse Error (-32700).
            "{not valid json",
            # Unrecognized method triggers Method Not Found (-32601).
            _rpc("unknown/method", 20),
            # Unknown tool triggers Invalid Params (-32602).
            _tool_req(21, "magi_nonexistent"),
            # Leading hyphen seat simulates CLI flag injection (--all).
            _tool_req(22, "magi_inbox_peek", {"seat": "--all"}),
            # Unknown resource URI triggers Invalid Params (-32602).
            _rpc("resources/read", 23, {"uri": "pact://nonexistent"}),
        ]
        replies = run_stdio_session(reqs)
        self.assertEqual(len(replies), 5)

        # Assert exact JSON-RPC 2.0 error codes and seat validation failure.
        self.assertEqual(replies[0]["error"]["code"], mcp_server.ERR_PARSE)
        self.assertEqual(replies[1]["error"]["code"], mcp_server.ERR_METHOD_NOT_FOUND)
        self.assertEqual(replies[2]["error"]["code"], mcp_server.ERR_INVALID_PARAMS)
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertIn("Invalid seat ID", replies[3]["result"]["structuredContent"]["error"])
        self.assertEqual(replies[4]["error"]["code"], mcp_server.ERR_INVALID_PARAMS)


# ------------------------------------------------------------------------------
# Root Containment Security Unit Tests
# ------------------------------------------------------------------------------
class TestRootContainment(unittest.TestCase):
    """Unit tests enforcing strict MAGI root containment and symlink refusal."""

    def test_rejects_traversal_and_symlink_scripts(self) -> None:
        """Refuse parent traversal names and symlinked scripts inside root_dir."""
        # Parent directory traversal and subdirectory separators must be rejected.
        with self.assertRaises(ValueError):
            mcp_server.resolve_contained_script(MAGI1_DIR, "../magi.py")
        with self.assertRaises(ValueError):
            mcp_server.resolve_contained_script(MAGI1_DIR, "sub/magi.py")

        # Symlinked scripts inside a room root must always fail closed.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            target = tmp_root / "real_target.py"
            target.write_text("# target\n", encoding="utf-8")
            link_path = tmp_root / "magi.py"
            try:
                os.symlink(target, link_path)
            except OSError:
                self.skipTest("Symlink creation not permitted in this environment.")
            with self.assertRaises(ValueError):
                mcp_server.resolve_contained_script(tmp_root, "magi.py")


if __name__ == "__main__":
    unittest.main()
