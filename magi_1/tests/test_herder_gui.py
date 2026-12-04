#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - HERDER GUI API, SECURITY & READ-ONLY SNAPSHOT TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_herder_gui.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Deterministic stdlib unittest suite verifying the MAGI_1
#                Herder GUI loopback server: read-only /api/state on stale
#                seats, display sanitization, POST /api/invite card generation
#                and local history persistence, POST /api/block and unblock,
#                symlink-safe POST /api/stop, POST /api/reap, and loopback
#                CSRF Origin/Host + 64 KiB body-size guards.
#
# CHANGE HISTORY:
#   2026-12-04  Magi 2  Initial Herder GUI test suite conforming to Rule 16.
# ==============================================================================

"""Deterministic HTTP and unit tests for magi_1/herder_gui.py."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# Ensure magi_1 root is on sys.path for deterministic unittest discovery.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import herder_gui  # noqa: E402
import magi  # noqa: E402


class TestHerderGui(unittest.TestCase):
    """End-to-end loopback HTTP tests for the MAGI_1 Herder GUI."""

    def setUp(self) -> None:
        """Bind MAGI_1 paths to an isolated temp dir and start a loopback server.

        Uses an ephemeral loopback port (0) in a daemon thread so tests run
        quickly without colliding with any live Herder GUI instance.
        """
        # Step 1: Allocate an isolated temporary room directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        # Step 2: Snapshot original module path bindings for tearDown restoration.
        self._orig_paths = (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.CONFIG_FILE,
        )

        # Step 3: Redirect all magi module paths to the temporary directory.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.SEATS_DIR = magi.COMMS_DIR / "seats"
        magi.PLANS_DIR = self.root / "plans"
        magi.CANDIDATES_DIR = self.root / "candidates"
        magi.SHARED_DIR = self.root / "shared"
        magi.WORKSPACE_DIR = self.root / "workspace"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        magi.BLOCKED_FILE = magi.COMMS_DIR / "BLOCKED.txt"
        magi.CONFIG_FILE = self.root / "magi_config.json"
        magi.ensure_layout()

        # Step 4: Start an ephemeral loopback HTTP server for request testing.
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), herder_gui.HerderHandler)
        self.port = int(self.server.server_address[1])
        self.server_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.server_thread.start()

    def tearDown(self) -> None:
        """Stop the ephemeral HTTP server, restore paths, and clean temp files."""
        # Step 1: Shut down and close the background HTTP server cleanly.
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=3)

        # Step 2: Restore original magi module path globals.
        (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.CONFIG_FILE,
        ) = self._orig_paths

        # Step 3: Remove isolated temporary directory from disk.
        self.tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        raw_body: Optional[bytes] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """Send an HTTP request to the ephemeral loopback server and parse JSON.

        Args:
            method: HTTP verb ('GET' or 'POST').
            path: Request path (e.g. '/api/state').
            payload: Optional JSON-serializable body dictionary.
            headers: Optional extra HTTP headers to send.
            raw_body: Optional raw byte payload overriding payload serialization.

        Returns:
            Tuple[int, Dict[str, Any]]: (http_status_code, decoded_json_dict).
        """
        req_headers: Dict[str, str] = {}
        body_bytes = b""
        if raw_body is not None:
            body_bytes = raw_body
            req_headers["Content-Type"] = "application/json"
        elif payload is not None:
            body_bytes = json.dumps(payload).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body_bytes, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw else {}
            return resp.status, data
        finally:
            conn.close()

    def _seed_stale_seat(self, seat_id: str, handle: str, hours_ago: int = 3) -> Path:
        """Create an active seat on disk whose last_seen timestamp is stale.

        Args:
            seat_id: Seat directory identifier (e.g. 'alex-1').
            handle: Human handle stored in presence.json.
            hours_ago: Age of last_seen in hours (default: 3h > 2h idle law).

        Returns:
            Path: Path to the created seat's presence.json file.
        """
        stale_ts = magi.utc_iso(magi.utc_now() - timedelta(hours=hours_ago))
        seat_dir = magi.SEATS_DIR / seat_id
        seat_dir.mkdir(parents=True, exist_ok=True)
        presence_path = seat_dir / "presence.json"
        magi.atomic_write_json(
            presence_path,
            {
                "seat_id": seat_id,
                "handle": handle,
                "cli": "codex\x1b[31m",
                "host": "workstation",
                "status": "active",
                "joined_at": stale_ts,
                "last_seen": stale_ts,
                "token_sha256": "0" * 64,
            },
        )
        magi.atomic_write_json(seat_dir / "claims.json", {"seat_id": seat_id, "claims": []})
        return presence_path

    def test_state_snapshot_is_read_only_on_stale_seats(self) -> None:
        """Verify build_state_snapshot() never mutates stale seat files on disk."""
        # Step 1: Seed a stale seat and an outbox event containing ANSI escapes.
        presence_path = self._seed_stale_seat("alex-1", "alex", hours_ago=3)
        before_text = presence_path.read_text(encoding="utf-8")
        magi.append_jsonl(
            magi.SEATS_DIR / "alex-1" / "outbox.jsonl",
            {
                "event_id": "alex-1:TEST-1:abcd",
                "timestamp": magi.utc_iso(),
                "from_seat": "alex-1",
                "from_handle": "alex",
                "to": "all",
                "kind": "proposal",
                "packet": "TEST-1",
                "text": "Hello \x1b[31mred\x1b[0m world",
            },
        )

        # Step 2: Poll both build_state_snapshot() and GET /api/state.
        snap = herder_gui.build_state_snapshot()
        status, api_snap = self._request("GET", "/api/state")
        self.assertEqual(status, 200)

        # Step 3: Confirm presence.json on disk was NOT modified by polling.
        after_text = presence_path.read_text(encoding="utf-8")
        self.assertEqual(before_text, after_text)
        self.assertEqual(json.loads(after_text)["status"], "active")

        # Step 4: Confirm stale status, 0 minutes_remaining, sanitization, and new fields.
        self.assertEqual(snap["seats"][0]["status"], "stale")
        self.assertEqual(snap["seats"][0]["minutes_remaining"], 0)
        self.assertEqual(snap["seats"][0]["cli"], "codex")
        self.assertEqual(snap["recent_events"][0]["text"], "Hello red world")
        self.assertIn("blocked_handles", api_snap)
        self.assertIn("invites", api_snap)
        self.assertIn("default_repo_url", api_snap)

    def test_post_invite_generates_card_and_persists_local_history(self) -> None:
        """Verify POST /api/invite builds a full card and saves .magi_local/invites.json."""
        # Step 1: Request a GitHub invite card for a specific guest handle.
        status, data = self._request(
            "POST",
            "/api/invite",
            payload={
                "transport": "github",
                "target": "https://github.com/example/magi-room.git",
                "guest": "Alex_Dev",
                "note": "Take the UI chunk",
            },
        )
        self.assertEqual(status, 200)
        card = data["invite_card"]
        record = data["record"]

        # Step 2: Verify card contents include setup steps, sit command, Windows note, and JOIN_PROMPT.
        self.assertIn("git clone https://github.com/example/magi-room.git", card)
        self.assertIn("python3 magi.py sit --user alex_dev", card)
        self.assertIn("Windows note", card)
        self.assertIn("AGENTS.md", card)
        self.assertEqual(record["transport"], "github")
        self.assertEqual(record["guest"], "alex_dev")

        # Step 3: Confirm invite history was written privately to .magi_local/invites.json.
        invites_path = magi.LOCAL_DIR / "invites.json"
        self.assertTrue(invites_path.exists())
        saved = json.loads(invites_path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["id"], record["id"])

        # Step 4: Confirm invalid transport or empty target fails closed with 400.
        bad_status, _ = self._request(
            "POST", "/api/invite", payload={"transport": "ftp", "target": "x"}
        )
        self.assertEqual(bad_status, 400)

    def test_post_block_and_unblock_updates_blocked_file(self) -> None:
        """Verify POST /api/block blocks and unblocks handles in comms/BLOCKED.txt."""
        # Step 1: Block a handle and verify response and file contents.
        status, data = self._request(
            "POST", "/api/block", payload={"handle": "noisy-peer", "unblock": False}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["blocked_handles"], ["noisy-peer"])
        self.assertIn("noisy-peer", magi.load_blocked_handles())

        # Step 2: Unblock the same handle and confirm it is removed cleanly.
        status2, data2 = self._request(
            "POST", "/api/block", payload={"handle": "noisy-peer", "unblock": True}
        )
        self.assertEqual(status2, 200)
        self.assertEqual(data2["blocked_handles"], [])
        self.assertNotIn("noisy-peer", magi.load_blocked_handles())

    def test_post_stop_activates_and_clears_safely(self) -> None:
        """Verify POST /api/stop creates and clears comms/STOP atomically."""
        # Step 1: Activate STOP via POST /api/stop.
        status, data = self._request("POST", "/api/stop", payload={})
        self.assertEqual(status, 200)
        self.assertTrue(data["stop_active"])
        self.assertTrue(magi.STOP_FILE.exists())

        # Step 2: Clear STOP via POST /api/stop with clear=true.
        status2, data2 = self._request("POST", "/api/stop", payload={"clear": True})
        self.assertEqual(status2, 200)
        self.assertFalse(data2["stop_active"])
        self.assertFalse(magi.STOP_FILE.exists())

    def test_post_reap_reaps_stale_seats(self) -> None:
        """Verify POST /api/reap physically releases stale seats on disk."""
        # Step 1: Seed a stale seat (>2h idle).
        presence_path = self._seed_stale_seat("idle-1", "idle", hours_ago=3)

        # Step 2: Trigger explicit reap via POST /api/reap.
        status, data = self._request("POST", "/api/reap", payload={})
        self.assertEqual(status, 200)
        self.assertEqual(data["reaped"], ["idle-1"])

        # Step 3: Verify presence.json on disk is now marked released.
        updated = json.loads(presence_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["status"], "released")

    def test_csrf_origin_host_and_body_size_guards(self) -> None:
        """Verify foreign Origins, non-loopback Hosts, and oversized bodies are rejected."""
        # Step 1: Foreign Origin header must be rejected with 403 Forbidden.
        status_evil, _ = self._request(
            "POST",
            "/api/stop",
            payload={},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status_evil, 403)
        self.assertFalse(magi.STOP_FILE.exists())

        # Step 2: Subdomain spoofing Origin (http://localhost.evil.example) must fail 403.
        status_spoof, _ = self._request(
            "POST",
            "/api/stop",
            payload={},
            headers={"Origin": "http://localhost.evil.example"},
        )
        self.assertEqual(status_spoof, 403)

        # Step 3: Non-loopback Host header must be rejected with 403 Forbidden.
        status_host, _ = self._request(
            "POST",
            "/api/stop",
            payload={},
            headers={"Host": "evil.example:8781"},
        )
        self.assertEqual(status_host, 403)

        # Step 4: Body exceeding 65536 bytes must be rejected with 413.
        oversized = b'{"note":"' + (b"A" * 70000) + b'"}'
        status_big, _ = self._request("POST", "/api/invite", raw_body=oversized)
        self.assertEqual(status_big, 413)

    def test_sanitize_repo_url_strips_embedded_credentials(self) -> None:
        """Verify sanitize_repo_url strips username/password from Git URLs."""
        # Confirm HTTP userinfo is removed while keeping scheme, host, and path.
        raw = "https://alice:placeholder_pass@example.com/org/magi-room.git"
        cleaned = herder_gui.sanitize_repo_url(raw)
        self.assertEqual(cleaned, "https://example.com/org/magi-room.git")


if __name__ == "__main__":
    unittest.main()
