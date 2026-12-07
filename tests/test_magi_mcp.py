"""Unit tests for the zero-dependency MAGI_1 stdlib stdio MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[1]
MAGI_1_DIR = REPO_ROOT / "magi_1"
if str(MAGI_1_DIR) not in sys.path:
    sys.path.insert(0, str(MAGI_1_DIR))

import magi_mcp  # noqa: E402


def _iso_offset(minutes: int) -> str:
    """Return an ISO-8601 UTC timestamp offset from now by minutes."""
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_tool_payload(rpc_response: Dict[str, Any]) -> Dict[str, Any]:
    """Decode the JSON text payload inside an MCP tools/call result."""
    result = rpc_response["result"]
    content = result["content"]
    assert len(content) == 1 and content[0]["type"] == "text"
    return json.loads(content[0]["text"])


class TestMagiMcpServer(unittest.TestCase):
    """End-to-end and unit tests for magi_1/magi_mcp.py."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.room = Path(self._tmp.name)
        (self.room / "comms" / "seats").mkdir(parents=True, exist_ok=True)
        (self.room / "workspace").mkdir(parents=True, exist_ok=True)

        # Write room config in 'pair' mode.
        (self.room / "magi_config.json").write_text(
            json.dumps(
                {
                    "room_name": "MAGI_1",
                    "work_mode": "pair",
                    "collaboration_mode": "pair",
                    "idle_timeout_minutes": 120,
                }
            ),
            encoding="utf-8",
        )

        # Seat 1: active seat with one valid claim and one expired claim.
        alice_dir = self.room / "comms" / "seats" / "alice-1"
        alice_dir.mkdir(parents=True, exist_ok=True)
        (alice_dir / "presence.json").write_text(
            json.dumps(
                {
                    "seat_id": "alice-1",
                    "handle": "alice",
                    "status": "active",
                    "cli": "claude-code",
                    "host": "workstation-a",
                    "last_seen": _iso_offset(-2),
                    "token_sha256": "deadbeef" * 8,
                }
            ),
            encoding="utf-8",
        )
        (alice_dir / "claims.json").write_text(
            json.dumps(
                {
                    "seat_id": "alice-1",
                    "claims": [
                        {
                            "path": "workspace/auth.py",
                            "chunk": "auth-refactor",
                            "claimed_at": _iso_offset(-5),
                            "expires_at": _iso_offset(55),
                        },
                        {
                            "path": "workspace/expired.py",
                            "chunk": "old-chunk",
                            "claimed_at": _iso_offset(-90),
                            "expires_at": _iso_offset(-10),
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Seat 2: stale seat (should be excluded from active seats/claims).
        stale_dir = self.room / "comms" / "seats" / "bob-1"
        stale_dir.mkdir(parents=True, exist_ok=True)
        (stale_dir / "presence.json").write_text(
            json.dumps(
                {
                    "seat_id": "bob-1",
                    "handle": "bob",
                    "status": "active",
                    "cli": "codex",
                    "host": "laptop-b",
                    "last_seen": _iso_offset(-300),
                }
            ),
            encoding="utf-8",
        )
        (stale_dir / "claims.json").write_text(
            json.dumps(
                {
                    "seat_id": "bob-1",
                    "claims": [
                        {
                            "path": "workspace/stale_owned.py",
                            "chunk": "stale-chunk",
                            "claimed_at": _iso_offset(-310),
                            "expires_at": _iso_offset(60),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_initialize_and_notification(self) -> None:
        init_resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            self.room,
        )
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(
            init_resp["result"]["protocolVersion"], magi_mcp.MCP_PROTOCOL_VERSION
        )
        self.assertIn("tools", init_resp["result"]["capabilities"])
        self.assertEqual(
            init_resp["result"]["serverInfo"]["name"], "magi-pact-mcp"
        )

        # Notifications without id must emit no response.
        notif_resp = magi_mcp.handle_rpc_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self.room,
        )
        self.assertIsNone(notif_resp)

    def test_tools_list_strict_schemas(self) -> None:
        resp = magi_mcp.handle_rpc_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            self.room,
        )
        assert resp is not None
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            [
                "magi_room_status",
                "magi_who",
                "magi_claims",
                "magi_check_claim",
            ],
        )
        for tool in tools:
            self.assertIs(tool["inputSchema"]["additionalProperties"], False)

    def test_magi_room_status(self) -> None:
        resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "magi_room_status", "arguments": {}},
            },
            self.room,
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        payload = _parse_tool_payload(resp)
        self.assertEqual(payload["mode"], "pair")
        self.assertEqual(payload["active_seats"], 1)
        self.assertEqual(payload["active_claims"], 1)
        self.assertFalse(payload["stopped"])
        self.assertEqual(payload["stop_status"], "running")

    def test_magi_who_filters_stale_and_hides_token(self) -> None:
        resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "magi_who", "arguments": {}},
            },
            self.room,
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        payload = _parse_tool_payload(resp)
        self.assertEqual(payload["count"], 1)
        seat = payload["seats"][0]
        self.assertEqual(seat["seat"], "alice-1")
        self.assertEqual(seat["cli"], "claude-code")
        self.assertEqual(seat["host"], "workstation-a")
        self.assertTrue(seat["last_seen"])
        self.assertNotIn("token_sha256", seat)

    def test_magi_claims_excludes_expired_and_stale(self) -> None:
        resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "magi_claims", "arguments": {}},
            },
            self.room,
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        payload = _parse_tool_payload(resp)
        self.assertEqual(payload["count"], 1)
        claim = payload["claims"][0]
        self.assertEqual(claim["path"], "workspace/auth.py")
        self.assertEqual(claim["seat"], "alice-1")
        self.assertEqual(claim["chunk"], "auth-refactor")

    def test_magi_check_claim_free_and_claimed(self) -> None:
        # Claimed path returns owning seat + exact magi.py candidate hint.
        claimed_resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "magi_check_claim",
                    "arguments": {"path": "workspace/auth.py"},
                },
            },
            self.room,
        )
        assert claimed_resp is not None
        self.assertFalse(claimed_resp["result"]["isError"])
        claimed = _parse_tool_payload(claimed_resp)
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["owner_seat"], "alice-1")
        self.assertIn(
            "python3 magi.py candidate auth-refactor workspace/auth.py",
            claimed["hint"],
        )

        # Unclaimed path returns status == 'free'.
        free_resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "magi_check_claim",
                    "arguments": {"path": "workspace/new_module.py"},
                },
            },
            self.room,
        )
        assert free_resp is not None
        self.assertFalse(free_resp["result"]["isError"])
        free = _parse_tool_payload(free_resp)
        self.assertEqual(free["status"], "free")
        self.assertIsNone(free["owner_seat"])

    def test_path_traversal_absolute_and_symlink_rejected(self) -> None:
        bad_paths = [
            "../etc/passwd",
            "/etc/passwd",
            "workspace/../../secret.txt",
            "C:\\Windows\\System32\\cmd.exe",
            "comms/STOP",
            ".magi_local/session.json",
            ".git/config",
            "workspace/foo\x00bar.py",
            ".",
            "",
        ]
        for idx, bad_path in enumerate(bad_paths, start=10):
            resp = magi_mcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {
                        "name": "magi_check_claim",
                        "arguments": {"path": bad_path},
                    },
                },
                self.room,
            )
            assert resp is not None
            self.assertTrue(
                resp["result"]["isError"],
                f"Expected path to be rejected: {bad_path!r}",
            )
            payload = _parse_tool_payload(resp)
            self.assertEqual(payload["error"], "INVALID_PATH")

        # Symlink inside workspace pointing outside room must also be rejected.
        outside_file = self.room.parent / "outside_target.txt"
        outside_file.write_text("secret", encoding="utf-8")
        try:
            link_path = self.room / "workspace" / "escape_link.py"
            os.symlink(outside_file, link_path)
            resp = magi_mcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {
                        "name": "magi_check_claim",
                        "arguments": {"path": "workspace/escape_link.py"},
                    },
                },
                self.room,
            )
            assert resp is not None
            self.assertTrue(resp["result"]["isError"])
            self.assertEqual(_parse_tool_payload(resp)["error"], "INVALID_PATH")
        finally:
            if outside_file.exists():
                outside_file.unlink()

    def test_unknown_tool_and_extra_arguments_rejected(self) -> None:
        unknown = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {"name": "magi_delete_everything", "arguments": {}},
            },
            self.room,
        )
        assert unknown is not None
        self.assertEqual(
            unknown["error"]["code"], magi_mcp.JSONRPC_INVALID_PARAMS
        )

        extra = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {
                    "name": "magi_who",
                    "arguments": {"unexpected": True},
                },
            },
            self.room,
        )
        assert extra is not None
        self.assertEqual(
            extra["error"]["code"], magi_mcp.JSONRPC_INVALID_PARAMS
        )

    def test_comms_stop_fail_closed_refusal(self) -> None:
        (self.room / "comms" / "STOP").write_text("Emergency halt\n", encoding="utf-8")

        # magi_room_status reports stopped=True explicitly.
        status_resp = magi_mcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "magi_room_status", "arguments": {}},
            },
            self.room,
        )
        assert status_resp is not None
        status_payload = _parse_tool_payload(status_resp)
        self.assertTrue(status_payload["stopped"])
        self.assertEqual(status_payload["stop_status"], "STOP_ACTIVE")

        # Operational tools refuse execution fail-closed.
        for req_id, tool_name, args in (
            (31, "magi_who", {}),
            (32, "magi_claims", {}),
            (33, "magi_check_claim", {"path": "workspace/auth.py"}),
        ):
            resp = magi_mcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                },
                self.room,
            )
            assert resp is not None
            self.assertTrue(resp["result"]["isError"])
            payload = _parse_tool_payload(resp)
            self.assertEqual(payload["error"], "STOP_ACTIVE")
            self.assertTrue(payload["stopped"])

    def test_stdio_subprocess_zero_stdout_pollution(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "magi_room_status", "arguments": {}},
            },
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(MAGI_1_DIR / "magi_mcp.py"), "--room", str(self.room)],
            input=stdin_payload,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        # 3 responses (notification must not emit a line).
        self.assertEqual(len(lines), 3)
        decoded = [json.loads(ln) for ln in lines]
        self.assertEqual([d["id"] for d in decoded], [1, 2, 3])
        self.assertEqual(_parse_tool_payload(decoded[2])["mode"], "pair")

    def test_serve_stdio_handles_malformed_json(self) -> None:
        in_buf = StringIO("not-valid-json\n")
        out_buf = StringIO()
        rc = magi_mcp.serve_stdio(self.room, in_stream=in_buf, out_stream=out_buf)
        self.assertEqual(rc, 0)
        err_resp = json.loads(out_buf.getvalue().strip())
        self.assertEqual(err_resp["error"]["code"], magi_mcp.JSONRPC_PARSE_ERROR)


if __name__ == "__main__":
    unittest.main()
