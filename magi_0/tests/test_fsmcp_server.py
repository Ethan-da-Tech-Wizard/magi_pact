#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - UNIT TESTS FOR FSMCP SERVER (CLAIM-GATED, DDD-ENFORCED, ROOT-JAILED)
# ==============================================================================
# PROGRAM:       magi_0/tests/test_fsmcp_server.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Comprehensive stdlib unittest suite verifying all 8 FSMCP tools,
#                JSON-RPC 2.0 MCP stdio lifecycle methods, root jail and symlink
#                escape protection, protected secret glob blocking, oversized
#                file caps, ripgrep + stdlib fallback search, comms/STOP latch,
#                dual MAGI_0/MAGI_1 claim gating, DDD bounded-context write
#                enforcement, and atomic file writes/edits.
#
# CHANGE HISTORY:
#   2026-12-07  Magi Pact  Initial comprehensive test suite for fsmcp_server.py.
# ==============================================================================

"""Comprehensive unit tests for ``magi_0/fsmcp_server.py``."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict
from unittest import mock

# Ensure magi_0/ is importable regardless of the working directory used by unittest.
MAGI0_DIR: Path = Path(__file__).resolve().parent.parent
if str(MAGI0_DIR) not in sys.path:
    sys.path.insert(0, str(MAGI0_DIR))

import fsmcp_server  # noqa: E402


# ------------------------------------------------------------------------------
# Test Helpers
# ------------------------------------------------------------------------------
def future_iso(minutes: int = 30) -> str:
    """Return an ISO-8601 UTC timestamp in the future for active claims.

    Args:
        minutes: Minutes ahead of current UTC time.

    Returns:
        str: Formatted UTC ISO-8601 timestamp ending in 'Z'.
    """
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def past_iso(minutes: int = 30) -> str:
    """Return an ISO-8601 UTC timestamp in the past for expired claims.

    Args:
        minutes: Minutes behind current UTC time.

    Returns:
        str: Formatted UTC ISO-8601 timestamp ending in 'Z'.
    """
    dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Write a JSON dictionary to disk, creating parent directories as needed.

    Args:
        path: Target file path.
        payload: JSON-serializable dictionary.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


# ------------------------------------------------------------------------------
# FSMCP Workspace & Tool Security Tests
# ------------------------------------------------------------------------------
class TestFSMCPWorkspace(unittest.TestCase):
    """Verify all 8 FSMCP tools and every MAGI safety gate."""

    def setUp(self) -> None:
        """Create isolated workspace and external sibling directories per test."""
        self.parent_tmp = Path(tempfile.mkdtemp(prefix="fsmcp_test_"))
        self.root = self.parent_tmp / "workspace"
        self.outside = self.parent_tmp / "outside"
        self.root.mkdir(parents=True, exist_ok=True)
        self.outside.mkdir(parents=True, exist_ok=True)

        # Seed sample files inside the jailed workspace.
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text(
            "line1 = 'alpha'\nline2 = 'beta'\nline3 = 'gamma'\nline4 = 'delta'\n",
            encoding="utf-8",
        )
        (self.root / "README.txt").write_text(
            "Sample workspace documentation.\nContains search_needle_token.\n",
            encoding="utf-8",
        )
        # Seed a file outside the workspace for escape testing.
        (self.outside / "external.txt").write_text("outside data\n", encoding="utf-8")

        self.ws = fsmcp_server.FSMCPWorkspace(allowed_roots=[self.root])

    def tearDown(self) -> None:
        """Remove temporary directories created during the test."""
        shutil.rmtree(self.parent_tmp, ignore_errors=True)

    # --------------------------------------------------------------------------
    # Tool 1 & 2: Allowed Directories & Read File
    # --------------------------------------------------------------------------
    def test_list_allowed_directories(self) -> None:
        """fs_list_allowed_directories returns the canonical workspace root.

        Verifies both plain path strings and MCP file:// root descriptors.
        """
        # Confirm the returned root matches the canonical realpath of self.root.
        res = self.ws.fs_list_allowed_directories()
        expected = os.path.realpath(str(self.root))
        self.assertEqual(res["allowed_directories"], [expected])
        self.assertEqual(len(res["roots"]), 1)
        self.assertTrue(res["roots"][0]["uri"].startswith("file://"))

    def test_read_file_full_and_line_slices(self) -> None:
        """fs_read_file supports full reads and 1-based inclusive line slicing.

        Checks total line metadata as well as bounded start_line..end_line extraction.
        """
        # Step 1: Read the entire file and verify line count and boundary tokens.
        full = self.ws.fs_read_file("src/app.py")
        self.assertEqual(full["total_lines"], 4)
        self.assertIn("alpha", full["content"])
        self.assertIn("delta", full["content"])

        # Step 2: Read lines 2..3 inclusively and verify exact text returned.
        sliced = self.ws.fs_read_file("src/app.py", start_line=2, end_line=3)
        self.assertEqual(sliced["start_line"], 2)
        self.assertEqual(sliced["end_line"], 3)
        self.assertEqual(sliced["content"], "line2 = 'beta'\nline3 = 'gamma'\n")

    def test_read_file_blocks_root_escape_and_symlinks(self) -> None:
        """fs_read_file rejects '..' traversal, outside paths, and escaping symlinks.

        Exercises relative traversal, absolute external path, and symlink escape.
        """
        # Step 1: Relative '..' traversal into sibling outside/ must fail closed.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_rel:
            self.ws.fs_read_file("../outside/external.txt")
        self.assertEqual(ctx_rel.exception.code, "ROOT_JAIL_ESCAPE")

        # Step 2: Direct absolute path outside workspace root must fail closed.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_abs:
            self.ws.fs_read_file(str(self.outside / "external.txt"))
        self.assertEqual(ctx_abs.exception.code, "ROOT_JAIL_ESCAPE")

        # Step 3: Symlink inside workspace pointing outside root must fail closed.
        escape_link = self.root / "escape_link.txt"
        escape_link.symlink_to(self.outside / "external.txt")
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_sym:
            self.ws.fs_read_file("escape_link.txt")
        self.assertEqual(ctx_sym.exception.code, "ROOT_JAIL_ESCAPE")

    def test_read_file_blocks_protected_secrets_and_oversized_files(self) -> None:
        """fs_read_file blocks .env, *.pem, *.key, .magi_local, .ssh, and >512 KB.

        Uses safe placeholder text so no real or secret-shaped tokens exist in tests.
        """
        # Step 1: Verify every protected secret glob and directory is rejected.
        secret_paths = [
            ".env",
            ".env.local",
            "certs/service.pem",
            "certs/signing.key",
            ".magi_local/seat_token.json",
            ".ssh/config",
        ]
        for rel in secret_paths:
            fpath = self.root / rel
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text("placeholder=value\n", encoding="utf-8")
            with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx:
                self.ws.fs_read_file(rel)
            self.assertEqual(ctx.exception.code, "PROTECTED_SECRET_BLOCKED")

        # Step 2: Verify files larger than MAX_FILE_BYTES (512 KiB) are rejected.
        big_file = self.root / "oversized.txt"
        big_file.write_bytes(b"A" * (fsmcp_server.MAX_FILE_BYTES + 16))
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_big:
            self.ws.fs_read_file("oversized.txt")
        self.assertEqual(ctx_big.exception.code, "FILE_TOO_LARGE")

    # --------------------------------------------------------------------------
    # Tool 3 & 4: List Directory & Bounded Directory Tree
    # --------------------------------------------------------------------------
    def test_list_directory_and_directory_tree(self) -> None:
        """fs_list_directory and fs_directory_tree skip noise dirs and secrets."""
        # Create skipped noise directories and a protected secret file.
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "app.pyc").write_bytes(b"00")
        (self.root / ".magi_local").mkdir()
        (self.root / ".magi_local" / "local.json").write_text("{}", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "pkg.js").write_text("// pkg\n", encoding="utf-8")
        (self.root / ".env").write_text("MODE=dev\n", encoding="utf-8")

        listing = self.ws.fs_list_directory(".")
        names = {entry["name"] for entry in listing["entries"]}
        self.assertIn("src", names)
        self.assertIn("README.txt", names)
        self.assertNotIn(".env", names)
        self.assertNotIn(".magi_local", names)
        self.assertIn("[DIR] src", listing["listing"])
        self.assertIn("[FILE] README.txt", listing["listing"])

        tree_res = self.ws.fs_directory_tree(".", max_depth=2)
        child_names = {child["name"] for child in tree_res["tree"]["children"]}
        self.assertIn("src", child_names)
        self.assertIn("README.txt", child_names)
        for skipped in (".git", "__pycache__", ".magi_local", "node_modules", ".env"):
            self.assertNotIn(skipped, child_names)

    # --------------------------------------------------------------------------
    # Tool 5: Search Files (ripgrep + pure-Python stdlib fallback)
    # --------------------------------------------------------------------------
    def test_search_files_ripgrep_and_stdlib_fallback(self) -> None:
        """fs_search_files works via ripgrep (when present) and stdlib fallback."""
        # Put a matching token inside a protected .env file to ensure it is excluded.
        (self.root / ".env").write_text("search_needle_token=hidden\n", encoding="utf-8")

        # Step 1: Test pure-Python stdlib fallback explicitly.
        py_res = self.ws.fs_search_files(
            "search_needle_token", path=".", max_results=20, prefer_ripgrep=False
        )
        self.assertEqual(py_res["engine"], "python-stdlib")
        py_paths = [hit["path"] for hit in py_res["content_matches"]]
        self.assertIn("README.txt", py_paths)
        self.assertNotIn(".env", py_paths)

        # Also test filename glob matching in stdlib fallback.
        glob_res = self.ws.fs_search_files(
            "*.py", path=".", max_results=20, prefer_ripgrep=False
        )
        self.assertIn("src/app.py", glob_res["file_matches"])

        # Step 2: Test mocked missing rg forces stdlib fallback automatically.
        with mock.patch("shutil.which", return_value=None):
            auto_fallback = self.ws.fs_search_files("alpha", path=".")
            self.assertEqual(auto_fallback["engine"], "python-stdlib")
            self.assertTrue(
                any(hit["path"] == "src/app.py" for hit in auto_fallback["content_matches"])
            )

        # Step 3: If ripgrep is installed on PATH, verify the rg code path too.
        if shutil.which("rg"):
            rg_res = self.ws.fs_search_files("search_needle_token", path=".")
            self.assertEqual(rg_res["engine"], "ripgrep")
            rg_paths = [hit["path"] for hit in rg_res["content_matches"]]
            self.assertIn("README.txt", rg_paths)
            self.assertNotIn(".env", rg_paths)

    # --------------------------------------------------------------------------
    # Tool 6: Get File Info (Metadata + Claim Holder + DDD Context)
    # --------------------------------------------------------------------------
    def test_get_file_info_includes_claim_and_ddd_context(self) -> None:
        """fs_get_file_info reports size, mtime, active claim, and DDD context.

        Seeds an active MAGI_0 claim and a magi_ddd.json context definition,
        then verifies both are surfaced in the returned metadata payload.
        """
        # Step 1: Seed active seat 2 presence, file claim, and DDD config.
        write_json(
            self.root / "comms" / "agent2" / "presence.json",
            {"seat": 2, "status": "active", "last_seen": future_iso(0)},
        )
        write_json(
            self.root / "comms" / "agent2" / "claims.json",
            {"seat": 2, "claims": [{"path": "src/app.py", "expires_at": future_iso(20)}]},
        )
        write_json(
            self.root / "magi_ddd.json",
            {"contexts": {"core": {"paths": ["src/**"], "description": "Core domain"}}},
        )

        # Step 2: Inspect metadata and confirm claim_holder + bounded_context.
        info = self.ws.fs_get_file_info("src/app.py")
        self.assertEqual(info["type"], "file")
        self.assertGreater(info["size"], 0)
        self.assertTrue(info["mtime"].endswith("Z"))
        self.assertIsNotNone(info["claim_holder"])
        self.assertEqual(info["claim_holder"]["seat"], "agent2")
        self.assertIsNotNone(info["bounded_context"])
        self.assertEqual(info["bounded_context"]["name"], "core")

    # --------------------------------------------------------------------------
    # Tool 7 & 8: Write & Edit Gates (STOP, Claims, DDD, Symlinks, Atomic)
    # --------------------------------------------------------------------------
    def test_stop_latch_blocks_writes_and_edits(self) -> None:
        """fs_write_file and fs_edit_file fail closed whenever comms/STOP exists.

        Verifies both mutating tools refuse execution while STOP is active and
        resume cleanly once comms/STOP is cleared.
        """
        # Step 1: Activate the comms/STOP emergency brake.
        stop_path = self.root / "comms" / "STOP"
        stop_path.parent.mkdir(parents=True, exist_ok=True)
        stop_path.write_text("STOP\n", encoding="utf-8")

        # Step 2: Confirm both write and edit fail closed with STOP_ACTIVE.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_w:
            self.ws.fs_write_file("src/new.py", "x = 1\n")
        self.assertEqual(ctx_w.exception.code, "STOP_ACTIVE")

        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_e:
            self.ws.fs_edit_file("src/app.py", "alpha", "ALPHA")
        self.assertEqual(ctx_e.exception.code, "STOP_ACTIVE")

        # Step 3: Remove comms/STOP and confirm atomic writes succeed again.
        stop_path.unlink()
        res = self.ws.fs_write_file("src/new.py", "x = 1\n")
        self.assertEqual(res["status"], "written")
        self.assertEqual((self.root / "src" / "new.py").read_text(encoding="utf-8"), "x = 1\n")

    def test_magi0_and_magi1_claim_gating(self) -> None:
        """Write/edit enforces active claims from both MAGI_0 and MAGI_1 layouts."""
        # Step 1: MAGI_0 layout (comms/agent3/claims.json).
        write_json(
            self.root / "comms" / "agent3" / "presence.json",
            {"seat": 3, "status": "active", "last_seen": future_iso(0)},
        )
        write_json(
            self.root / "comms" / "agent3" / "claims.json",
            {"seat": 3, "claims": [{"path": "src/app.py", "expires_at": future_iso(15)}]},
        )

        # Another seat (or anonymous caller) is blocked.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_other:
            self.ws.fs_edit_file("src/app.py", "alpha", "ALPHA", seat="agent1")
        self.assertEqual(ctx_other.exception.code, "CLAIM_CONFLICT")

        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_anon:
            self.ws.fs_write_file("src/app.py", "overwritten\n")
        self.assertEqual(ctx_anon.exception.code, "CLAIM_CONFLICT")

        # The claim holder (seat="3" or "agent3") is allowed to edit.
        ok_edit = self.ws.fs_edit_file("src/app.py", "alpha", "ALPHA", seat="3")
        self.assertEqual(ok_edit["status"], "edited")
        self.assertIn("ALPHA", (self.root / "src" / "app.py").read_text(encoding="utf-8"))

        # Step 2: MAGI_1 layout (comms/seats/alice-1/claims.json).
        write_json(
            self.root / "comms" / "seats" / "alice-1" / "presence.json",
            {"seat_id": "alice-1", "status": "active", "last_seen": future_iso(0)},
        )
        write_json(
            self.root / "comms" / "seats" / "alice-1" / "claims.json",
            {
                "seat_id": "alice-1",
                "claims": [{"path": "README.txt", "expires_at": future_iso(15)}],
            },
        )

        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_m1:
            self.ws.fs_write_file("README.txt", "hijack\n", seat="bob-1")
        self.assertEqual(ctx_m1.exception.code, "CLAIM_CONFLICT")

        ok_m1 = self.ws.fs_write_file("README.txt", "updated by alice\n", seat="alice-1")
        self.assertEqual(ok_m1["status"], "written")

        # Step 3: Expired claims do not block writes.
        write_json(
            self.root / "comms" / "agent4" / "claims.json",
            {"seat": 4, "claims": [{"path": "src/expired.py", "expires_at": past_iso(10)}]},
        )
        ok_exp = self.ws.fs_write_file("src/expired.py", "ok = True\n", seat="agent1")
        self.assertEqual(ok_exp["status"], "written")

    def test_ddd_bounded_context_write_enforcement(self) -> None:
        """fs_write_file and fs_edit_file enforce magi_ddd.json boundaries."""
        write_json(
            self.root / "magi_ddd.json",
            {
                "shared_kernel": ["shared/**"],
                "contexts": {
                    "billing": {
                        "paths": ["billing/**"],
                        "allowed_writers": ["agent1"],
                    },
                    "auth": {
                        "paths": ["auth/**"],
                        "read_only": True,
                    },
                },
            },
        )

        # Cross-context write is rejected.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_cross:
            self.ws.fs_write_file(
                "billing/invoice.py", "total = 0\n", seat="agent1", context="shipping"
            )
        self.assertEqual(ctx_cross.exception.code, "DDD_CROSS_CONTEXT")

        # Unauthorized seat writing into billing is rejected.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_writer:
            self.ws.fs_write_file(
                "billing/invoice.py", "total = 0\n", seat="agent2", context="billing"
            )
        self.assertEqual(ctx_writer.exception.code, "DDD_WRITER_NOT_ALLOWED")

        # Read-only context write is rejected.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_ro:
            self.ws.fs_write_file("auth/policy.py", "allow = True\n", seat="agent1")
        self.assertEqual(ctx_ro.exception.code, "DDD_READ_ONLY")

        # Authorized in-context write succeeds.
        ok_bill = self.ws.fs_write_file(
            "billing/invoice.py", "total = 42\n", seat="agent1", context="billing"
        )
        self.assertEqual(ok_bill["status"], "written")

        # Shared kernel write succeeds for any declared context.
        ok_shared = self.ws.fs_write_file(
            "shared/types.py", "Money = int\n", seat="agent2", context="shipping"
        )
        self.assertEqual(ok_shared["status"], "written")

    def test_edit_file_uniqueness_and_replace_all(self) -> None:
        """fs_edit_file refuses ambiguous matches unless replace_all=True.

        Protects AI agents from accidentally modifying the wrong occurrence when
        a search string appears multiple times in a source file.
        """
        # Step 1: Write a file containing two identical occurrences of "foo".
        self.ws.fs_write_file("dup.txt", "foo\nbar\nfoo\n")
        # Step 2: Default single-match edit must fail closed on ambiguity.
        with self.assertRaises(fsmcp_server.FSMCPGateError) as ctx_amb:
            self.ws.fs_edit_file("dup.txt", "foo", "baz")
        self.assertEqual(ctx_amb.exception.code, "EDIT_TARGET_AMBIGUOUS")

        # Step 3: Setting replace_all=True replaces both occurrences atomically.
        res = self.ws.fs_edit_file("dup.txt", "foo", "baz", replace_all=True)
        self.assertEqual(res["replacements"], 2)
        self.assertEqual((self.root / "dup.txt").read_text(encoding="utf-8"), "baz\nbar\nbaz\n")


# ------------------------------------------------------------------------------
# JSON-RPC 2.0 MCP Protocol & Stdio Transport Tests
# ------------------------------------------------------------------------------
class TestFSMCPProtocolServer(unittest.TestCase):
    """Verify JSON-RPC 2.0 MCP lifecycle, tools/list, tools/call, and stdio CLI."""

    def setUp(self) -> None:
        """Create a temporary workspace and bound FSMCPServer instance."""
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="fsmcp_proto_"))
        (self.tmp_dir / "hello.txt").write_text("hello mcp\n", encoding="utf-8")
        self.workspace = fsmcp_server.FSMCPWorkspace(allowed_roots=[self.tmp_dir])
        self.server = fsmcp_server.FSMCPServer(self.workspace)

    def tearDown(self) -> None:
        """Clean up temporary workspace."""
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_mcp_lifecycle_and_stdio_stream_roundtrip(self) -> None:
        """initialize, notifications/initialized, ping, roots/list, tools/list, tools/call."""
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "roots/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "fs_read_file", "arguments": {"path": "hello.txt"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "fs_read_file", "arguments": {"path": ".env"}},
            },
        ]
        in_buf = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        out_buf = io.StringIO()
        self.server.serve_streams(in_buf, out_buf)

        responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
        # Notification produces no response -> 6 responses for 7 messages.
        self.assertEqual(len(responses), 6)

        # Verify initialize response.
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "magi-fsmcp")

        # Verify ping & roots/list.
        self.assertEqual(responses[1]["result"], {})
        self.assertEqual(len(responses[2]["result"]["roots"]), 1)

        # Verify all 8 tools are advertised by tools/list.
        tool_names = {t["name"] for t in responses[3]["result"]["tools"]}
        expected_tools = {
            "fs_list_allowed_directories",
            "fs_read_file",
            "fs_list_directory",
            "fs_directory_tree",
            "fs_search_files",
            "fs_get_file_info",
            "fs_write_file",
            "fs_edit_file",
        }
        self.assertEqual(tool_names, expected_tools)

        # Verify successful tools/call and gate-denied isError=True response.
        self.assertFalse(responses[4]["result"]["isError"])
        self.assertIn("hello mcp", responses[4]["result"]["structuredContent"]["content"])
        self.assertTrue(responses[5]["result"]["isError"])
        self.assertEqual(
            responses[5]["result"]["structuredContent"]["error_code"],
            "PROTECTED_SECRET_BLOCKED",
        )

    def test_stdio_cli_subprocess_smoke(self) -> None:
        """Launch fsmcp_server.py as a real stdio subprocess and verify 2024-11-05 handshake.

        Confirms clean exit on stdin EOF, valid JSON-RPC response on stdout,
        and diagnostic logging isolated strictly to stderr.
        """
        # Step 1: Prepare a single JSON-RPC 2.0 initialize request line.
        payload = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "init-1",
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05"},
                }
            )
            + "\n"
        )
        # Step 2: Execute fsmcp_server.py as a child process with --root.
        proc = subprocess.run(
            [sys.executable, str(MAGI0_DIR / "fsmcp_server.py"), "--root", str(self.tmp_dir)],
            input=payload,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        # Step 3: Verify exit code 0, single stdout JSON line, and stderr logs.
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        resp = json.loads(lines[0])
        self.assertEqual(resp["id"], "init-1")
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")
        # Diagnostic startup log must go strictly to stderr, never stdout.
        self.assertIn("[fsmcp]", proc.stderr)


if __name__ == "__main__":
    unittest.main()
