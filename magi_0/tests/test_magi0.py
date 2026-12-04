#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - PERSONAL 32-SEAT FLEET TEST SUITE
# ==============================================================================
# PROGRAM:       magi_0/tests/test_magi0.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       Deterministic stdlib unittest suite verifying 32-seat
#                first-come-first-served seating, outbox messaging, claim
#                collision refusal, and STOP brake in scrubbed MAGI_0.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_0 test suite conforming to Rule 16.
# ==============================================================================

"""Deterministic unit tests for MAGI_0."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

# Add magi_0 root to sys.path for reliable test discovery.
MAGI0_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI0_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI0_ROOT))

import magi  # noqa: E402


class TestMagi0Fleet(unittest.TestCase):
    """End-to-end tests for the scrubbed 32-seat MAGI_0 personal fleet bus."""

    def setUp(self) -> None:
        """Bind MAGI_0 module paths to an isolated temporary directory.

        Ensures tests never touch or pollute real fleet directories.
        """
        # Step 1: Allocate a fresh temporary workspace directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # Step 2: Save original module-level path bindings.
        self._orig = (magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE)
        # Step 3: Redirect all MAGI_0 paths to the temporary directory.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        magi.ensure_layout()

    def tearDown(self) -> None:
        """Restore original module paths and delete the temp workspace."""
        # Step 1: Restore saved path globals.
        magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE = self._orig
        # Step 2: Remove temp files cleanly.
        self.tmp.cleanup()

    def test_first_come_first_served_seats_and_mail(self) -> None:
        """Verify lowest open seats (1, 2) are assigned and mail delivers cleanly."""
        # Step 1: Seat two agents on two simulated personal nodes.
        self.assertEqual(magi.main(["sit", "--cli", "claude", "--host", "node-a"]), 0)
        self.assertEqual(magi.main(["sit", "--cli", "codex", "--host", "node-b"]), 0)
        self.assertTrue((magi.COMMS_DIR / "agent1" / "presence.json").exists())
        self.assertTrue((magi.COMMS_DIR / "agent2" / "presence.json").exists())

        # Step 2: Send mail from Seat 1 to Seat 2 and acknowledge in Seat 2's inbox.
        self.assertEqual(
            magi.main(
                [
                    "send",
                    "--seat",
                    "1",
                    "--to",
                    "2",
                    "--kind",
                    "result",
                    "--packet",
                    "M1-TEST",
                    "Build verified.",
                ]
            ),
            0,
        )
        self.assertEqual(magi.main(["inbox", "--seat", "2", "--all"]), 0)
        # Step 3: Confirm Seat 2 recorded the acknowledged event ID in cursor.json.
        cursor = json.loads((magi.COMMS_DIR / "agent2" / "cursor.json").read_text())
        self.assertEqual(len(cursor["seen_ids"]), 1)

    def test_claim_collision_and_stop_brake(self) -> None:
        """Verify overlapping claims are refused and STOP halts mutating calls."""
        # Step 1: Seat Magi 1 and Magi 2.
        magi.main(["sit", "--cli", "claude", "--host", "node-a"])
        magi.main(["sit", "--cli", "gemini", "--host", "node-b"])

        # Step 2: Magi 1 claims src/core.py; Magi 2's overlapping claim is refused.
        self.assertEqual(magi.main(["claim", "src/core.py", "--seat", "1"]), 0)
        self.assertEqual(magi.main(["claim", "src/core.py", "--seat", "2"]), 1)

        # Step 3: Activate STOP and confirm new joins fail closed.
        magi.main(["stop"])
        with self.assertRaises(SystemExit):
            magi.main(["sit", "--cli", "codex", "--host", "node-c"])
        # Step 4: Clear STOP and verify seating resumes.
        magi.main(["stop", "--clear"])
        self.assertEqual(magi.main(["sit", "--cli", "codex", "--host", "node-c"]), 0)

    def test_two_hour_idle_force_leave_law(self) -> None:
        """Verify MAGI_0 force-releases any seat inactive for >= 2 hours (120m)."""
        from datetime import timedelta

        # Step 1: Seat Magi 1 and claim a file.
        magi.main(["sit", "--cli", "claude", "--host", "node-a"])
        magi.main(["claim", "src/idle.py", "--seat", "1"])

        # Step 2: Backdate Magi 1's last_seen to 121 minutes ago.
        p_path = magi.seat_dir(1) / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=121))
        p_path.write_text(json.dumps(presence), encoding="utf-8")

        # Step 3: Run reap and confirm Seat 1 is force-released and claims cleared.
        reaped = magi.reap_idle_seats()
        self.assertEqual(reaped, [1])
        updated = json.loads(p_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["status"], "released")
        self.assertEqual(updated["release_reason"], "idle_timeout_120m")
        self.assertEqual(len(magi.collect_active_claims()), 0)


if __name__ == "__main__":
    unittest.main()
