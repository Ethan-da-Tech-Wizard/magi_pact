#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - FULL END-TO-END TAP-IN, MULTI-HUMAN & HERDER HTTP TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_e2e_tap_in.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Real end-to-end multi-human and live loopback HTTP
#                ThreadingHTTPServer simulation verifying the full MAGI_1 +
#                Herder GUI + tap_in.py lifecycle with zero filesystem or HTTP
#                mocks: invite-only fail-closed gate, host approval and invite
#                card API, multi-seat tap-in, pseudocode plans, claim collision
#                refusal, zero-overwrite close-work candidates, untrusted-data
#                inbox fences, live /api/state and /api/stop controls, and host
#                kick cleanup.
#
# CHANGE HISTORY:
#   2026-12-04  Magi 2  Initial real end-to-end MAGI_1 + tap_in + Herder HTTP
#                       lifecycle test suite conforming to Rule 16.
# ==============================================================================

"""Real end-to-end multi-human and live HTTP lifecycle tests for MAGI_1."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import io
import json
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure magi_1 root is on sys.path for deterministic unittest discovery.
MAGI1_ROOT: Path = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import herder_gui  # noqa: E402
import magi  # noqa: E402
import tap_in  # noqa: E402


class TestEndToEndTapInLifecycle(unittest.TestCase):
    """Full real-filesystem + live-HTTP simulation of a MAGI_1 room lifecycle."""

    def setUp(self) -> None:
        """Create an isolated temp room and start a real loopback Herder server.

        Redirects all magi module path globals to a temporary directory, copies
        JOIN_PROMPT.md into the room, and binds ThreadingHTTPServer to port 0
        (OS-assigned ephemeral loopback port) with zero mocks.
        """
        # Step 1: Allocate an isolated temporary room directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        # Step 2: Snapshot every magi path global for clean restoration in tearDown.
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

        # Step 3: Bind all magi globals to the isolated temp room and create layout.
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

        # Copy canonical JOIN_PROMPT.md into the isolated room if present.
        src_join = MAGI1_ROOT / "JOIN_PROMPT.md"
        if src_join.exists():
            shutil.copy2(src_join, self.root / "JOIN_PROMPT.md")

        # Step 4: Start a real loopback ThreadingHTTPServer on an ephemeral port.
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), herder_gui.HerderHandler)
        self.port = int(self.server.server_address[1])
        self.server_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.server_thread.start()

    def tearDown(self) -> None:
        """Stop the live HTTP server, restore magi globals, and remove temp files."""
        # Step 1: Shut down the loopback HTTP server cleanly.
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=3)

        # Step 2: Restore all original magi module path bindings.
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

        # Step 3: Clean up temporary directory contents.
        self.tmp.cleanup()

    # --------------------------------------------------------------------------
    # Live Loopback HTTP & CLI Invocation Helpers
    # --------------------------------------------------------------------------
    def _http_request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """Execute a real HTTP request against the live loopback Herder server.

        Args:
            method: HTTP verb ('GET' or 'POST').
            path: Request path (e.g. '/api/state' or '/api/stop').
            payload: Optional JSON body dictionary for POST requests.

        Returns:
            Tuple[int, Dict[str, Any]]: (status_code, parsed_json_response).
        """
        # Establish a real TCP loopback connection with valid Host/Origin headers.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers: Dict[str, str] = {
                "Host": f"127.0.0.1:{self.port}",
                "Origin": f"http://127.0.0.1:{self.port}",
            }
            body_bytes: Optional[bytes] = None
            # Serialize JSON payloads with explicit Content-Length for POST guards.
            if payload is not None:
                body_bytes = json.dumps(payload).encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(body_bytes))
            conn.request(method, path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def _run_tap_in(self, argv: List[str]) -> Tuple[int, str]:
        """Run tap_in.main() in-process against the isolated room and capture output.

        Args:
            argv: Command-line arguments for tap_in.py.

        Returns:
            Tuple[int, str]: (exit_code, captured_stdout).
        """
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tap_in.main(argv)
        return rc, buf.getvalue()

    def _run_magi(self, argv: List[str]) -> Tuple[int, str]:
        """Run magi.main() in-process against the isolated room and capture output.

        Converts SystemExit raised by fail-closed guards into a non-zero exit
        code and appends the error text to captured output for clean assertions.

        Args:
            argv: Command-line arguments for magi.py.

        Returns:
            Tuple[int, str]: (exit_code, captured_stdout_and_exit_message).
        """
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = magi.main(argv)
            return rc, buf.getvalue()
        except SystemExit as exc:
            msg = str(exc) if exc.code not in (None, 0) else ""
            code = exc.code if isinstance(exc.code, int) else 1
            combined = buf.getvalue()
            if msg:
                combined = (combined + "\n" + msg).strip()
            return code, combined

    # --------------------------------------------------------------------------
    # Full 8-Stage Real-World Multi-Human + Live HTTP Simulation
    # --------------------------------------------------------------------------
    def test_full_multi_human_tap_in_and_herder_http_lifecycle(self) -> None:
        """Prove the complete invite-only, tap-in, claims, candidate, HTTP, STOP, and kick flow.

        End-to-end invariants verified across 8 stages with zero mocks:
        1. Invite-only mode blocks unapproved handles before any seat dir is created.
        2. Host allowlisting + POST /api/invite issues a valid onboarding card.
        3. Multi-human tap-in assigns isolated <handle>-1 seats and renders JOIN_PROMPT.
        4. Pseudocode-first plans gate claims, and cross-seat claim collisions fail closed.
        5. Close-work candidates isolate edits so live claimed files keep their exact SHA-256.
        6. Peer messages are always wrapped in untrusted-data fences on peek and inbox read.
        7. Live HTTP GET /api/state and POST /api/stop enforce and clear room-wide pauses.
        8. Host kick releases only the target's seat/claims and blocks re-entry.
        """
        # ----------------------------------------------------------------------
        # Stage 1: Host enables invite_only mode in magi_config.json.
        # ----------------------------------------------------------------------
        cfg = magi.load_config()
        cfg["room_name"] = "MAGI_1_E2E_SIM"
        cfg["invite_only"] = True
        magi.atomic_write_json(magi.CONFIG_FILE, cfg)

        # Seed a live workspace file that alex will claim and sam will branch.
        live_app = magi.WORKSPACE_DIR / "app.py"
        original_app_content = (
            '"""Live app module."""\n\n'
            "def greet(name: str) -> str:\n"
            '    return f"Hello, {name}!"\n'
        )
        magi.atomic_write_text(live_app, original_app_content, root=magi.ROOT_DIR)
        original_app_sha = magi.sha256_file(live_app)

        # ----------------------------------------------------------------------
        # Stage 2: Unapproved stranger fails closed on tap_in.py.
        # Invariant: invite_only=True rejects non-allowlisted handles with zero
        # side effects on comms/seats/.
        # ----------------------------------------------------------------------
        rc_stranger, out_stranger = self._run_tap_in(
            ["--user", "stranger", "--cli", "codex", "--no-prompt"]
        )
        self.assertNotEqual(rc_stranger, 0)
        self.assertIn("INVITE REQUIRED", out_stranger)
        self.assertFalse((magi.SEATS_DIR / "stranger-1").exists())

        # ----------------------------------------------------------------------
        # Stage 3: Host approves 'alex' and 'sam' via cmd_allow and generates
        #          an invite card via live HTTP POST /api/invite.
        # Invariant: allowlist persistence and Herder invite API stay in sync.
        # ----------------------------------------------------------------------
        buf_allow = io.StringIO()
        with contextlib.redirect_stdout(buf_allow):
            self.assertEqual(
                magi.cmd_allow(argparse.Namespace(handle="alex", remove=False)), 0
            )
            self.assertEqual(
                magi.cmd_allow(argparse.Namespace(handle="sam", remove=False)), 0
            )
        self.assertEqual(magi.load_allowlist_handles(), {"alex", "sam"})

        # Exercise the live loopback HTTP invite endpoint with realistic GitHub args.
        inv_status, inv_data = self._http_request(
            "POST",
            "/api/invite",
            {
                "transport": "github",
                "target": "https://github.com/example-org/magi-room.git",
                "guest": "alex",
                "note": "Welcome to the E2E room",
            },
        )
        self.assertEqual(inv_status, 200)
        self.assertIn("MAGI_1 ROOM INVITE CARD", inv_data.get("invite_card", ""))
        self.assertEqual(inv_data.get("record", {}).get("guest"), "alex")

        # ----------------------------------------------------------------------
        # Stage 4: 'alex' taps in -> alex-1, writes plan, claims workspace/app.py,
        #          and broadcasts a message to 'all'.
        # Invariant: seat creation, plan scaffolding, file claim, and outbox
        # broadcast all succeed end-to-end for an approved human.
        # ----------------------------------------------------------------------
        rc_alex, out_alex = self._run_tap_in(
            ["--user", "alex", "--cli", "claude", "--no-prompt"]
        )
        self.assertEqual(rc_alex, 0, msg=out_alex)
        self.assertIn("Your Seat ID : alex-1", out_alex)
        self.assertIn("PASTE THIS JOIN PROMPT", out_alex)
        self.assertIn("Tap into this MAGI_1 room", out_alex)
        self.assertTrue((magi.SEATS_DIR / "alex-1" / "presence.json").exists())

        # alex creates mandatory pseudocode plan plans/feature-a.md.
        rc_plan_a, out_plan_a = self._run_magi(
            [
                "plan",
                "feature-a",
                "--seat",
                "alex-1",
                "--goal",
                "Implement greeting enhancements in workspace/app.py",
                "--files",
                "workspace/app.py",
            ]
        )
        self.assertEqual(rc_plan_a, 0, msg=out_plan_a)
        self.assertTrue((magi.PLANS_DIR / "feature-a.md").exists())

        # alex claims workspace/app.py under chunk feature-a.
        rc_claim_a, out_claim_a = self._run_magi(
            [
                "claim",
                "workspace/app.py",
                "--chunk",
                "feature-a",
                "--seat",
                "alex-1",
                "--note",
                "Working on feature-a",
            ]
        )
        self.assertEqual(rc_claim_a, 0, msg=out_claim_a)

        # alex broadcasts a message to all peers.
        rc_send_a, out_send_a = self._run_magi(
            [
                "send",
                "--seat",
                "alex-1",
                "--to",
                "all",
                "--kind",
                "claim",
                "--packet",
                "PKT-FEAT-A",
                "Claimed workspace/app.py for feature-a. Please use candidates/ if close.",
            ]
        )
        self.assertEqual(rc_send_a, 0, msg=out_send_a)

        # ----------------------------------------------------------------------
        # Stage 5: 'sam' taps in -> sam-1, reads alex's fenced message, gets
        #          REFUSED on workspace/app.py claim, stages close-work candidate,
        #          edits candidate, and verifies live workspace/app.py is untouched.
        # ----------------------------------------------------------------------
        rc_sam, out_sam = self._run_tap_in(
            ["--user", "sam", "--cli", "antigravity", "--no-prompt"]
        )
        self.assertEqual(rc_sam, 0, msg=out_sam)
        self.assertIn("Your Seat ID : sam-1", out_sam)
        self.assertIn("alex-1", out_sam)
        self.assertIn("workspace/app.py", out_sam)
        # Orientation card peek must wrap alex-1's message in untrusted-data fences.
        self.assertIn("--- BEGIN UNTRUSTED PEER DATA (seat=alex-1) ---", out_sam)
        self.assertIn("--- END UNTRUSTED PEER DATA ---", out_sam)
        self.assertIn("Claimed workspace/app.py for feature-a", out_sam)

        # sam explicitly reads and acknowledges inbox, verifying untrusted fences.
        rc_inbox_s, out_inbox_s = self._run_magi(["inbox", "--seat", "sam-1", "--all"])
        self.assertEqual(rc_inbox_s, 0, msg=out_inbox_s)
        self.assertIn("--- BEGIN UNTRUSTED PEER DATA (seat=alex-1) ---", out_inbox_s)
        self.assertIn("--- END UNTRUSTED PEER DATA ---", out_inbox_s)
        self.assertIn("Acknowledged 1 message(s).", out_inbox_s)

        # sam creates plans/close-fix.md before attempting a claim or candidate.
        rc_plan_s, out_plan_s = self._run_magi(
            [
                "plan",
                "close-fix",
                "--seat",
                "sam-1",
                "--goal",
                "Stage a close-work fix for workspace/app.py without overwriting alex",
                "--files",
                "workspace/app.py",
            ]
        )
        self.assertEqual(rc_plan_s, 0, msg=out_plan_s)
        self.assertTrue((magi.PLANS_DIR / "close-fix.md").exists())

        # sam tries to claim workspace/app.py -> MUST BE REFUSED (exit != 0).
        rc_claim_s, out_claim_s = self._run_magi(
            [
                "claim",
                "workspace/app.py",
                "--chunk",
                "close-fix",
                "--seat",
                "sam-1",
            ]
        )
        self.assertNotEqual(rc_claim_s, 0)
        self.assertIn("CLAIM REFUSED", out_claim_s)

        # sam stages close-work candidate candidates/sam-1/close-fix/workspace/app.py.
        rc_cand_s, out_cand_s = self._run_magi(
            ["candidate", "close-fix", "workspace/app.py", "--seat", "sam-1"]
        )
        self.assertEqual(rc_cand_s, 0, msg=out_cand_s)
        cand_file = magi.CANDIDATES_DIR / "sam-1" / "close-fix" / "workspace" / "app.py"
        self.assertTrue(cand_file.exists())

        # sam edits the candidate freely; live workspace/app.py MUST stay 100% untouched.
        cand_file.write_text(
            original_app_content + "\n# Candidate close-fix by sam-1\n",
            encoding="utf-8",
        )
        self.assertEqual(live_app.read_text(encoding="utf-8"), original_app_content)
        self.assertEqual(magi.sha256_file(live_app), original_app_sha)

        # ----------------------------------------------------------------------
        # Stage 6: Live HTTP GET /api/state returns 200 OK with alex-1, sam-1,
        #          1 active claim (workspace/app.py), and the room message.
        # Invariant: Herder read-only snapshot mirrors disk state accurately.
        # ----------------------------------------------------------------------
        state_status, state_data = self._http_request("GET", "/api/state")
        self.assertEqual(state_status, 200)
        self.assertFalse(state_data["stop_active"])
        self.assertEqual(state_data["active_count"], 2)
        active_seat_ids = {
            s["seat_id"] for s in state_data["seats"] if s["status"] == "active"
        }
        self.assertEqual(active_seat_ids, {"alex-1", "sam-1"})
        # Confirm only alex-1's claim survived and sam-1's refused claim was never stored.
        self.assertEqual(len(state_data["claims"]), 1)
        self.assertEqual(state_data["claims"][0]["path"], "workspace/app.py")
        self.assertEqual(state_data["claims"][0]["seat_id"], "alex-1")
        # Confirm alex-1's broadcast packet is visible in the Herder recent event feed.
        self.assertTrue(
            any(
                ev.get("from_seat") == "alex-1"
                and "feature-a" in ev.get("text", "")
                for ev in state_data["recent_events"]
            )
        )

        # ----------------------------------------------------------------------
        # Stage 7: Live HTTP POST /api/stop pauses room (tap_in & claim fail
        #          closed); POST /api/stop {"clear": true} resumes cleanly.
        # Invariant: Emergency STOP halts all mutating operations across CLI
        # and onboarding until explicitly cleared.
        # ----------------------------------------------------------------------
        stop_status, stop_data = self._http_request("POST", "/api/stop", {})
        self.assertEqual(stop_status, 200)
        self.assertTrue(stop_data["stop_active"])
        self.assertTrue(magi.STOP_FILE.exists())

        # Further tap_in must fail closed while STOP is active.
        rc_tap_stopped, out_tap_stopped = self._run_tap_in(
            ["--user", "alex", "--cli", "claude", "--no-prompt"]
        )
        self.assertNotEqual(rc_tap_stopped, 0)
        self.assertIn("EMERGENCY STOP IS ACTIVE", out_tap_stopped)

        # Further claim must fail closed while STOP is active.
        rc_claim_stopped, out_claim_stopped = self._run_magi(
            [
                "claim",
                "workspace/helper.py",
                "--chunk",
                "close-fix",
                "--seat",
                "sam-1",
            ]
        )
        self.assertNotEqual(rc_claim_stopped, 0)
        self.assertIn("STOP ACTIVE", out_claim_stopped)

        # Clear STOP via live HTTP POST /api/stop {"clear": true}.
        resume_status, resume_data = self._http_request(
            "POST", "/api/stop", {"clear": True}
        )
        self.assertEqual(resume_status, 200)
        self.assertFalse(resume_data["stop_active"])
        self.assertFalse(magi.STOP_FILE.exists())

        # Verify claiming works cleanly again after resume (sam claims helper.py).
        rc_claim_resumed, out_claim_resumed = self._run_magi(
            [
                "claim",
                "workspace/helper.py",
                "--chunk",
                "close-fix",
                "--seat",
                "sam-1",
            ]
        )
        self.assertEqual(rc_claim_resumed, 0, msg=out_claim_resumed)

        # ----------------------------------------------------------------------
        # Stage 8: Host kicks 'sam' -> sam-1 is released and sam's claims are
        #          cleanly cleared while alex-1's claim stays intact.
        # Invariant: Kicking a handle isolates cleanup to that handle, updates
        # comms/BLOCKED.txt, and blocks subsequent tap-in attempts.
        # ----------------------------------------------------------------------
        buf_kick = io.StringIO()
        with contextlib.redirect_stdout(buf_kick):
            self.assertEqual(
                magi.cmd_kick(argparse.Namespace(handle="sam", no_block=False)), 0
            )

        # Verify sam-1 presence records explicit host kick and clears all claims.
        sam_presence = magi.read_json_safe(magi.SEATS_DIR / "sam-1" / "presence.json")
        self.assertIsInstance(sam_presence, dict)
        self.assertEqual(sam_presence["status"], "released")
        self.assertEqual(sam_presence["release_reason"], "kicked_by_host")

        sam_claims = magi.read_json_safe(magi.SEATS_DIR / "sam-1" / "claims.json")
        self.assertIsInstance(sam_claims, dict)
        self.assertEqual(sam_claims["claims"], [])

        # Confirm live HTTP /api/state reflects only alex-1 active and 1 claim.
        post_kick_status, post_kick_state = self._http_request("GET", "/api/state")
        self.assertEqual(post_kick_status, 200)
        self.assertEqual(post_kick_state["active_count"], 1)
        remaining_paths = [c["path"] for c in post_kick_state["claims"]]
        self.assertEqual(remaining_paths, ["workspace/app.py"])
        self.assertIn("sam", post_kick_state["blocked_handles"])

        # Kicked and blocked sam cannot tap back in.
        rc_sam_retry, out_sam_retry = self._run_tap_in(
            ["--user", "sam", "--cli", "antigravity", "--no-prompt"]
        )
        self.assertNotEqual(rc_sam_retry, 0)
        self.assertIn("ACCESS DENIED", out_sam_retry)


if __name__ == "__main__":
    unittest.main()
