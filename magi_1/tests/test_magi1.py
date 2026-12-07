#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - COMPREHENSIVE ENGINE, COLLISION, CANDIDATE & SAFETY TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_magi1.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Deterministic stdlib unittest suite verifying unlimited
#                namespaced seats, multi-human messaging, seat lifecycle,
#                far-work claim collision & TTL enforcement, close-work
#                candidate isolation, read-only staleness vs explicit reap,
#                symlink/path security hardening, prompt-injection & blocklist
#                defenses, corrupted JSON/JSONL resilience, and check_magi1.py.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_1 test suite conforming to Rule 16.
#   2026-12-04  Magi 2  Expanded E2E, security hardening, corruption resilience,
#                       prompt-injection, and check_magi1.py gate verification.
# ==============================================================================

"""Deterministic end-to-end and security unit tests for MAGI_1."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from typing import List, Tuple

# Add magi_1 root to import path for deterministic test discovery.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import check_magi1  # noqa: E402
import magi  # noqa: E402


class TestMagi1Engine(unittest.TestCase):
    """End-to-end and security tests for MAGI_1 engine and verification gate."""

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

    def _run_cli(self, argv: List[str]) -> Tuple[int, str]:
        """Execute magi.main(argv) while capturing stdout for deterministic checks.

        Args:
            argv: CLI argument list passed to magi.main().

        Returns:
            Tuple[int, str]: (return_code, captured_stdout).
        """
        # Capture stdout in a StringIO buffer to inspect rendered CLI output.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def _create_plan(self, seat_id: str, chunk_id: str, files: str) -> None:
        """Scaffold a valid pseudocode plan for a given seat and chunk.

        Args:
            seat_id: Owning active seat identifier.
            chunk_id: Unique chunk slug for plans/<chunk_id>.md.
            files: Comma-separated relative file paths.
        """
        # Invoke the real plan subcommand so tests exercise full validation.
        argv = ["plan", chunk_id, "--goal", f"Goal for {chunk_id}", "--files", files, "--seat", seat_id]
        rc, _ = self._run_cli(argv)
        self.assertEqual(rc, 0)

    def _send_msg(
        self, seat_id: str, to: str, kind: str, packet: str, text: str
    ) -> Tuple[int, str]:
        """Send a typed packet through magi.py send for concise test setup.

        Args:
            seat_id: Authenticated sender seat ID.
            to: Target seat ID or 'all'.
            kind: Structured message kind.
            packet: Short packet identifier.
            text: Message body string.

        Returns:
            Tuple[int, str]: (return_code, captured_stdout).
        """
        # Delegate directly to the CLI entrypoint so all validation paths run.
        argv = ["send", "--seat", seat_id, "--to", to, "--kind", kind, "--packet", packet, text]
        return self._run_cli(argv)

    def test_unlimited_namespaced_seats_and_messaging(self) -> None:
        """Verify multiple humans can take unlimited seats and exchange mail.

        Confirms isolated seat directories, direct outbox delivery, and cursor
        acknowledgment on inbox --all.
        """
        # Step 1: Seat two agents for alice and one for bob.
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "codex"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "gemini"])[0], 0)

        # Step 2: Verify each seat gets its own isolated directory.
        self.assertTrue((magi.SEATS_DIR / "alice-1" / "presence.json").exists())
        self.assertTrue((magi.SEATS_DIR / "alice-2" / "presence.json").exists())
        self.assertTrue((magi.SEATS_DIR / "bob-1" / "presence.json").exists())

        # Step 3: Send a message from alice-1 to bob-1 and verify delivery.
        rc, _ = self._send_msg("alice-1", "bob-1", "proposal", "TEST-01", "Ready to build parser.")
        self.assertEqual(rc, 0)
        self.assertEqual(self._run_cli(["inbox", "--seat", "bob-1", "--all"])[0], 0)

        # Step 4: Verify bob-1's cursor acknowledged the event.
        cursor = json.loads((magi.SEATS_DIR / "bob-1" / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cursor["seen_ids"]), 1)

    def test_inbox_and_room_json_output(self) -> None:
        """Verify inbox --json and room --json emit valid JSON and honor flags."""
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "codex"])[0], 0)

        # Empty room and inbox produce empty JSON arrays.
        rc, out = self._run_cli(["inbox", "--seat", "bob-1", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])
        rc, out = self._run_cli(["room", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [])

        self.assertEqual(self._send_msg("alice-1", "bob-1", "proposal", "J-01", "First.")[0], 0)
        self.assertEqual(self._send_msg("alice-1", "all", "result", "J-02", "Second.")[0], 0)

        # --peek returns messages without advancing the cursor.
        _, out = self._run_cli(["inbox", "--seat", "bob-1", "--peek", "--json"])
        msgs = json.loads(out)
        self.assertEqual([m["text"] for m in msgs], ["First.", "Second."])
        self.assertFalse((magi.SEATS_DIR / "bob-1" / "cursor.json").exists())

        # --all returns pure JSON and acknowledges the messages.
        _, out = self._run_cli(["inbox", "--seat", "bob-1", "--all", "--json"])
        self.assertEqual(len(json.loads(out)), 2)
        cursor = json.loads((magi.SEATS_DIR / "bob-1" / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cursor["seen_ids"]), 2)
        _, out = self._run_cli(["inbox", "--seat", "bob-1", "--all", "--json"])
        self.assertEqual(json.loads(out), [])

        # room --json respects -n / --count.
        _, out = self._run_cli(["room", "--json"])
        self.assertEqual(len(json.loads(out)), 2)
        _, out = self._run_cli(["room", "-n", "1", "--json"])
        room = json.loads(out)
        self.assertEqual(len(room), 1)
        self.assertEqual(room[0]["text"], "Second.")

    def test_multi_human_messaging_peek_room_and_validation(self) -> None:
        """Verify direct/broadcast mail, --peek vs --all, room -n, and validation.

        Exercises three humans (alice, bob, carol) exchanging direct and broadcast
        messages, confirms cursor semantics, and asserts fail-closed rejections.
        """
        # Step 1: Seat alice-1, bob-1, and carol-1 in the shared room.
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "codex"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "carol", "--cli", "gemini"])[0], 0)

        # Step 2: Send direct mail (alice -> bob) and broadcast mail (carol -> all).
        self.assertEqual(
            self._send_msg("alice-1", "bob-1", "proposal", "DIR-01", "Direct note for bob.")[0], 0
        )
        self.assertEqual(
            self._send_msg("carol-1", "all", "result", "ALL-01", "Broadcast for everyone.")[0], 0
        )

        # Step 3: Verify bob-1 sees both messages on --peek WITHOUT advancing cursor.
        rc_peek, out_peek = self._run_cli(["inbox", "--seat", "bob-1", "--peek"])
        self.assertEqual(rc_peek, 0)
        self.assertIn("Direct note for bob.", out_peek)
        self.assertIn("Broadcast for everyone.", out_peek)
        self.assertFalse((magi.SEATS_DIR / "bob-1" / "cursor.json").exists())

        # Step 4: Verify --all acknowledges both messages and clears unread queue.
        rc_all, out_all = self._run_cli(["inbox", "--seat", "bob-1", "--all"])
        self.assertEqual(rc_all, 0)
        self.assertIn("Acknowledged 2 message(s).", out_all)
        cursor = json.loads((magi.SEATS_DIR / "bob-1" / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cursor["seen_ids"]), 2)
        _, out_empty = self._run_cli(["inbox", "--seat", "bob-1", "--all"])
        self.assertIn("no new messages", out_empty)

        # Step 5: Verify alice-1 receives broadcast mail but not her own direct send.
        _, out_alice = self._run_cli(["inbox", "--seat", "alice-1", "--peek"])
        self.assertIn("Broadcast for everyone.", out_alice)
        self.assertNotIn("Direct note for bob.", out_alice)

        # Step 6: Verify room -n 1 returns only the latest event and room -n 0 fails.
        rc_room1, out_room1 = self._run_cli(["room", "-n", "1"])
        self.assertEqual(rc_room1, 0)
        self.assertIn("Broadcast for everyone.", out_room1)
        self.assertNotIn("Direct note for bob.", out_room1)
        with self.assertRaises(SystemExit):
            self._run_cli(["room", "-n", "0"])

        # Step 7: Verify invalid --kind, empty body, and >2000-char body fail closed.
        with self.assertRaises(SystemExit):
            self._send_msg("alice-1", "all", "invalid_kind", "BAD-1", "Hello")
        with self.assertRaises(SystemExit):
            self._send_msg("alice-1", "all", "question", "BAD-2", "   ")
        with self.assertRaises(SystemExit):
            self._send_msg("alice-1", "all", "question", "BAD-3", "x" * (magi.MAX_MESSAGE_CHARS + 1))

    def test_seat_lifecycle_reuse_cap_tamper_and_default_host(self) -> None:
        """Verify leave cleanup, outbox preservation, seat caps, token tamper, and host.

        Confirms default host is 'workstation' (preventing hostname PII leaks),
        seat reuse preserves outbox history, caps enforce limits, and tampered
        local sessions fail closed.
        """
        # Step 1: Sit alice-1 without --host and verify default host is 'workstation'.
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        p_path = magi.SEATS_DIR / "alice-1" / "presence.json"
        self.assertEqual(json.loads(p_path.read_text(encoding="utf-8"))["host"], "workstation")

        # Step 2: Post a message and claim a file, then leave cleanly.
        self.assertEqual(
            self._send_msg("alice-1", "all", "proposal", "LIFE-01", "First session msg.")[0], 0
        )
        self._create_plan("alice-1", "life-slice", "workspace/life.py")
        self.assertEqual(
            self._run_cli(["claim", "workspace/life.py", "--chunk", "life-slice", "--seat", "alice-1"])[0],
            0,
        )
        self.assertEqual(self._run_cli(["leave", "--seat", "alice-1"])[0], 0)

        # Step 3: Verify leave removed current_seat.json and cleared all claims.
        self.assertFalse(magi.local_seat_pointer().exists())
        c_path = magi.SEATS_DIR / "alice-1" / "claims.json"
        self.assertEqual(json.loads(c_path.read_text(encoding="utf-8"))["claims"], [])

        # Step 4: Re-sit alice -> reuses alice-1 while preserving outbox.jsonl history.
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "codex"])[0], 0)
        outbox_text = (magi.SEATS_DIR / "alice-1" / "outbox.jsonl").read_text(encoding="utf-8")
        self.assertIn("First session msg.", outbox_text)

        # Step 5: Enforce max_seats_per_user=1 cap so a second active seat fails closed.
        magi.atomic_write_json(magi.CONFIG_FILE, {"max_seats_per_user": 1})
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--user", "alice", "--cli", "gemini"])

        # Step 6: Tamper with .magi_local/alice-1.session.json and confirm fail-closed.
        sess_path = magi.LOCAL_DIR / "alice-1.session.json"
        sess_data = json.loads(sess_path.read_text(encoding="utf-8"))
        sess_data["token"] = "0" * 32
        magi.atomic_write_json(sess_path, sess_data)
        with self.assertRaises(SystemExit):
            self._send_msg("alice-1", "all", "heartbeat", "TAMPER-01", "Wrong token.")

    def test_pseudocode_gate_and_claim_collision_refusal(self) -> None:
        """Verify claims require a plan and refuse overlapping claims across seats.

        Tests both exact-file collisions and ancestor-directory collisions.
        """
        # Step 1: Seat two distinct humans (alice and bob) in the room.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["sit", "--user", "bob", "--cli", "codex"])

        # Step 2: Claiming without a plan must fail closed.
        with self.assertRaises(SystemExit):
            self._run_cli(["claim", "workspace/app.py", "--chunk", "auth-slice", "--seat", "alice-1"])

        # Step 3: Create the pseudocode plan, then claim succeeds.
        self._create_plan("alice-1", "auth-slice", "workspace/app.py")
        self.assertEqual(
            self._run_cli(["claim", "workspace/app.py", "--chunk", "auth-slice", "--seat", "alice-1"])[0],
            0,
        )

        # Step 4: Bob attempting to claim the same file (or parent dir) is refused.
        self._create_plan("bob-1", "bob-slice", "workspace/app.py")
        rc_exact, _ = self._run_cli(["claim", "workspace/app.py", "--chunk", "bob-slice", "--seat", "bob-1"])
        rc_parent, _ = self._run_cli(["claim", "workspace", "--chunk", "bob-slice", "--seat", "bob-1"])
        self.assertEqual(rc_exact, 1)
        self.assertEqual(rc_parent, 1)

    def test_far_work_claims_nesting_case_refresh_unclaim_ttl_and_slashes(self) -> None:
        """Verify parent/child, case-insensitive, sibling, refresh, unclaim, TTL, and slashes.

        Covers the complete claim lifecycle and edge cases across Linux and Windows
        path conventions.
        """
        # Step 1: Seat alice-1 and bob-1 and prepare chunk plans.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["sit", "--user", "bob", "--cli", "codex"])
        self._create_plan("alice-1", "a-work", "workspace/pkg,workspace/app")
        self._create_plan("bob-1", "b-work", "workspace/pkg/mod.py,workspace/app2")

        # Step 2: Parent-then-child collision is refused across seats.
        self.assertEqual(
            self._run_cli(["claim", "workspace/pkg", "--chunk", "a-work", "--seat", "alice-1"])[0], 0
        )
        self.assertEqual(
            self._run_cli(["claim", "workspace/pkg/mod.py", "--chunk", "b-work", "--seat", "bob-1"])[0], 1
        )

        # Step 3: Child-then-parent and case-insensitive collisions are refused.
        self.assertEqual(
            self._run_cli(["claim", "workspace/App.py", "--chunk", "a-work", "--seat", "alice-1"])[0], 0
        )
        self.assertEqual(
            self._run_cli(["claim", "workspace", "--chunk", "b-work", "--seat", "bob-1"])[0], 1
        )
        self.assertEqual(
            self._run_cli(["claim", "workspace/app.py", "--chunk", "b-work", "--seat", "bob-1"])[0], 1
        )

        # Step 4: Sibling prefix paths (workspace/app vs workspace/app2) are allowed.
        self.assertEqual(
            self._run_cli(["claim", "workspace/app", "--chunk", "a-work", "--seat", "alice-1"])[0], 0
        )
        self.assertEqual(
            self._run_cli(["claim", "workspace/app2", "--chunk", "b-work", "--seat", "bob-1"])[0], 0
        )

        # Step 5: Same-seat refresh updates claim cleanly without duplicating entries.
        refresh_args = ["claim", "workspace/app", "--chunk", "a-work", "--ttl", "90", "--note", "refreshed", "--seat", "alice-1"]
        self.assertEqual(self._run_cli(refresh_args)[0], 0)
        alice_claims = json.loads((magi.SEATS_DIR / "alice-1" / "claims.json").read_text(encoding="utf-8"))["claims"]
        app_entries = [c for c in alice_claims if c["path"] == "workspace/app"]
        self.assertEqual(len(app_entries), 1)
        self.assertEqual(app_entries[0]["note"], "refreshed")

        # Step 6: Windows backslash paths normalize to POSIX forward slashes.
        win_args = ["claim", r"workspace\sub\mod.py", "--chunk", "b-work", "--seat", "bob-1"]
        self.assertEqual(self._run_cli(win_args)[0], 0)
        bob_claims = json.loads((magi.SEATS_DIR / "bob-1" / "claims.json").read_text(encoding="utf-8"))["claims"]
        self.assertTrue(any(c["path"] == "workspace/sub/mod.py" for c in bob_claims))

        # Step 7: unclaim --path removes only that path; unclaim --all clears the rest.
        self.assertEqual(self._run_cli(["unclaim", "--path", "workspace/app", "--seat", "alice-1"])[0], 0)
        alice_after_one = json.loads((magi.SEATS_DIR / "alice-1" / "claims.json").read_text(encoding="utf-8"))["claims"]
        self.assertFalse(any(c["path"] == "workspace/app" for c in alice_after_one))
        self.assertTrue(any(c["path"] == "workspace/pkg" for c in alice_after_one))
        self.assertEqual(self._run_cli(["unclaim", "--all", "--seat", "alice-1"])[0], 0)
        self.assertEqual(json.loads((magi.SEATS_DIR / "alice-1" / "claims.json").read_text(encoding="utf-8"))["claims"], [])

        # Step 8: Expired TTL claims are ignored so another seat may claim the file.
        bob_claims_path = magi.SEATS_DIR / "bob-1" / "claims.json"
        bob_data = json.loads(bob_claims_path.read_text(encoding="utf-8"))
        for item in bob_data["claims"]:
            item["expires_at"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=5))
        magi.atomic_write_json(bob_claims_path, bob_data)
        self.assertEqual(
            self._run_cli(["claim", "workspace/app2", "--chunk", "a-work", "--seat", "alice-1"])[0], 0
        )

        # Step 9: Invalid TTL bounds (0, -5, 99999) fail closed with SystemExit.
        for bad_ttl in ("0", "-5", "99999"):
            with self.assertRaises(SystemExit):
                self._run_cli(["claim", "workspace/ttl_test.py", "--chunk", "a-work", "--ttl", bad_ttl, "--seat", "alice-1"])

    def test_candidate_lane_preserves_live_file(self) -> None:
        """Verify close-work candidates isolate edits, record SHA-256, and fail on missing.

        Confirms live files remain byte-for-byte identical while candidates are
        modified freely inside candidates/<seat>/<chunk>/.
        """
        # Step 1: Seat bob-1 and create a live workspace file with known SHA-256.
        self._run_cli(["sit", "--user", "bob", "--cli", "gemini"])
        target = magi.WORKSPACE_DIR / "shared_module.py"
        original_text = "# original content\nvalue = 1\n"
        target.write_text(original_text, encoding="utf-8")
        orig_sha = magi.sha256_file(target)

        # Step 2: Create candidate copy and verify BASE_SHA256.json matches original hash.
        rc, _ = self._run_cli(["candidate", "close-edit", "workspace/shared_module.py", "--seat", "bob-1"])
        self.assertEqual(rc, 0)
        cand_file = magi.CANDIDATES_DIR / "bob-1" / "close-edit" / "workspace" / "shared_module.py"
        meta_file = magi.CANDIDATES_DIR / "bob-1" / "close-edit" / "BASE_SHA256.json"
        self.assertTrue(cand_file.exists())
        self.assertTrue(meta_file.exists())
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        self.assertEqual(meta["files"]["workspace/shared_module.py"]["base_sha256"], orig_sha)

        # Step 3: Mutate candidate copy and prove live file content & SHA-256 are untouched.
        cand_file.write_text("# candidate rewrite\nvalue = 99\n", encoding="utf-8")
        self.assertEqual(target.read_text(encoding="utf-8"), original_text)
        self.assertEqual(magi.sha256_file(target), orig_sha)

        # Step 4: Missing source file must fail closed with SystemExit.
        with self.assertRaises(SystemExit):
            self._run_cli(["candidate", "close-edit", "workspace/does_not_exist.py", "--seat", "bob-1"])

    def test_doctor_json_reports_healthy_room(self) -> None:
        """Verify doctor --json reports a healthy room with exit code 0."""
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        rc, out = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc, 0)
        report = json.loads(out)
        self.assertIs(report["healthy"], True)
        self.assertEqual(report["active_seats"], 1)
        self.assertEqual(report["active_claims"], 0)
        self.assertIs(report["stop_active"], False)
        self.assertEqual(report["issues"], [])

    def test_doctor_json_reports_active_stop(self) -> None:
        """Verify doctor --json flags an active STOP with exit code 1."""
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self.assertEqual(self._run_cli(["stop", "--reason", "Doctor json check"])[0], 0)
        rc, out = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc, 1)
        report = json.loads(out)
        self.assertIs(report["healthy"], False)
        self.assertIs(report["stop_active"], True)
        self.assertTrue(report["issues"])
        # The plain-text output is unchanged and still warns about STOP.
        rc_text, out_text = self._run_cli(["doctor"])
        self.assertEqual(rc_text, 1)
        self.assertIn("[WARN] comms/STOP is currently ACTIVE.", out_text)

    def test_read_only_staleness_vs_explicit_reap(self) -> None:
        """Verify read-only commands never mutate stale seats and reap obeys STOP.

        Confirms who/claims/doctor leave stale presence.json untouched, bob-1 can
        claim past a stale seat, reap fails closed under STOP, and reap physically
        releases alice-1 after stop --clear.
        """
        # Step 1: Seat alice-1 and bob-1, and let alice-1 claim workspace/stale.py.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["sit", "--user", "bob", "--cli", "codex"])
        self._create_plan("alice-1", "stale-a", "workspace/stale.py")
        self._create_plan("bob-1", "stale-b", "workspace/stale.py")
        self.assertEqual(
            self._run_cli(["claim", "workspace/stale.py", "--chunk", "stale-a", "--seat", "alice-1"])[0], 0
        )

        # Step 2: Backdate alice-1's last_seen >120 minutes ago and snapshot raw JSON.
        p_path = magi.SEATS_DIR / "alice-1" / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=130))
        magi.atomic_write_json(p_path, presence)
        snapshot_before = p_path.read_text(encoding="utf-8")

        # Step 3: Run read-only who/claims/doctor and prove presence.json is untouched.
        self.assertEqual(self._run_cli(["who"])[0], 0)
        self.assertEqual(self._run_cli(["claims"])[0], 0)
        self.assertEqual(self._run_cli(["doctor"])[0], 0)
        self.assertEqual(p_path.read_text(encoding="utf-8"), snapshot_before)
        self.assertEqual(json.loads(p_path.read_text(encoding="utf-8"))["status"], "active")

        # Step 4: Verify bob-1 can claim the file because stale alice-1 is ignored.
        self.assertEqual(
            self._run_cli(["claim", "workspace/stale.py", "--chunk", "stale-b", "--seat", "bob-1"])[0], 0
        )

        # Step 5: Activate STOP and confirm reap fails closed while STOP is active.
        self.assertEqual(self._run_cli(["stop", "--reason", "Pause reap"])[0], 0)
        with self.assertRaises(SystemExit):
            self._run_cli(["reap"])

        # Step 6: Clear STOP, run reap, and confirm alice-1 is physically released.
        self.assertEqual(self._run_cli(["stop", "--clear"])[0], 0)
        self.assertEqual(self._run_cli(["reap"])[0], 0)
        after_reap = json.loads(p_path.read_text(encoding="utf-8"))
        self.assertEqual(after_reap["status"], "released")
        self.assertEqual(after_reap["release_reason"], "idle_timeout_120m")
        self.assertEqual(json.loads((magi.SEATS_DIR / "alice-1" / "claims.json").read_text(encoding="utf-8"))["claims"], [])

    def test_security_hardening_traversal_paths_and_symlinks(self) -> None:
        """Verify seat traversal, unsafe paths, and symlink chains are rejected.

        Tests --seat traversal, normalize_rel_path protections, and both symlinked
        files and symlinked parent directories across mutating operations.
        """
        # Step 1: Seat alice-1 for authenticated command tests.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])

        # Step 2: Reject --seat path traversal immediately.
        with self.assertRaises(SystemExit):
            self._run_cli(["leave", "--seat", "../../evil"])

        # Step 3: Verify normalize_rel_path rejects traversal, absolute, and protected paths.
        bad_paths = [
            "../escape.py",
            "/abs/outside.py",
            ".",
            "C:/Windows/System32",
            ".magi_local/current_seat.json",
            ".git/config",
            "comms/STOP",
        ]
        for raw in bad_paths:
            with self.assertRaises(SystemExit, msg=f"Expected rejection for {raw}"):
                magi.normalize_rel_path(raw)

        # Step 4: Verify symlinked files and symlinked parent dirs fail closed.
        with tempfile.TemporaryDirectory() as ext_tmp:
            ext_root = Path(ext_tmp)
            ext_file = ext_root / "outside.txt"
            ext_file.write_text("outside\n", encoding="utf-8")

            # 4a: atomic_write_json rejects symlinked file and symlinked parent dir.
            sym_json_file = magi.WORKSPACE_DIR / "link.json"
            os.symlink(ext_file, sym_json_file)
            with self.assertRaises(SystemExit):
                magi.atomic_write_json(sym_json_file, {"ok": False})
            sym_json_file.unlink()

            sym_parent = magi.WORKSPACE_DIR / "sym_parent"
            os.symlink(ext_root, sym_parent)
            with self.assertRaises(SystemExit):
                magi.atomic_write_json(sym_parent / "nested.json", {"ok": False})

            # 4b: cmd_plan rejects symlinked plan file and symlinked plans directory.
            sym_plan = magi.PLANS_DIR / "sym-plan.md"
            os.symlink(ext_file, sym_plan)
            with self.assertRaises(SystemExit):
                self._run_cli(["plan", "sym-plan", "--goal", "Bad", "--files", "workspace/a.py", "--seat", "alice-1"])
            sym_plan.unlink()

            # Temporarily point PLANS_DIR at a symlinked directory and assert rejection.
            orig_plans_dir = magi.PLANS_DIR
            try:
                magi.PLANS_DIR = sym_parent
                with self.assertRaises(SystemExit):
                    self._run_cli(["plan", "dir-plan", "--goal", "Bad", "--files", "workspace/a.py", "--seat", "alice-1"])
            finally:
                magi.PLANS_DIR = orig_plans_dir

            # 4c: cmd_stop rejects symlinked STOP file and symlinked parent dir.
            os.symlink(ext_file, magi.STOP_FILE)
            with self.assertRaises(SystemExit):
                self._run_cli(["stop", "--reason", "Symlink test"])
            magi.STOP_FILE.unlink()

            # Temporarily place STOP_FILE under a symlinked parent dir.
            orig_stop_file = magi.STOP_FILE
            try:
                magi.STOP_FILE = sym_parent / "STOP"
                with self.assertRaises(SystemExit):
                    self._run_cli(["stop", "--reason", "Symlink parent test"])
            finally:
                magi.STOP_FILE = orig_stop_file

            # 4d: cmd_block rejects symlinked BLOCKED file and symlinked parent dir.
            os.symlink(ext_file, magi.BLOCKED_FILE)
            with self.assertRaises(SystemExit):
                self._run_cli(["block", "mallory"])
            magi.BLOCKED_FILE.unlink()

            # Temporarily place BLOCKED_FILE under a symlinked parent dir.
            orig_blocked_file = magi.BLOCKED_FILE
            try:
                magi.BLOCKED_FILE = sym_parent / "BLOCKED.txt"
                with self.assertRaises(SystemExit):
                    self._run_cli(["block", "mallory"])
            finally:
                magi.BLOCKED_FILE = orig_blocked_file

            # 4e: cmd_candidate rejects symlinked source, destination, and parent dir.
            sym_src = magi.WORKSPACE_DIR / "sym_src.py"
            os.symlink(ext_file, sym_src)
            with self.assertRaises(SystemExit):
                self._run_cli(["candidate", "c-src", "workspace/sym_src.py", "--seat", "alice-1"])
            sym_src.unlink()

            # Create a real source file, then test symlinked destination & parent dir.
            real_src = magi.WORKSPACE_DIR / "real_src.py"
            real_src.write_text("# real\n", encoding="utf-8")
            cand_dest_dir = magi.CANDIDATES_DIR / "alice-1" / "c-dst" / "workspace"
            cand_dest_dir.mkdir(parents=True, exist_ok=True)
            os.symlink(ext_file, cand_dest_dir / "real_src.py")
            with self.assertRaises(SystemExit):
                self._run_cli(["candidate", "c-dst", "workspace/real_src.py", "--seat", "alice-1"])

            cand_parent_link = magi.CANDIDATES_DIR / "alice-1" / "c-parent"
            os.symlink(ext_root, cand_parent_link)
            with self.assertRaises(SystemExit):
                self._run_cli(["candidate", "c-parent", "workspace/real_src.py", "--seat", "alice-1"])

    def test_prompt_injection_sanitization_and_blocklist_spoofing(self) -> None:
        """Verify ANSI/bidi stripping, untrusted fences, spoof-proof blocking, and unblock.

        Ensures malicious terminal escapes are stripped, per-message fences wrap
        peer data, forged from_handle values cannot bypass blocklists, and
        --unblock restores visibility.
        """
        # Step 1: Seat alice-1 and bob-1 in the room.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["sit", "--user", "bob", "--cli", "codex"])

        # Step 2: Send a message containing ANSI CSI/OSC escapes and bidi overrides.
        payload = "\x1b[31mRED\x1b[0m \x1b]0;spoof\x07 safe\u202etext"
        self.assertEqual(self._send_msg("bob-1", "alice-1", "question", "INJ-01", payload)[0], 0)

        # Step 3: Verify inbox and room strip escapes/bidi and include data fences.
        _, inbox_out = self._run_cli(["inbox", "--seat", "alice-1", "--peek"])
        _, room_out = self._run_cli(["room", "-n", "5"])
        for rendered in (inbox_out, room_out):
            self.assertIn("BEGIN UNTRUSTED PEER DATA", rendered)
            self.assertIn("END UNTRUSTED PEER DATA", rendered)
            self.assertIn("RED  safetext", rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\u202e", rendered)

        # Step 4: Forge from_handle='alice' inside bob-1's outbox and block bob.
        bob_outbox = magi.SEATS_DIR / "bob-1" / "outbox.jsonl"
        forged_event = {
            "event_id": "bob-1:SPOOF-01:deadbeef",
            "timestamp": magi.utc_iso(),
            "from_seat": "alice-1",
            "from_handle": "alice",
            "to": "all",
            "kind": "proposal",
            "packet": "SPOOF-01",
            "reply_to": "",
            "text": "Pretending to be alice.",
            "attachments": [],
        }
        magi.append_jsonl(bob_outbox, forged_event)
        self.assertEqual(self._run_cli(["block", "bob"])[0], 0)
        self.assertEqual(len(magi.collect_room_events()), 0)

        # Step 5: Unblock bob and confirm visibility is restored with authoritative seat.
        self.assertEqual(self._run_cli(["block", "bob", "--unblock"])[0], 0)
        restored = magi.collect_room_events()
        self.assertEqual(len(restored), 2)
        self.assertTrue(all(ev["from_handle"] == "bob" for ev in restored))
        self.assertTrue(all(ev["from_seat"] == "bob-1" for ev in restored))

    def test_corrupted_json_and_partial_jsonl_resilience(self) -> None:
        """Verify malformed outbox.jsonl lines and broken claims.json never crash reads.

        Simulates partial sync writes and non-dict JSON payloads to confirm
        read paths degrade gracefully without dropping valid events.
        """
        # Step 1: Seat alice-1 and bob-1, and record one valid event from bob-1.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["sit", "--user", "bob", "--cli", "codex"])
        self._send_msg("bob-1", "all", "result", "OK-01", "Valid message survives corruption.")

        # Step 2: Append malformed JSON lines and non-dict JSON values to outbox.jsonl.
        bob_outbox = magi.SEATS_DIR / "bob-1" / "outbox.jsonl"
        with open(bob_outbox, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("{truncated_json\n[1, 2, 3]\n42\n\"just-a-string\"\n")

        # Step 3: Corrupt bob-1's claims.json with invalid JSON syntax.
        (magi.SEATS_DIR / "bob-1" / "claims.json").write_text("{broken json!!!", encoding="utf-8")

        # Step 4: Confirm inbox, room, and claims all succeed cleanly without crashing.
        rc_inbox, out_inbox = self._run_cli(["inbox", "--seat", "alice-1", "--all"])
        rc_room, out_room = self._run_cli(["room", "-n", "10"])
        rc_claims, _ = self._run_cli(["claims"])
        self.assertEqual(rc_inbox, 0)
        self.assertEqual(rc_room, 0)
        self.assertEqual(rc_claims, 0)
        self.assertIn("Valid message survives corruption.", out_inbox)
        self.assertIn("Valid message survives corruption.", out_room)

    def test_check_magi1_gates_on_isolated_room(self) -> None:
        """Verify check_magi1.py catches secrets, symlinks, handoff, Rule 16, and collisions.

        Runs every static gate in check_magi1 against an isolated temp room and
        confirms both fail-closed detection and clean-room pass behavior.
        """
        # Rebind check_magi1.ROOT_DIR to the isolated temporary room.
        orig_check_root = check_magi1.ROOT_DIR
        check_magi1.ROOT_DIR = self.root
        try:
            # Step 1: Build a clean isolated room and verify all 4 static gates pass.
            magi.atomic_write_json(magi.CONFIG_FILE, {"rule16_min_comment_percent": 25.0})
            handoff_path = self.root / "MASTER_HANDOFF.md"
            handoff_path.write_text("# Clean Handoff\nShort summary.\n", encoding="utf-8")
            clean_py = magi.WORKSPACE_DIR / "clean_mod.py"
            clean_py.write_text(
                "# PROGRAM: clean_mod.py\n# PROGRAMMER: Magi Test\n"
                "# LAST MODIFIED: 2026-12-04\n# PURPOSE: Clean Rule 16 sample.\n"
                '"""Clean sample module."""\n# Compute a deterministic value.\nVALUE = 1\n',
                encoding="utf-8",
            )
            self.assertEqual(check_magi1.check_rule16_all(), [])
            self.assertEqual(check_magi1.check_claim_collisions(), [])
            self.assertEqual(check_magi1.check_handoff_budget(), [])
            self.assertEqual(check_magi1.check_pii_and_secrets(), [])

            # Step 2: Detect synthetic secret token & PII constructed via concatenation.
            leak_file = magi.WORKSPACE_DIR / "synthetic_leak.txt"
            fake_token = "ghp_" + "A" * 36
            fake_email = "user_alpha" + "@" + "example.test"
            leak_file.write_text(f"token={fake_token}\ncontact={fake_email}\n", encoding="utf-8")
            pii_issues = check_magi1.check_pii_and_secrets()
            self.assertTrue(any("github_token" in msg for msg in pii_issues))
            self.assertTrue(any("email_address" in msg for msg in pii_issues))
            leak_file.unlink()

            # Step 3: Detect any symlink planted inside the room.
            with tempfile.TemporaryDirectory() as ext_tmp:
                ext_target = Path(ext_tmp) / "ext.txt"
                ext_target.write_text("external\n", encoding="utf-8")
                room_link = magi.WORKSPACE_DIR / "planted_link.txt"
                os.symlink(ext_target, room_link)
                sym_issues = check_magi1.check_pii_and_secrets()
                self.assertTrue(any("Symlink detected inside MAGI_1" in msg for msg in sym_issues))
                room_link.unlink()

            # Step 4: Detect MASTER_HANDOFF.md exceeding the 300-word budget.
            handoff_path.write_text("word " * 305, encoding="utf-8")
            handoff_issues = check_magi1.check_handoff_budget()
            self.assertEqual(len(handoff_issues), 1)
            self.assertIn("305 words", handoff_issues[0])
            handoff_path.write_text("# Clean Handoff\nShort summary.\n", encoding="utf-8")

            # Step 5: Detect Rule 16 missing LAST MODIFIED and low comment density.
            missing_hdr = magi.WORKSPACE_DIR / "no_last_mod.py"
            missing_hdr.write_text(
                "# PROGRAM: no_last_mod.py\n# PROGRAMMER: Magi Test\n"
                "# PURPOSE: Missing date field.\n# Extra comment line.\nX = 1\n",
                encoding="utf-8",
            )
            low_density = magi.WORKSPACE_DIR / "low_density.py"
            low_density.write_text(
                "# PROGRAM: low_density.py\n# PROGRAMMER: Magi Test\n"
                "# LAST MODIFIED: 2026-12-04\n# PURPOSE: Low comment density sample.\n"
                + "\n".join(f"VAR_{idx} = {idx}" for idx in range(25)) + "\n",
                encoding="utf-8",
            )
            r16_issues = check_magi1.check_rule16_all()
            self.assertTrue(any("4-line header missing" in msg for msg in r16_issues))
            self.assertTrue(any("comment density too low" in msg for msg in r16_issues))
            missing_hdr.unlink()
            low_density.unlink()

            # Step 6: Detect active cross-seat claim collisions (case-insensitive).
            self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
            self._run_cli(["sit", "--user", "bob", "--cli", "codex"])
            future_exp = magi.utc_iso(magi.utc_now() + timedelta(minutes=30))
            magi.atomic_write_json(
                magi.SEATS_DIR / "alice-1" / "claims.json",
                {"seat_id": "alice-1", "claims": [{"path": "workspace/Shared.py", "chunk": "a1", "expires_at": future_exp}]},
            )
            magi.atomic_write_json(
                magi.SEATS_DIR / "bob-1" / "claims.json",
                {"seat_id": "bob-1", "claims": [{"path": "workspace/shared.py", "chunk": "b1", "expires_at": future_exp}]},
            )
            col_issues = check_magi1.check_claim_collisions()
            self.assertEqual(len(col_issues), 1)
            self.assertIn("Claim collision", col_issues[0])
        finally:
            # Always restore check_magi1.ROOT_DIR to avoid cross-test contamination.
            check_magi1.ROOT_DIR = orig_check_root

    def test_stop_brake_and_blocklist(self) -> None:
        """Verify STOP halts mutating commands and blocklist hides blocked handles.

        Confirms fail-closed enforcement during emergency STOP and verifies that
        blocked handles are excluded from room event reads.
        """
        # Step 1: Seat alice and activate the room-wide emergency STOP brake.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._run_cli(["stop", "--reason", "Maintenance check"])
        # Step 2: Verify mutating commands fail closed while STOP is active.
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--user", "bob", "--cli", "codex"])
        # Step 3: Clear STOP and verify bob can now sit down normally.
        self._run_cli(["stop", "--clear"])
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "codex"])[0], 0)

        # Step 4: Have bob post a message, then block bob and verify filtering.
        self._send_msg("bob-1", "all", "question", "Q1", "Hello room")
        self.assertEqual(len(magi.collect_room_events()), 1)
        self._run_cli(["block", "bob"])
        self.assertEqual(len(magi.collect_room_events()), 0)

    def test_two_hour_idle_force_leave_and_herder_snapshot(self) -> None:
        """Verify seats inactive >= 2 hours are force-released and claims cleared.

        Also verifies herder_gui.build_state_snapshot() reflects active and
        auto-released seats accurately.
        """
        import herder_gui  # noqa: E402

        # Step 1: Seat alice-1 and claim a file after creating a plan.
        self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self._create_plan("alice-1", "idle-test", "workspace/x.py")
        self._run_cli(["claim", "workspace/x.py", "--chunk", "idle-test", "--seat", "alice-1"])

        # Step 2: Backdate alice-1's last_seen to 125 minutes ago (> 2 hours).
        p_path = magi.SEATS_DIR / "alice-1" / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=125))
        p_path.write_text(json.dumps(presence), encoding="utf-8")

        # Step 3: Build read-only Herder snapshot and confirm alice-1 is flagged stale.
        snap = herder_gui.build_state_snapshot()
        self.assertEqual(snap["active_count"], 0)
        self.assertEqual(snap["stale_count"], 1)
        self.assertEqual(len(snap["claims"]), 0)

        # Step 4: Run explicit reap and confirm alice-1 transitions to released.
        self.assertEqual(magi.reap_idle_seats(), ["alice-1"])
        snap_after = herder_gui.build_state_snapshot()
        self.assertEqual(snap_after["released_count"], 1)
        self.assertEqual(snap_after["seats"][0]["release_reason"], "idle_timeout_120m")

    def test_invite_only_allowlist_and_kick(self) -> None:
        """Verify invite-only allowlist gating, allow/remove, and kick+block.

        Ensures unapproved handles fail closed when invite_only=True, approved
        handles can sit, and kicking force-releases seats and blocks the handle.
        """
        orig_allow = magi.ALLOWLIST_FILE
        try:
            # Step 1: Isolate ALLOWLIST_FILE inside the temp test root.
            magi.ALLOWLIST_FILE = magi.COMMS_DIR / "ALLOWLIST.txt"
            magi.CONFIG_FILE.write_text(
                json.dumps({"invite_only": True, "idle_timeout_minutes": 120}),
                encoding="utf-8",
            )

            # Step 2: Uninvited handle fails closed on sit.
            with self.assertRaises(SystemExit):
                self._run_cli(["sit", "--user", "stranger", "--cli", "claude"])

            # Step 3: Approve handle via 'allow' and verify sit now succeeds.
            self.assertEqual(self._run_cli(["allow", "friend"])[0], 0)
            self.assertEqual(self._run_cli(["sit", "--user", "friend", "--cli", "claude"])[0], 0)

            # Step 4: Kick handle and confirm seat is released and handle is blocked.
            self.assertEqual(self._run_cli(["kick", "friend"])[0], 0)
            presence = json.loads((magi.SEATS_DIR / "friend-1" / "presence.json").read_text(encoding="utf-8"))
            self.assertEqual(presence["status"], "released")
            self.assertEqual(presence["release_reason"], "kicked_by_host")
            self.assertIn("friend", magi.load_blocked_handles())
        finally:
            magi.ALLOWLIST_FILE = orig_allow

    def test_solo_pair_and_group_collaboration_modes(self) -> None:
        """Verify solo (1), pair (2), and group (3+ unlimited) human caps and CLI mode.

        Confirms a single human can still open multiple AI seats in solo/pair
        mode while additional humans beyond the mode cap fail closed, and tests
        cmd_mode display, STOP guard, get_work_mode fallback, and count_active_humans.
        """
        # Step 1: Switch to solo mode (max 1 human) and confirm display output.
        self.assertEqual(self._run_cli(["mode", "solo"])[0], 0)
        self.assertEqual(magi.get_work_mode(), "solo")
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        # Same human can still open a 2nd AI seat (alice-2) in solo mode.
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "codex"])[0], 0)
        self.assertEqual(magi.count_active_humans(), {"alice"})
        # Second human (bob) is blocked in solo mode.
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--user", "bob", "--cli", "gemini"])

        # Step 2: Switch to pair mode (max 2 humans); bob-1 and bob-2 both allowed.
        self.assertEqual(self._run_cli(["mode", "pair"])[0], 0)
        self.assertEqual(magi.get_work_mode(), "pair")
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "gemini"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "bob", "--cli", "claude"])[0], 0)
        self.assertEqual(magi.count_active_humans(), {"alice", "bob"})
        # Third human (carol) is blocked in pair mode.
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--user", "carol", "--cli", "claude"])

        # Step 3: Switch to group mode (3+ unlimited humans); carol and dana allowed.
        self.assertEqual(self._run_cli(["mode", "group"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "carol", "--cli", "claude"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--user", "dana", "--cli", "codex"])[0], 0)
        self.assertEqual(len(magi.count_active_humans()), 4)

        # Step 4: Read-only 'mode' prints current mode and active humans cleanly.
        rc_view, out_view = self._run_cli(["mode"])
        self.assertEqual(rc_view, 0)
        self.assertIn("group", out_view.lower())
        self.assertIn("alice", out_view)

        # Step 5: Mutating 'mode' fails closed when comms/STOP is active.
        self.assertEqual(self._run_cli(["stop", "--reason", "Mode guard test"])[0], 0)
        with self.assertRaises(SystemExit):
            self._run_cli(["mode", "solo"])
        self.assertEqual(self._run_cli(["stop", "--clear"])[0], 0)

        # Step 6: get_work_mode falls back safely to 'group' on invalid values.
        self.assertEqual(magi.get_work_mode({"work_mode": "invalid_mode"}), "group")

    def _init_temp_git_repo(self, default_branch: str = "main") -> None:
        """Initialize an isolated Git repository with one commit inside self.root.

        Configures a synthetic non-PII author identity so commits succeed on
        clean CI machines without global Git user settings.

        Args:
            default_branch: Initial branch name to create (default: 'main').
        """
        # Step 1: Initialize the temporary repository and set a local branch name.
        init_res = subprocess.run(
            ["git", "init", "-b", default_branch],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        if init_res.returncode != 0:
            # Fallback for older Git versions that do not support 'git init -b'.
            subprocess.run(["git", "init"], cwd=self.root, check=True, capture_output=True)
            subprocess.run(
                ["git", "checkout", "-b", default_branch],
                cwd=self.root,
                check=True,
                capture_output=True,
            )

        # Step 2: Set synthetic local Git identity (example.com is PII-safe).
        subprocess.run(
            ["git", "config", "user.name", "Magi Tester"],
            cwd=self.root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "tester@example.com"],
            cwd=self.root,
            check=True,
            capture_output=True,
        )

        # Step 3: Commit a seed file so HEAD points to a real commit.
        seed = self.root / "README.md"
        seed.write_text("# Temp MAGI_1 Repo\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init temp repo"],
            cwd=self.root,
            check=True,
            capture_output=True,
        )

    def _current_git_branch(self) -> str:
        """Return the active Git branch name inside self.root.

        Returns:
            str: Trimmed output of 'git rev-parse --abbrev-ref HEAD'.
        """
        # Query HEAD directly to verify branch transitions on disk.
        res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    def test_branch_create_and_switch_existing(self) -> None:
        """Verify magi.py branch creates magi/<seat>/<chunk> and reuses existing branches.

        Tests Plan-Before-Branch enforcement, creation from optional --base,
        next-step CLI guidance, and clean checkout when switching branches.
        """
        # Step 1: Initialize a temp Git repo on 'main', seat alice-1, and create plans.
        self._init_temp_git_repo("main")
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(
            self._run_cli(["plan", "auth-slice", "--seat", "alice-1", "--goal", "Auth slice", "--files", "workspace/auth.py"])[0],
            0,
        )
        self.assertEqual(
            self._run_cli(["plan", "second-slice", "--seat", "alice-1", "--goal", "Second slice", "--files", "workspace/two.py"])[0],
            0,
        )

        # Step 2: Create a standardized feature branch with valid chunk slug.
        rc_create, out_create = self._run_cli(["branch", "auth-slice", "--seat", "alice-1"])
        self.assertEqual(rc_create, 0)
        self.assertEqual(self._current_git_branch(), "magi/alice-1/auth-slice")
        self.assertIn("Active branch: magi/alice-1/auth-slice", out_create)
        self.assertIn("magi.py claim", out_create)

        # Step 3: Create a second branch explicitly from --base main.
        rc_base, _ = self._run_cli(["branch", "second-slice", "--base", "main", "--seat", "alice-1"])
        self.assertEqual(rc_base, 0)
        self.assertEqual(self._current_git_branch(), "magi/alice-1/second-slice")

        # Step 4: Re-running branch for auth-slice switches cleanly back to auth-slice.
        rc_switch, out_switch = self._run_cli(["branch", "auth-slice", "--seat", "alice-1"])
        self.assertEqual(rc_switch, 0)
        self.assertEqual(self._current_git_branch(), "magi/alice-1/auth-slice")
        self.assertIn("Active branch: magi/alice-1/auth-slice", out_switch)

    def test_branch_check_fails_on_main_and_passes_on_feature_branch(self) -> None:
        """Verify branch --check fails closed on main and passes on a feature branch.

        Protects normal repositories from accidental direct edits on main/master
        while allowing isolated magi/<seat>/<chunk> branches to proceed.
        """
        # Step 1: Initialize a temp Git repo on 'main', seat alice-1, and create plan.
        self._init_temp_git_repo("main")
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(
            self._run_cli(["plan", "guard-slice", "--seat", "alice-1", "--goal", "Guard slice", "--files", "workspace/guard.py"])[0],
            0,
        )

        # Step 2: Confirm --check exits non-zero (1) with guidance while on main.
        rc_main, out_main = self._run_cli(["branch", "--check"])
        self.assertEqual(rc_main, 1)
        self.assertIn("BLOCKED", out_main)
        self.assertIn("main", out_main)

        # Step 3: Switch to a standardized feature branch and verify --check passes.
        self.assertEqual(self._run_cli(["branch", "guard-slice", "--seat", "alice-1"])[0], 0)
        rc_feat, out_feat = self._run_cli(["branch", "--check"])
        self.assertEqual(rc_feat, 0)
        self.assertIn("OK:", out_feat)
        self.assertIn("magi/alice-1/guard-slice", out_feat)

    def test_branch_blocked_by_emergency_stop(self) -> None:
        """Verify comms/STOP blocks magi.py branch creation until cleared.

        Confirms fail-closed enforcement during emergency STOP and verifies
        normal branch creation resumes after stop --clear.
        """
        # Step 1: Initialize a temp Git repo on 'main', seat alice-1, plan, and trigger STOP.
        self._init_temp_git_repo("main")
        self.assertEqual(self._run_cli(["sit", "--user", "alice", "--cli", "claude"])[0], 0)
        self.assertEqual(
            self._run_cli(["plan", "frozen-slice", "--seat", "alice-1", "--goal", "Frozen slice", "--files", "workspace/frozen.py"])[0],
            0,
        )
        self.assertEqual(self._run_cli(["stop", "--reason", "Branch freeze"])[0], 0)

        # Step 2: Assert branch creation fails closed while comms/STOP is active.
        with self.assertRaises(SystemExit) as ctx:
            self._run_cli(["branch", "frozen-slice", "--seat", "alice-1"])
        self.assertIn("STOP ACTIVE", str(ctx.exception))
        self.assertEqual(self._current_git_branch(), "main")

        # Step 3: Clear STOP and verify branch creation now succeeds normally.
        self.assertEqual(self._run_cli(["stop", "--clear"])[0], 0)
        rc_after, _ = self._run_cli(["branch", "frozen-slice", "--seat", "alice-1"])
        self.assertEqual(rc_after, 0)
        self.assertEqual(self._current_git_branch(), "magi/alice-1/frozen-slice")

    def test_codeql_security_regressions(self) -> None:
        """Verify linear-time OSC stripping, path containment, and redacted logging.

        Covers regressions for polynomial ReDoS in display sanitization,
        path-injection containment on filesystem helpers, and redacted-only
        pattern audit output.
        """
        # Step 1: Verify linear-time ANSI OSC stripping on BEL, ST, and adversarial inputs.
        self.assertEqual(magi.sanitize_display_text("hi\x1b]0;title\x07there"), "hithere")
        self.assertEqual(magi.sanitize_display_text("hi\x1b]0;title\x1b\\there"), "hithere")
        adversarial = ("\x1b]" * 5000) + ("a" * 5000)
        cleaned = magi.sanitize_display_text(adversarial, max_chars=20)
        self.assertEqual(len(cleaned), 20)

        # Step 2: Verify path containment rejects traversal outside ROOT_DIR.
        escaped = self.root / ".." / "escaped_outside.json"
        with self.assertRaises(SystemExit):
            magi._require_contained_path(escaped, self.root)
        with self.assertRaises(SystemExit):
            magi.read_json_safe(escaped, root=self.root)
        with self.assertRaises(SystemExit):
            magi.atomic_write_text(escaped, "blocked\n", root=self.root)

        # Step 3: Verify redacted pattern audit never echoes matched literals.
        orig_check_root = check_magi1.ROOT_DIR
        check_magi1.ROOT_DIR = self.root
        try:
            leak_file = magi.WORKSPACE_DIR / "redaction_check.txt"
            synthetic_val = "ghp_" + "Z" * 36
            leak_file.write_text(f"line1\nval={synthetic_val}\n", encoding="utf-8")
            findings = check_magi1.audit_redacted_patterns()
            self.assertTrue(any("github_token" in msg and ":2" in msg for msg in findings))
            self.assertFalse(any(synthetic_val in msg for msg in findings))
            leak_file.unlink()
        finally:
            check_magi1.ROOT_DIR = orig_check_root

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
