#!/usr/bin/env python3
# ==============================================================================
# Program: test_fsmcp_and_sdk.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Comprehensive unit and integration tests for pact/fsmcp.py
#          (Filesystem-Backed Progressive-Disclosure MCP stdio server &
#          .magi_fs exporter) and pact/sdk.py (Zero-Dependency Code Mode SDK).
# ==============================================================================

"""Unit tests for `pact.fsmcp` and `pact.sdk`."""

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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pact import fsmcp  # noqa: E402
from pact.sdk import MagiRoom  # noqa: E402


def _iso_offset(minutes: int) -> str:
    """Return an ISO-8601 UTC timestamp offset from now by `minutes`."""
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_tool_json(resp: Dict[str, Any]) -> Dict[str, Any]:
    """Decode and cross-check `content[0].text` and `structuredContent`."""
    result = resp["result"]
    content = result["content"]
    assert len(content) == 1 and content[0]["type"] == "text"
    parsed = json.loads(content[0]["text"])
    assert result["structuredContent"] == parsed
    return parsed


class TestFsmcpServer(unittest.TestCase):
    """Tests for `pact.fsmcp` JSON-RPC 2.0 server, resources, tools, and export_fs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.room = Path(self._tmp.name)

        # Build a realistic MAGI_1 multiplayer room layout.
        (self.room / "comms" / "seats" / "alice-1").mkdir(parents=True, exist_ok=True)
        (self.room / "comms" / "seats" / "stale-2").mkdir(parents=True, exist_ok=True)
        (self.room / "board").mkdir(parents=True, exist_ok=True)
        (self.room / "migrations").mkdir(parents=True, exist_ok=True)

        (self.room / "magi_config.json").write_text(
            json.dumps(
                {
                    "room_name": "MAGI_1",
                    "work_mode": "pair",
                    "idle_timeout_minutes": 120,
                }
            ),
            encoding="utf-8",
        )

        # Active seat with one live claim and one expired claim.
        (self.room / "comms" / "seats" / "alice-1" / "presence.json").write_text(
            json.dumps(
                {
                    "seat_id": "alice-1",
                    "handle": "alice",
                    "status": "active",
                    "cli": "claude-code",
                    "host": "workstation-1",
                    "last_seen": _iso_offset(-2),
                }
            ),
            encoding="utf-8",
        )
        (self.room / "comms" / "seats" / "alice-1" / "claims.json").write_text(
            json.dumps(
                {
                    "seat_id": "alice-1",
                    "claims": [
                        {
                            "path": "src/auth/login.py",
                            "chunk": "auth-login",
                            "expires_at": _iso_offset(45),
                        },
                        {
                            "path": "src/auth/expired.py",
                            "chunk": "old",
                            "expires_at": _iso_offset(-15),
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Stale seat (last seen 300 minutes ago -> must be excluded).
        (self.room / "comms" / "seats" / "stale-2" / "presence.json").write_text(
            json.dumps(
                {
                    "seat_id": "stale-2",
                    "handle": "bob",
                    "status": "active",
                    "cli": "codex",
                    "host": "laptop-2",
                    "last_seen": _iso_offset(-300),
                }
            ),
            encoding="utf-8",
        )

        # Bounded Contexts map (`magi_contexts.json`).
        (self.room / "magi_contexts.json").write_text(
            json.dumps(
                {
                    "contexts": {
                        "auth": {"paths": ["src/auth/*"]},
                        "billing": {"paths": ["src/billing/*"]},
                    }
                }
            ),
            encoding="utf-8",
        )

        # Seed a resource lease and sequence in `board/resources.json`.
        with MagiRoom(
            root=self.room,
            holder="alice-1",
            state_path=self.room / "board" / "resources.json",
        ) as r:
            r.reserve("db:test", ttl=1800, intent="integration suite")
            r.next_seq("migration", width=4, intent="init")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_initialize_and_server_discover(self) -> None:
        # 2026-07-28 negotiation.
        init_2026 = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2026-07-28"},
            },
            self.room,
        )
        assert init_2026 is not None
        self.assertEqual(init_2026["result"]["protocolVersion"], "2026-07-28")
        self.assertEqual(init_2026["result"]["serverInfo"]["name"], "magi-pact-fsmcp")
        self.assertIn("discovery", init_2026["result"]["capabilities"])
        self.assertEqual(
            init_2026["result"]["capabilities"]["discovery"]["ttlMs"],
            fsmcp.DISCOVER_TTL_MS,
        )
        self.assertEqual(
            init_2026["result"]["capabilities"]["discovery"]["cacheScope"],
            fsmcp.DISCOVER_CACHE_SCOPE,
        )

        # 2025-03-26 negotiation.
        init_2025 = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            self.room,
        )
        assert init_2025 is not None
        self.assertEqual(init_2025["result"]["protocolVersion"], "2025-03-26")

        # Notification emits None.
        notif = fsmcp.handle_rpc_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self.room,
        )
        self.assertIsNone(notif)

        # server/discover returns ttlMs, cacheScope, 4 tools, and 6 resources.
        disc = fsmcp.handle_rpc_message(
            {"jsonrpc": "2.0", "id": 3, "method": "server/discover", "params": {}},
            self.room,
        )
        assert disc is not None
        res = disc["result"]
        self.assertEqual(res["ttlMs"], fsmcp.DISCOVER_TTL_MS)
        self.assertEqual(res["cacheScope"], "workspace")
        self.assertEqual(len(res["tools"]), 4)
        self.assertEqual(len(res["resources"]), 6)

    def test_tools_list_exact_four_deterministic(self) -> None:
        resp = fsmcp.handle_rpc_message(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            self.room,
        )
        assert resp is not None
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            ["magi_discover", "magi_preflight", "magi_read_uri", "magi_verify"],
        )
        # Verify strict alphabetical order and read-only annotations on all 4.
        self.assertEqual(names, sorted(names))
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertTrue(tool["annotations"]["idempotentHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])

    def test_resources_list_and_read_all_uris(self) -> None:
        list_resp = fsmcp.handle_rpc_message(
            {"jsonrpc": "2.0", "id": 5, "method": "resources/list", "params": {}},
            self.room,
        )
        assert list_resp is not None
        uris = [r["uri"] for r in list_resp["result"]["resources"]]
        self.assertEqual(
            uris,
            [
                "magi://manifest",
                "magi://seats",
                "magi://claims",
                "magi://resources",
                "magi://contexts",
                "magi://scripts",
            ],
        )

        # Read every registered magi:// URI and validate structured JSON.
        for idx, uri in enumerate(uris, start=10):
            read_resp = fsmcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "resources/read",
                    "params": {"uri": uri},
                },
                self.room,
            )
            assert read_resp is not None
            contents = read_resp["result"]["contents"]
            self.assertEqual(len(contents), 1)
            self.assertEqual(contents[0]["uri"], uri)
            data = json.loads(contents[0]["text"])
            if uri == "magi://manifest":
                self.assertEqual(data["mode"], "magi_1")
            elif uri == "magi://seats":
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["seats"][0]["seat_id"], "alice-1")
            elif uri == "magi://claims":
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["claims"][0]["path"], "src/auth/login.py")
            elif uri == "magi://resources":
                self.assertIn("db:test", data["leases"])
                self.assertIn("migration", data["sequences"])
            elif uri == "magi://contexts":
                self.assertTrue(data["present"])
                self.assertIn("auth", data["contexts"])
            elif uri == "magi://scripts":
                self.assertEqual(data["sdk_module"], "pact.sdk")
                self.assertGreaterEqual(len(data["recipes"]), 3)

    def test_tool_magi_discover_all_detail_levels(self) -> None:
        # name_only
        resp_name = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "magi_discover",
                    "arguments": {"query": "resources", "detail": "name_only"},
                },
            },
            self.room,
        )
        assert resp_name is not None
        p_name = _parse_tool_json(resp_name)
        self.assertTrue(p_name["ok"])
        self.assertGreaterEqual(p_name["match_count"], 5)
        self.assertEqual(set(p_name["operations"][0].keys()), {"name", "domain"})

        # summary
        resp_sum = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {
                    "name": "magi_discover",
                    "arguments": {"query": "next_seq", "detail": "summary"},
                },
            },
            self.room,
        )
        assert resp_sum is not None
        p_sum = _parse_tool_json(resp_sum)
        self.assertEqual(p_sum["match_count"], 1)
        self.assertIn("summary", p_sum["operations"][0])
        self.assertNotIn("schema", p_sum["operations"][0])

        # full_schema
        resp_full = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "magi_discover",
                    "arguments": {"query": "next_seq", "detail": "full_schema"},
                },
            },
            self.room,
        )
        assert resp_full is not None
        p_full = _parse_tool_json(resp_full)
        self.assertEqual(p_full["match_count"], 1)
        self.assertIn("schema", p_full["operations"][0])
        self.assertIn("namespace", p_full["operations"][0]["schema"]["properties"])

    def test_tool_magi_preflight_read_uri_and_verify(self) -> None:
        # magi_preflight with path matching claim + Bounded Context.
        pre_resp = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {
                    "name": "magi_preflight",
                    "arguments": {"paths": ["src/auth/login.py", "src/billing/inv.py"]},
                },
            },
            self.room,
        )
        assert pre_resp is not None
        pre = _parse_tool_json(pre_resp)
        self.assertTrue(pre["ok"])
        self.assertEqual(pre["mode"], "magi_1")
        self.assertEqual(pre["seat_count"], 1)
        self.assertIn("db:test", pre["leases"])
        self.assertIn("src/auth/login.py", pre["path_claims"])
        self.assertEqual(pre["path_contexts"]["src/auth/login.py"], ["auth"])
        self.assertEqual(pre["path_contexts"]["src/billing/inv.py"], ["billing"])

        # magi_read_uri
        uri_resp = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {
                    "name": "magi_read_uri",
                    "arguments": {"uri": "magi://manifest"},
                },
            },
            self.room,
        )
        assert uri_resp is not None
        uri_payload = _parse_tool_json(uri_resp)
        self.assertTrue(uri_payload["ok"])
        self.assertEqual(uri_payload["data"]["mode"], "magi_1")

        # magi_verify across all 3 modes.
        for req_id, vmode in ((32, "resources"), (33, "ddd"), (34, "all")):
            v_resp = fsmcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": "magi_verify", "arguments": {"mode": vmode}},
                },
                self.room,
            )
            assert v_resp is not None
            v_payload = _parse_tool_json(v_resp)
            self.assertTrue(v_payload["ok"])
            self.assertEqual(v_payload["mode"], vmode)

    def test_comms_stop_fail_closed_file_and_symlink(self) -> None:
        stop_file = self.room / "comms" / "STOP"
        stop_file.write_text("Emergency halt\n", encoding="utf-8")

        # Every tool must refuse fail-closed with STOP_ACTIVE.
        for req_id, name, args in (
            (40, "magi_discover", {}),
            (41, "magi_preflight", {}),
            (42, "magi_read_uri", {"uri": "magi://manifest"}),
            (43, "magi_verify", {"mode": "all"}),
        ):
            resp = fsmcp.handle_rpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                },
                self.room,
            )
            assert resp is not None
            self.assertTrue(resp["result"]["isError"])
            payload = _parse_tool_json(resp)
            self.assertEqual(payload["error"], "STOP_ACTIVE")
            self.assertTrue(payload["stopped"])

        # resources/read must also fail closed with ERR_ROOM_STOPPED.
        res_resp = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 44,
                "method": "resources/read",
                "params": {"uri": "magi://seats"},
            },
            self.room,
        )
        assert res_resp is not None
        self.assertEqual(res_resp["error"]["code"], fsmcp.ERR_ROOM_STOPPED)

        # Replace STOP with a dangling symlink -> still fail closed!
        stop_file.unlink()
        os.symlink("/nonexistent/target", stop_file)
        self.assertTrue(fsmcp.is_room_stopped(self.room))

    def test_path_traversal_rejected_in_preflight(self) -> None:
        resp = fsmcp.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 50,
                "method": "tools/call",
                "params": {
                    "name": "magi_preflight",
                    "arguments": {"paths": ["../../etc/passwd"]},
                },
            },
            self.room,
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        payload = _parse_tool_json(resp)
        self.assertEqual(payload["error"], "INVALID_INPUT")

    def test_export_fs_and_cli(self) -> None:
        out_dir = self.room / ".magi_fs"
        summary = fsmcp.export_fs(self.room, out_dir)
        self.assertTrue(summary["ok"])
        self.assertEqual(len(summary["files"]), 4)

        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "magi_1")
        tools_idx = json.loads((out_dir / "tools_index.json").read_text(encoding="utf-8"))
        self.assertEqual(tools_idx["tool_count"], 4)
        self.assertTrue((out_dir / "recipes" / "code_mode.py").is_file())
        self.assertTrue((out_dir / "resources" / "README.md").is_file())

        # CLI --export-fs round-trip.
        cli_out = self.room / ".magi_fs_cli"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pact.fsmcp",
                "--root",
                str(self.room),
                "--export-fs",
                str(cli_out),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        cli_summary = json.loads(proc.stdout)
        self.assertTrue(cli_summary["ok"])
        self.assertTrue((cli_out / "manifest.json").is_file())

    def test_stdio_subprocess_roundtrip_and_content_length_framing(self) -> None:
        # 1. Subprocess NDJSON round-trip with zero stdout pollution.
        reqs = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2026-07-28"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "server/discover", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "magi_preflight", "arguments": {}},
            },
        ]
        stdin_text = "\n".join(json.dumps(r) for r in reqs) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "pact.fsmcp", "--root", str(self.room)],
            cwd=str(REPO_ROOT),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        # 4 responses (notification emits nothing).
        self.assertEqual(len(lines), 4)
        parsed = [json.loads(ln) for ln in lines]
        self.assertEqual([p["id"] for p in parsed], [1, 2, 3, 4])
        self.assertEqual(len(parsed[2]["result"]["tools"]), 4)

        # 2. In-process Content-Length framing round-trip.
        body = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}})
        framed = f"Content-Length: {len(body.encode('utf-8'))}\r\n\r\n{body}"
        out_buf = StringIO()
        fsmcp.serve_stdio(self.room, in_stream=StringIO(framed), out_stream=out_buf)
        raw_out = out_buf.getvalue()
        self.assertTrue(raw_out.startswith("Content-Length:"))
        _, json_part = raw_out.split("\r\n\r\n", 1)
        self.assertEqual(json.loads(json_part)["id"], 99)


class TestMagiRoomSdk(unittest.TestCase):
    """Tests for `pact.sdk.MagiRoom` Code Mode scripting workflows."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        (self.repo / "migrations").mkdir(parents=True, exist_ok=True)
        (self.repo / "migrations" / "0005_existing.sql").write_text(
            "-- existing\n", encoding="utf-8"
        )
        self.state_path = self.repo / "board" / "resources.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_code_mode_context_manager_auto_release(self) -> None:
        with MagiRoom(
            root=self.repo,
            holder="seat-01",
            auto_release=True,
            state_path=self.state_path,
        ) as room:
            # Preflight orientation.
            pre = room.preflight()
            self.assertTrue(pre["ok"])
            self.assertEqual(pre["holder"], "seat-01")

            # Monotonic sequence seeded from migrations/0005_existing.sql -> 0006.
            mig = room.next_seq(
                "migration", width=4, seed_dir="migrations", intent="add users"
            )
            self.assertTrue(mig["ok"])
            self.assertEqual(mig["formatted"], "0006")

            # Reserve dynamic port + named DB lease.
            port_res = room.reserve(
                "port:auto",
                ttl=1800,
                intent="dev server",
                port_range=(45000, 45050),
                check_socket=False,
            )
            self.assertTrue(port_res["ok"])
            self.assertEqual(port_res["port"], 45000)

            db_res = room.reserve("db:test", ttl=1800, intent="unit tests")
            self.assertTrue(db_res["ok"])

            # Verify both leases are active inside the context.
            state_inside = room.resources()
            self.assertEqual(state_inside["active_lease_count"], 2)
            self.assertIn("port:45000", state_inside["leases"])
            self.assertIn("db:test", state_inside["leases"])

            # Progressive discovery & DDD check.
            disc = room.discover(query="reserve", detail="summary")
            self.assertTrue(disc["ok"])
            self.assertGreaterEqual(disc["match_count"], 1)

            ddd_res = room.check_ddd()
            self.assertTrue(ddd_res["ok"])

        # After context exit with auto_release=True, both leases are released
        # while the monotonic sequence watermark is permanently preserved.
        checker = MagiRoom(
            root=self.repo, holder="seat-02", state_path=self.state_path
        )
        state_after = checker.resources()
        self.assertEqual(state_after["active_lease_count"], 0)
        self.assertEqual(state_after["sequences"]["migration"]["next"], 7)

    def test_manual_release_and_stop_fail_closed(self) -> None:
        room = MagiRoom(
            root=self.repo,
            holder="seat-01",
            auto_release=False,
            state_path=self.state_path,
        )
        self.assertTrue(room.reserve("schema:prisma", ttl=600)["ok"])
        rel = room.release("schema:prisma")
        self.assertTrue(rel["ok"])
        self.assertEqual(rel["released"], ["schema:prisma"])

        # Activate comms/STOP -> mutating calls and preflight fail closed.
        (self.repo / "comms").mkdir(parents=True, exist_ok=True)
        (self.repo / "comms" / "STOP").write_text("halt\n", encoding="utf-8")
        self.assertTrue(room.is_stopped())
        self.assertEqual(room.preflight()["error"], "STOP_ACTIVE")
        self.assertEqual(room.reserve("db:prod")["error"], "STOP_ACTIVE")
        self.assertEqual(room.next_seq("adr")["error"], "STOP_ACTIVE")
        self.assertEqual(room.release(release_all=True)["error"], "STOP_ACTIVE")


if __name__ == "__main__":
    unittest.main()
