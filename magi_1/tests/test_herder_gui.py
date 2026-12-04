#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - HERDER GUI API, SECURITY & READ-ONLY SNAPSHOT TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_herder_gui.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Deterministic stdlib unittest suite verifying the MAGI_1
#                Herder GUI loopback server: read-only /api/state on stale
#                seats, plans & candidates drift detection, display
#                sanitization, POST /api/invite card generation with
#                auto-allow, POST /api/access_mode, POST /api/allow,
#                POST /api/kick (with & without block), POST /api/check safety
#                gate, POST /api/block and unblock, symlink-safe POST /api/stop,
#                POST /api/reap, and loopback CSRF Origin/Host + 64 KiB guards.
#
# CHANGE HISTORY:
#   2026-12-04  Magi 2  Initial Herder GUI test suite conforming to Rule 16.
#   2026-12-04  Magi 2  Added tests for /api/access_mode, /api/allow, invite
#                       auto-allow, /api/kick, /api/check, plans, and
#                       candidate BASE_SHA256 drift detection.
# ==============================================================================

"""Deterministic HTTP and unit tests for magi_1/herder_gui.py."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import ssl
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
            magi.ALLOWLIST_FILE,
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
        magi.ALLOWLIST_FILE = magi.COMMS_DIR / "ALLOWLIST.txt"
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
            magi.ALLOWLIST_FILE,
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

    def test_post_access_mode_toggles_invite_only_config(self) -> None:
        """Verify POST /api/access_mode updates magi_config.json and /api/state.

        Confirms atomic persistence of invite_only in magi_config.json,
        propagation into the read-only /api/state snapshot, and fail-closed
        rejection of non-boolean payloads.
        """
        # Step 1: Enable invite-only mode and verify response, config, and /api/state.
        status, data = self._request(
            "POST", "/api/access_mode", payload={"invite_only": True}
        )
        # Confirm HTTP 200 and persisted boolean flag on disk and in /api/state.
        self.assertEqual(status, 200)
        self.assertTrue(data["invite_only"])
        self.assertTrue(magi.load_config().get("invite_only"))
        _, state_on = self._request("GET", "/api/state")
        self.assertTrue(state_on["invite_only"])

        # Step 2: Disable invite-only mode and confirm open room restored.
        status2, data2 = self._request(
            "POST", "/api/access_mode", payload={"invite_only": False}
        )
        # Verify open-room state is persisted back to magi_config.json.
        self.assertEqual(status2, 200)
        self.assertFalse(data2["invite_only"])
        self.assertFalse(magi.load_config().get("invite_only"))

        # Step 3: Non-boolean invite_only payload must fail closed with 400.
        bad_status, _ = self._request(
            "POST", "/api/access_mode", payload={"invite_only": "yes"}
        )
        self.assertEqual(bad_status, 400)

    def test_post_allow_adds_and_removes_handles(self) -> None:
        """Verify POST /api/allow adds and removes handles in comms/ALLOWLIST.txt.

        Confirms slug normalization, atomic allowlist persistence, visibility
        in /api/state, and clean removal.
        """
        # Step 1: Approve a mixed-case handle and confirm slug normalization.
        status, data = self._request(
            "POST", "/api/allow", payload={"handle": "Alice_01", "remove": False}
        )
        # Verify the normalized handle appears in the response, disk file, and state.
        self.assertEqual(status, 200)
        self.assertEqual(data["allowlist"], ["alice_01"])
        self.assertIn("alice_01", magi.load_allowlist_handles())
        _, state = self._request("GET", "/api/state")
        self.assertEqual(state["allowlist"], ["alice_01"])

        # Step 2: Remove the handle and verify allowlist becomes empty.
        status2, data2 = self._request(
            "POST", "/api/allow", payload={"handle": "alice_01", "remove": True}
        )
        # Confirm removal is reflected both in JSON response and ALLOWLIST.txt.
        self.assertEqual(status2, 200)
        self.assertEqual(data2["allowlist"], [])
        self.assertNotIn("alice_01", magi.load_allowlist_handles())

    def test_post_invite_auto_allows_guest_in_invite_only_mode(self) -> None:
        """Verify POST /api/invite auto-approves guests when invite_only is enabled.

        Tests both the default auto-allow behavior in invite-only rooms and
        explicit auto_allow=False opt-out for a second guest.
        """
        # Step 1: Enable invite-only mode first via /api/access_mode.
        status_mode, _ = self._request(
            "POST", "/api/access_mode", payload={"invite_only": True}
        )
        self.assertEqual(status_mode, 200)

        # Step 2: Generate an invite without explicit auto_allow (defaults True in invite-only).
        status, data = self._request(
            "POST",
            "/api/invite",
            payload={
                "transport": "github",
                "target": "https://github.com/example/magi-room.git",
                "guest": "alex",
            },
        )
        # Confirm guest handle was automatically added to comms/ALLOWLIST.txt.
        self.assertEqual(status, 200)
        self.assertTrue(data["auto_allowed"])
        self.assertIn("alex", data["allowlist"])
        self.assertIn("alex", magi.load_allowlist_handles())

        # Step 3: Explicit auto_allow=False must not add the new guest to ALLOWLIST.txt.
        status2, data2 = self._request(
            "POST",
            "/api/invite",
            payload={
                "transport": "lan",
                "target": "/srv/magi_1",
                "guest": "bob",
                "auto_allow": False,
            },
        )
        # Verify bob was excluded from the allowlist while invite still succeeded.
        self.assertEqual(status2, 200)
        self.assertFalse(data2["auto_allowed"])
        self.assertNotIn("bob", data2["allowlist"])
        self.assertNotIn("bob", magi.load_allowlist_handles())

    def test_post_kick_releases_seat_and_optional_block(self) -> None:
        """Verify POST /api/kick releases seat, clears claims, and honors block flag.

        Confirms seat-level kick with block=False leaves the handle unblocked,
        block=True adds the handle to comms/BLOCKED.txt, and path-traversal
        seat IDs fail closed with HTTP 400.
        """
        # Step 1: Seed two active seats with non-expired claims on disk.
        future_exp = magi.utc_iso(magi.utc_now() + timedelta(hours=1))
        for seat_id, handle in (("peer-1", "peer"), ("trouble-1", "trouble")):
            self._seed_stale_seat(seat_id, handle, hours_ago=0)
            magi.atomic_write_json(
                magi.SEATS_DIR / seat_id / "claims.json",
                {
                    "seat_id": seat_id,
                    "claims": [
                        {
                            "path": f"workspace/{seat_id}.py",
                            "chunk": "demo",
                            "claimed_at": magi.utc_iso(),
                            "expires_at": future_exp,
                        }
                    ],
                },
            )

        # Step 2: Kick peer-1 with block=False; seat released, claims cleared, not blocked.
        status1, data1 = self._request(
            "POST",
            "/api/kick",
            payload={"seat_id": "peer-1", "reason": "done_early", "block": False},
        )
        # Confirm presence.json is released with custom reason and claims.json is empty.
        self.assertEqual(status1, 200)
        self.assertEqual(data1, {"kicked": "peer-1", "blocked": False})
        p1 = json.loads((magi.SEATS_DIR / "peer-1" / "presence.json").read_text(encoding="utf-8"))
        c1 = json.loads((magi.SEATS_DIR / "peer-1" / "claims.json").read_text(encoding="utf-8"))
        self.assertEqual(p1["status"], "released")
        self.assertEqual(p1["release_reason"], "done_early")
        self.assertEqual(c1["claims"], [])
        self.assertNotIn("peer", magi.load_blocked_handles())

        # Step 3: Kick trouble-1 with block=True; seat released, claims cleared, and blocked.
        status2, data2 = self._request(
            "POST",
            "/api/kick",
            payload={"seat_id": "trouble-1", "reason": "spam", "block": True},
        )
        # Verify trouble-1 is released, claims cleared, and handle added to BLOCKED.txt.
        self.assertEqual(status2, 200)
        self.assertEqual(data2, {"kicked": "trouble-1", "blocked": True})
        p2 = json.loads((magi.SEATS_DIR / "trouble-1" / "presence.json").read_text(encoding="utf-8"))
        c2 = json.loads((magi.SEATS_DIR / "trouble-1" / "claims.json").read_text(encoding="utf-8"))
        self.assertEqual(p2["status"], "released")
        self.assertEqual(c2["claims"], [])
        self.assertIn("trouble", magi.load_blocked_handles())

        # Step 4: Invalid seat_id with traversal must be rejected with 400.
        bad_status, _ = self._request(
            "POST", "/api/kick", payload={"seat_id": "../evil", "block": False}
        )
        self.assertEqual(bad_status, 400)

    def test_post_check_runs_all_five_safety_gates_clean_and_catches_threats(self) -> None:
        """Verify POST /api/check returns ok=True across all 5 gates and catches threats.

        Confirms structured JSON output containing rule16, claims, handoff,
        pii, and threats buckets with zero findings on a clean isolated room,
        and verifies a planted double-extension file flips ok=False.
        """
        # Step 1: Invoke POST /api/check against the clean isolated temp room.
        status, data = self._request("POST", "/api/check", payload={})
        # Step 2: Confirm overall ok=True and all five gate arrays are empty.
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        gates = data["gates"]
        self.assertEqual(gates["rule16"], [])
        self.assertEqual(gates["claims"], [])
        self.assertEqual(gates["handoff"], [])
        self.assertEqual(gates["pii"], [])
        self.assertEqual(gates["threats"], [])

        # Step 3: Plant a disguised double-extension file in workspace/ and re-check.
        lure_file = magi.WORKSPACE_DIR / "notes.pdf.exe"
        magi.atomic_write_text(lure_file, "harmless test bytes\n", root=magi.ROOT_DIR)
        status2, data2 = self._request("POST", "/api/check", payload={})
        self.assertEqual(status2, 200)
        self.assertFalse(data2["ok"])
        self.assertTrue(len(data2["gates"]["threats"]) >= 1)

    def test_state_includes_plans_and_candidate_drift_detection(self) -> None:
        """Verify /api/state lists plans (excluding template) and detects candidate drift.

        Seeds a plan file alongside TEMPLATE_CHUNK_SPEC.md and a staged
        candidate with BASE_SHA256.json, verifying In Sync before live edits
        and drifted=True after the live file changes.
        """
        # Step 1: Seed TEMPLATE_CHUNK_SPEC.md (must be excluded) and a real chunk plan.
        magi.atomic_write_text(
            magi.PLANS_DIR / "TEMPLATE_CHUNK_SPEC.md", "# Template\n", root=magi.ROOT_DIR
        )
        magi.atomic_write_text(
            magi.PLANS_DIR / "ui-refresh.md", "# Chunk Plan: ui-refresh\n", root=magi.ROOT_DIR
        )

        # Step 2: Seed a live workspace file and a matching candidate BASE_SHA256.json.
        live_file = magi.WORKSPACE_DIR / "app.txt"
        magi.atomic_write_text(live_file, "version 1\n", root=magi.ROOT_DIR)
        base_hash = magi.sha256_file(live_file)
        cand_dir = magi.CANDIDATES_DIR / "alex-1" / "ui-refresh"
        cand_dir.mkdir(parents=True, exist_ok=True)
        magi.atomic_write_json(
            cand_dir / "BASE_SHA256.json",
            {
                "seat_id": "alex-1",
                "chunk_id": "ui-refresh",
                "files": {
                    "workspace/app.txt": {
                        "base_sha256": base_hash,
                        "copied_at": magi.utc_iso(),
                    }
                },
            },
        )

        # Step 3: Poll /api/state and confirm plan listed (no template) and candidate In Sync.
        status, snap = self._request("GET", "/api/state")
        self.assertEqual(status, 200)
        # Confirm TEMPLATE_CHUNK_SPEC.md is excluded and plan metadata is populated.
        self.assertEqual(len(snap["plans"]), 1)
        self.assertEqual(snap["plans"][0]["chunk_id"], "ui-refresh")
        self.assertEqual(snap["plans"][0]["file"], "plans/ui-refresh.md")
        self.assertTrue(snap["plans"][0]["modified"])

        # Confirm candidate entry reports matching SHA-256 hashes and drifted=False.
        self.assertEqual(len(snap["candidates"]), 1)
        cand = snap["candidates"][0]
        self.assertEqual(cand["seat_id"], "alex-1")
        self.assertEqual(cand["chunk_id"], "ui-refresh")
        self.assertEqual(len(cand["files"]), 1)
        self.assertEqual(cand["files"][0]["path"], "workspace/app.txt")
        self.assertEqual(cand["files"][0]["base_sha256"], base_hash)
        self.assertEqual(cand["files"][0]["live_sha256"], base_hash)
        self.assertFalse(cand["files"][0]["drifted"])

        # Step 4: Modify live file and confirm /api/state flags drifted=True.
        magi.atomic_write_text(live_file, "version 2 changed\n", root=magi.ROOT_DIR)
        new_hash = magi.sha256_file(live_file)
        status2, snap2 = self._request("GET", "/api/state")
        # Confirm base_sha256 stays unchanged while live_sha256 updates and drifted=True.
        self.assertEqual(status2, 200)
        file_entry = snap2["candidates"][0]["files"][0]
        self.assertEqual(file_entry["base_sha256"], base_hash)
        self.assertEqual(file_entry["live_sha256"], new_hash)
        self.assertTrue(file_entry["drifted"])

    def test_post_work_mode_updates_config_and_state(self) -> None:
        """Verify POST /api/work_mode switches solo/pair/group and updates /api/state.

        Confirms work_mode, active_humans, and human_limit appear in /api/state,
        valid modes persist atomically to magi_config.json, and invalid modes
        fail closed with HTTP 400.
        """
        # Step 1: Seed two active seats for alice (same human) and one for bob.
        self._seed_stale_seat("alice-1", "alice", hours_ago=0)
        self._seed_stale_seat("alice-2", "alice", hours_ago=0)
        self._seed_stale_seat("bob-1", "bob", hours_ago=0)

        # Step 2: Verify initial /api/state exposes group mode, limit 0, and distinct humans.
        status_init, snap_init = self._request("GET", "/api/state")
        self.assertEqual(status_init, 200)
        self.assertEqual(snap_init["work_mode"], "group")
        self.assertEqual(snap_init["human_limit"], 0)
        self.assertEqual(snap_init["active_humans"], ["alice", "bob"])

        # Step 3: Switch to solo, pair, and back to group via POST /api/work_mode.
        for mode_name, expected_limit in (("solo", 1), ("pair", 2), ("group", 0)):
            status_m, data_m = self._request(
                "POST", "/api/work_mode", payload={"work_mode": mode_name}
            )
            # Confirm HTTP 200, response fields, persisted config, and /api/state.
            self.assertEqual(status_m, 200)
            self.assertEqual(data_m["work_mode"], mode_name)
            self.assertEqual(data_m["human_limit"], expected_limit)
            self.assertEqual(magi.load_config().get("work_mode"), mode_name)
            _, snap_m = self._request("GET", "/api/state")
            self.assertEqual(snap_m["work_mode"], mode_name)
            self.assertEqual(snap_m["human_limit"], expected_limit)

        # Step 4: Invalid work_mode value must fail closed with HTTP 400.
        bad_status, _ = self._request(
            "POST", "/api/work_mode", payload={"work_mode": "invalid"}
        )
        self.assertEqual(bad_status, 400)

    def test_security_headers_on_html_and_json_responses(self) -> None:
        """Verify strict security headers are present on GET / and GET /api/state.

        Confirms nosniff, DENY framing, no-referrer, Permissions-Policy, and
        content-type-appropriate Content-Security-Policy on both HTML and JSON.
        """
        # Step 1: Inspect HTTP headers returned by GET / (HTML dashboard).
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/")
            resp_html = conn.getresponse()
            _ = resp_html.read()
            self.assertEqual(resp_html.status, 200)
            html_headers = {k.lower(): v for k, v in resp_html.getheaders()}
        finally:
            conn.close()

        # Verify universal hardening headers and HTML-specific CSP directives.
        self.assertEqual(html_headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(html_headers.get("x-frame-options"), "DENY")
        self.assertEqual(html_headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(
            html_headers.get("permissions-policy"),
            "camera=(), microphone=(), geolocation=()",
        )
        self.assertIn("default-src 'self'", html_headers.get("content-security-policy", ""))
        self.assertIn("frame-ancestors 'none'", html_headers.get("content-security-policy", ""))
        self.assertIn("object-src 'none'", html_headers.get("content-security-policy", ""))

        # Step 2: Inspect HTTP headers returned by GET /api/state (JSON API).
        conn_api = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn_api.request("GET", "/api/state")
            resp_json = conn_api.getresponse()
            _ = resp_json.read()
            self.assertEqual(resp_json.status, 200)
            json_headers = {k.lower(): v for k, v in resp_json.getheaders()}
        finally:
            conn_api.close()

        # Verify universal hardening headers and strict default-src 'none' JSON CSP.
        self.assertEqual(json_headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(json_headers.get("x-frame-options"), "DENY")
        self.assertEqual(json_headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(
            json_headers.get("content-security-policy"),
            "default-src 'none'; frame-ancestors 'none'",
        )

    def test_loopback_origin_accepts_https_loopback_and_rejects_foreign(self) -> None:
        """Verify is_valid_loopback_origin accepts http/https loopback and rejects foreign.

        Confirms https://127.0.0.1:8781 and https://localhost:8781 pass while
        https://evil.example and http://127.0.0.1.evil.example are rejected.
        """
        # Step 1: Confirm HTTP and HTTPS loopback origins are accepted.
        self.assertTrue(herder_gui.is_valid_loopback_origin("https://127.0.0.1:8781"))
        self.assertTrue(herder_gui.is_valid_loopback_origin("http://127.0.0.1:8781"))
        self.assertTrue(herder_gui.is_valid_loopback_origin("https://localhost:8781"))
        self.assertTrue(herder_gui.is_valid_loopback_origin("http://localhost:8781"))

        # Step 2: Confirm foreign or spoofed origins are strictly rejected.
        self.assertFalse(herder_gui.is_valid_loopback_origin("https://evil.example"))
        self.assertFalse(herder_gui.is_valid_loopback_origin("http://evil.example:8781"))
        self.assertFalse(
            herder_gui.is_valid_loopback_origin("https://127.0.0.1.evil.example")
        )

    def test_ensure_local_tls_cert_and_build_tls_context(self) -> None:
        """Verify ensure_local_tls_cert generates PEM files and build_tls_context enforces TLS 1.2+.

        Skips gracefully only when openssl is not installed on the host machine.
        """
        # Skip gracefully if openssl is unavailable on this test host.
        if shutil.which("openssl") is None:
            self.skipTest("openssl is not installed on this host")

        # Step 1: Generate loopback cert/key inside the isolated .magi_local dir.
        cert_path, key_path = herder_gui.ensure_local_tls_cert(magi.LOCAL_DIR)
        self.assertEqual(cert_path, magi.LOCAL_DIR / "herder_cert.pem")
        self.assertEqual(key_path, magi.LOCAL_DIR / "herder_key.pem")
        self.assertTrue(cert_path.exists())
        self.assertTrue(key_path.exists())
        if os.name == "posix":
            # Confirm private key is locked to owner read/write (0o600).
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)

        # Step 2: Build the TLS server context and verify TLSv1.2 minimum floor.
        ctx = herder_gui.build_tls_context(cert_path, key_path)
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)


if __name__ == "__main__":
    unittest.main()
