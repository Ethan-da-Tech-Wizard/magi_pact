#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - COMPREHENSIVE ENGINE, COLLISION, CANDIDATE & SAFETY TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_magi1.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       Deterministic stdlib unittest suite verifying unlimited
#                namespaced seats, per-seat outbox messaging, pseudocode-first
#                plan gating, cross-seat claim collision refusal, close-work
#                candidate lanes, STOP brake, handle blocklist, and Rule 16.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_1 test suite conforming to Rule 16.
# ==============================================================================

"""Deterministic unit tests for MAGI_1."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

# Add magi_1 root to import path for deterministic test discovery.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import check_magi1  # noqa: E402
import magi  # noqa: E402


class TestMagi1Engine(unittest.TestCase):
    """End-to-end tests for MAGI_1 seats, comms, plans, claims, and safety."""

    def setUp(self) -> None:
        """Create an isolated temporary MAGI_1 directory for every test case.

        Rebinds module-level path globals to a fresh TemporaryDirectory so tests
        never touch or pollute real workspace state.
        """
        # Step 1: Allocate a fresh temporary workspace directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # Step 2: Snapshot original module-level paths for clean restoration.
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
        # Step 3: Point every MAGI_1 directory constant at the isolated temp dir.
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

    def tearDown(self) -> None:
        """Restore original module paths and clean up temporary files.

        Ensures zero state leakage between consecutive test methods.
        """
        # Step 1: Restore original module-level path bindings.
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
        # Step 2: Remove the temporary directory tree from disk.
        self.tmp.cleanup()

    def test_unlimited_namespaced_seats_and_messaging(self) -> None:
        """Verify multiple humans can take unlimited seats and exchange mail."""
        # Step 1: Seat two agents for alice and one for bob.
        self.assertEqual(magi.main(["sit", "--user", "alice", "--cli", "claude"]), 0)
        self.assertEqual(magi.main(["sit", "--user", "alice", "--cli", "codex"]), 0)
        self.assertEqual(magi.main(["sit", "--user", "bob", "--cli", "gemini"]), 0)

        # Step 2: Verify each seat gets its own isolated directory.
        self.assertTrue((magi.SEATS_DIR / "alice-1" / "presence.json").exists())
        self.assertTrue((magi.SEATS_DIR / "alice-2" / "presence.json").exists())
        self.assertTrue((magi.SEATS_DIR / "bob-1" / "presence.json").exists())

        # Step 3: Send a message from alice-1 to bob-1 and verify delivery.
        rc = magi.main(
            [
                "send",
                "--seat",
                "alice-1",
                "--to",
                "bob-1",
                "--kind",
                "proposal",
                "--packet",
                "TEST-01",
                "Ready to build the parser module.",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(magi.main(["inbox", "--seat", "bob-1", "--all"]), 0)

        # Step 4: Verify bob-1's cursor acknowledged the event.
        cursor = json.loads((magi.SEATS_DIR / "bob-1" / "cursor.json").read_text())
        self.assertEqual(len(cursor["seen_ids"]), 1)

    def test_pseudocode_gate_and_claim_collision_refusal(self) -> None:
        """Verify claims require a plan and refuse overlapping claims across seats.

        Tests both exact-file collisions and ancestor-directory collisions.
        """
        # Step 0: Seat two distinct humans (alice and bob) in the room.
        magi.main(["sit", "--user", "alice", "--cli", "claude"])
        magi.main(["sit", "--user", "bob", "--cli", "codex"])

        # Step 1: Claiming without a plan must fail closed.
        with self.assertRaises(SystemExit):
            magi.main(["claim", "workspace/app.py", "--chunk", "auth-slice", "--seat", "alice-1"])

        # Step 2: Create the pseudocode plan, then claim succeeds.
        self.assertEqual(
            magi.main(
                [
                    "plan",
                    "auth-slice",
                    "--goal",
                    "Add login handler",
                    "--files",
                    "workspace/app.py",
                    "--seat",
                    "alice-1",
                ]
            ),
            0,
        )
        self.assertEqual(
            magi.main(["claim", "workspace/app.py", "--chunk", "auth-slice", "--seat", "alice-1"]),
            0,
        )

        # Step 3: Bob attempting to claim the same file (or parent dir) is refused.
        magi.main(
            [
                "plan",
                "bob-slice",
                "--goal",
                "Touch app",
                "--files",
                "workspace/app.py",
                "--seat",
                "bob-1",
            ]
        )
        rc_exact = magi.main(["claim", "workspace/app.py", "--chunk", "bob-slice", "--seat", "bob-1"])
        rc_parent = magi.main(["claim", "workspace", "--chunk", "bob-slice", "--seat", "bob-1"])
        self.assertEqual(rc_exact, 1)
        self.assertEqual(rc_parent, 1)

    def test_candidate_lane_preserves_live_file(self) -> None:
        """Verify close-work candidates copy source and record SHA-256 base hash."""
        magi.main(["sit", "--user", "bob", "--cli", "gemini"])
        target = magi.WORKSPACE_DIR / "shared_module.py"
        target.write_text("# original content\n", encoding="utf-8")

        # Step 1: Create candidate copy.
        rc = magi.main(["candidate", "close-edit", "workspace/shared_module.py", "--seat", "bob-1"])
        self.assertEqual(rc, 0)

        # Step 2: Verify candidate file and BASE_SHA256.json exist cleanly.
        cand_file = magi.CANDIDATES_DIR / "bob-1" / "close-edit" / "workspace" / "shared_module.py"
        meta_file = magi.CANDIDATES_DIR / "bob-1" / "close-edit" / "BASE_SHA256.json"
        self.assertTrue(cand_file.exists())
        self.assertTrue(meta_file.exists())
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        self.assertIn("workspace/shared_module.py", meta["files"])

    def test_stop_brake_and_blocklist(self) -> None:
        """Verify STOP halts mutating commands and blocklist hides blocked handles.

        Confirms fail-closed enforcement during emergency STOP and verifies that
        blocked handles are excluded from room event reads.
        """
        # Step 1: Seat alice and activate the room-wide emergency STOP brake.
        magi.main(["sit", "--user", "alice", "--cli", "claude"])
        magi.main(["stop", "--reason", "Maintenance check"])
        # Step 2: Verify mutating commands fail closed while STOP is active.
        with self.assertRaises(SystemExit):
            magi.main(["sit", "--user", "bob", "--cli", "codex"])
        # Step 3: Clear STOP and verify bob can now sit down normally.
        magi.main(["stop", "--clear"])
        self.assertEqual(magi.main(["sit", "--user", "bob", "--cli", "codex"]), 0)

        # Step 4: Have bob post a message, then block bob and verify filtering.
        magi.main(
            [
                "send",
                "--seat",
                "bob-1",
                "--to",
                "all",
                "--kind",
                "question",
                "--packet",
                "Q1",
                "Hello room",
            ]
        )
        self.assertEqual(len(magi.collect_room_events()), 1)
        magi.main(["block", "bob"])
        self.assertEqual(len(magi.collect_room_events()), 0)

    def test_two_hour_idle_force_leave_and_herder_snapshot(self) -> None:
        """Verify seats inactive >= 2 hours are force-released and claims cleared.

        Also verifies herder_gui.build_state_snapshot() reflects active and
        auto-released seats accurately.
        """
        import herder_gui  # noqa: E402
        from datetime import timedelta

        # Step 1: Seat alice-1 and claim a file after creating a plan.
        magi.main(["sit", "--user", "alice", "--cli", "claude"])
        magi.main(["plan", "idle-test", "--goal", "Test idle law", "--files", "workspace/x.py", "--seat", "alice-1"])
        magi.main(["claim", "workspace/x.py", "--chunk", "idle-test", "--seat", "alice-1"])

        # Step 2: Backdate alice-1's last_seen to 125 minutes ago (> 2 hours).
        p_path = magi.SEATS_DIR / "alice-1" / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=125))
        p_path.write_text(json.dumps(presence), encoding="utf-8")

        # Step 3: Build Herder snapshot and confirm alice-1 was auto-released.
        snap = herder_gui.build_state_snapshot()
        self.assertEqual(snap["active_count"], 0)
        self.assertEqual(snap["released_count"], 1)
        self.assertEqual(snap["seats"][0]["release_reason"], "idle_timeout_120m")
        self.assertEqual(len(snap["claims"]), 0)

    def test_rule16_compliance_of_magi1_sources(self) -> None:
        """Verify magi.py and check_magi1.py themselves pass Rule 16 (>=25% comments).

        Audits both comment density and mandatory 4-line header blocks.
        """
        # Step 1: Inspect each core Python file in MAGI_1 for Rule 16 compliance.
        for fname in ("magi.py", "check_magi1.py"):
            pct, has_header = check_magi1.measure_rule16(MAGI1_ROOT / fname)
            # Step 2: Assert both header metadata and minimum 25.0% comment ratio.
            self.assertTrue(has_header, f"Missing Rule 16 header in {fname}")
            self.assertGreaterEqual(pct, 25.0, f"Low comment density in {fname}: {pct}%")


if __name__ == "__main__":
    unittest.main()
