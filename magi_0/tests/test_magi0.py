#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - PERSONAL 32-SEAT FLEET TEST SUITE
# ==============================================================================
# PROGRAM:       magi_0/tests/test_magi0.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying 32-seat
#                first-come-first-served seating, outbox messaging, claim
#                collision refusal, unclaim, room feed, doctor, --json CLI,
#                tap_in.py onboarding, mcp_server.py stdio JSON-RPC, STOP
#                brake, security hardening, JSON resilience, and check_magi0.py.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_0 test suite conforming to Rule 16.
#   2026-12-04  Magi 2  Expanded E2E, 32-seat grid, claims, staleness/reap,
#                       symlink/path security, JSON resilience, and gate tests.
#   2026-12-07  Magi 2  Added tests for claims, unclaim, room, doctor, --json,
#                       tap_in.py, and mcp_server.py stdio JSON-RPC round-trip.
# ==============================================================================

"""Deterministic unit and E2E security tests for MAGI_0."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from typing import List, Tuple

# Add magi_0 root to sys.path for reliable test discovery.
MAGI0_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI0_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI0_ROOT))

import check_magi0  # noqa: E402
import magi  # noqa: E402
import mcp_server  # noqa: E402
import tap_in  # noqa: E402


class TestMagi0Fleet(unittest.TestCase):
    """End-to-end and security tests for the 32-seat MAGI_0 personal fleet bus."""

    def setUp(self) -> None:
        """Bind MAGI_0 and gate module paths to an isolated temporary directory.

        Ensures tests never touch or pollute real fleet directories.
        """
        # Step 1: Allocate a fresh temporary workspace directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # Step 2: Save original module-level path bindings for magi and check_magi0.
        self._orig_magi = (magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE)
        self._orig_gate_root = check_magi0.ROOT_DIR
        # Step 3: Redirect all MAGI_0 paths to the temporary directory.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        check_magi0.ROOT_DIR = self.root
        magi.ensure_layout()

    def tearDown(self) -> None:
        """Restore original module paths and delete the temp workspace."""
        # Step 1: Restore saved path globals for both modules.
        magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE = self._orig_magi
        check_magi0.ROOT_DIR = self._orig_gate_root
        # Step 2: Remove temp files cleanly.
        self.tmp.cleanup()

    def _run_cli(self, argv: List[str]) -> Tuple[int, str]:
        """Run magi.main(argv) while capturing stdout for deterministic assertions.

        Args:
            argv: CLI argument list passed to magi.main.

        Returns:
            Tuple[int, str]: (exit_code, captured_stdout).
        """
        # Capture standard output without altering stderr or global streams permanently.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def _backdate_seat(self, seat_num: int, minutes_ago: int) -> str:
        """Rewrite a seat's presence.json last_seen to a past UTC timestamp.

        Args:
            seat_num: Seat number 1..32.
            minutes_ago: Number of minutes to subtract from current UTC time.

        Returns:
            str: Exact raw text written to presence.json.
        """
        # Mutate only last_seen so staleness checks trigger deterministically.
        p_path = magi.seat_dir(seat_num) / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=minutes_ago))
        raw = json.dumps(presence, indent=2, sort_keys=True) + "\n"
        p_path.write_text(raw, encoding="utf-8")
        return raw

    # --------------------------------------------------------------------------
    # Core Baseline Tests
    # --------------------------------------------------------------------------
    def test_first_come_first_served_seats_and_mail(self) -> None:
        """Verify lowest open seats (1, 2) are assigned and mail delivers cleanly."""
        # Step 1: Seat two agents on two simulated personal nodes.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)
        self.assertTrue((magi.COMMS_DIR / "agent1" / "presence.json").exists())
        self.assertTrue((magi.COMMS_DIR / "agent2" / "presence.json").exists())

        # Step 2: Send mail from Seat 1 to Seat 2 and acknowledge in Seat 2's inbox.
        rc, _ = self._run_cli(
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
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self._run_cli(["inbox", "--seat", "2", "--all"])[0], 0)
        # Step 3: Confirm Seat 2 recorded the acknowledged event ID in cursor.json.
        cursor = json.loads((magi.COMMS_DIR / "agent2" / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cursor["seen_ids"]), 1)

    def test_claim_collision_and_stop_brake(self) -> None:
        """Verify overlapping claims are refused and STOP halts mutating calls."""
        # Step 1: Seat Magi 1 and Magi 2.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])
        self._run_cli(["sit", "--cli", "gemini", "--host", "node-b"])

        # Step 2: Magi 1 claims src/core.py; Magi 2's overlapping claim is refused.
        self.assertEqual(self._run_cli(["claim", "src/core.py", "--seat", "1"])[0], 0)
        self.assertEqual(self._run_cli(["claim", "src/core.py", "--seat", "2"])[0], 1)

        # Step 3: Activate STOP and confirm new joins fail closed.
        self._run_cli(["stop"])
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--cli", "codex", "--host", "node-c"])
        # Step 4: Clear STOP and verify seating resumes.
        self._run_cli(["stop", "--clear"])
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-c"])[0], 0)

    def test_two_hour_idle_force_leave_law(self) -> None:
        """Verify MAGI_0 force-releases any seat inactive for >= 2 hours (120m)."""
        # Step 1: Seat Magi 1 and claim a file.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])
        self._run_cli(["claim", "src/idle.py", "--seat", "1"])

        # Step 2: Backdate Magi 1's last_seen to 121 minutes ago.
        self._backdate_seat(1, 121)

        # Step 3: Run reap and confirm Seat 1 is force-released and claims cleared.
        reaped = magi.reap_idle_seats()
        self.assertEqual(reaped, [1])
        updated = json.loads((magi.seat_dir(1) / "presence.json").read_text(encoding="utf-8"))
        self.assertEqual(updated["status"], "released")
        self.assertEqual(updated["release_reason"], "idle_timeout_120m")
        self.assertEqual(len(magi.collect_active_claims()), 0)

    # --------------------------------------------------------------------------
    # 1. Multi-Seat Messaging, Sanitization, Validation & Untrusted Fences
    # --------------------------------------------------------------------------
    def test_multiseat_messaging_routing_peek_validation_and_sanitization(self) -> None:
        """Verify direct/broadcast routing, peek vs all, validation, and ANSI/bidi stripping."""
        # Step 1: Seat three agents on seats 1, 2, and 3.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-1"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-2"])
        self._run_cli(["sit", "--cli", "gemini", "--host", "node-3"])

        # Step 2: Seat 1 sends direct (--to 2), alias (--to agent2), and broadcast (--to all).
        self.assertEqual(
            self._run_cli(
                ["send", "--seat", "1", "--to", "2", "--kind", "result", "--packet", "P1", "Direct numeric"]
            )[0],
            0,
        )
        self.assertEqual(
            self._run_cli(
                ["send", "--seat", "1", "--to", "agent2", "--kind", "review", "--packet", "P2", "Direct alias"]
            )[0],
            0,
        )
        # Include ANSI CSI/OSC escapes and Unicode bidi overrides in broadcast payload.
        hostile_text = "\x1b[31mRED\x1b[0m \x1b]0;title\x07safe\u202ebidi\u2066end"
        self.assertEqual(
            self._run_cli(
                ["send", "--seat", "1", "--to", "all", "--kind", "proposal", "--packet", "P3", hostile_text]
            )[0],
            0,
        )

        # Step 3: Sender (Seat 1) never receives its own broadcast or self-targeted messages.
        self._run_cli(
            ["send", "--seat", "1", "--to", "1", "--kind", "heartbeat", "--packet", "P4", "Self ping"]
        )
        rc, out_s1 = self._run_cli(["inbox", "--seat", "1", "--all"])
        self.assertEqual(rc, 0)
        self.assertIn("no new messages", out_s1)

        # Step 4: Seat 2 uses --peek; sees all 3 messages fenced & sanitized without cursor update.
        # Verify both direct routing formats (--to 2 and --to agent2) and broadcast (--to all).
        rc, peek_out = self._run_cli(["inbox", "--seat", "2", "--peek"])
        self.assertEqual(rc, 0)
        self.assertIn("Direct numeric", peek_out)
        self.assertIn("Direct alias", peek_out)
        self.assertIn("RED safebidiend", peek_out)
        # Ensure ANSI escapes and Unicode bidi control overrides are completely stripped.
        self.assertNotIn("\x1b", peek_out)
        self.assertNotIn("\u202e", peek_out)
        self.assertNotIn("\u2066", peek_out)
        # Ensure every peer message is wrapped in explicit untrusted-data fences.
        self.assertEqual(peek_out.count("--- BEGIN UNTRUSTED PEER MESSAGE ("), 3)
        self.assertEqual(peek_out.count("--- END UNTRUSTED PEER MESSAGE ("), 3)
        # Peek mode must never create or mutate cursor.json.
        self.assertFalse((magi.seat_dir(2) / "cursor.json").exists())

        # Step 5: Seat 2 uses --all; cursor.json records all 3 IDs and next poll is empty.
        rc, all_out = self._run_cli(["inbox", "--seat", "2", "--all"])
        self.assertEqual(rc, 0)
        self.assertEqual(all_out.count("--- BEGIN UNTRUSTED PEER MESSAGE ("), 3)
        cursor2 = json.loads((magi.seat_dir(2) / "cursor.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cursor2["seen_ids"]), 3)
        # Re-polling after --all must return zero unread messages.
        rc, second_out = self._run_cli(["inbox", "--seat", "2", "--all"])
        self.assertEqual(rc, 0)
        self.assertIn("no new messages", second_out)

        # Step 6: Seat 3 receives only the broadcast message, not Seat 2's direct mail.
        rc, out_s3 = self._run_cli(["inbox", "--seat", "3", "--all"])
        self.assertEqual(rc, 0)
        self.assertEqual(out_s3.count("--- BEGIN UNTRUSTED PEER MESSAGE ("), 1)
        self.assertIn("RED safebidiend", out_s3)
        self.assertNotIn("Direct numeric", out_s3)
        self.assertNotIn("Direct alias", out_s3)

        # Step 7: Invalid --kind, empty text, and >2000-char text must fail closed.
        # Reject unknown message kinds before writing to outbox.jsonl.
        with self.assertRaises(SystemExit):
            self._run_cli(
                ["send", "--seat", "1", "--to", "2", "--kind", "invalid_kind", "--packet", "E1", "hi"]
            )
        # Reject whitespace-only payloads.
        with self.assertRaises(SystemExit):
            self._run_cli(
                ["send", "--seat", "1", "--to", "2", "--kind", "result", "--packet", "E2", "   "]
            )
        # Reject payloads exceeding the 2000-character message limit.
        with self.assertRaises(SystemExit):
            self._run_cli(
                ["send", "--seat", "1", "--to", "2", "--kind", "result", "--packet", "E3", "x" * 2001]
            )

    # --------------------------------------------------------------------------
    # 2. 32-Seat Grid Limits, Lifecycle, Outbox Preservation & Token Auth
    # --------------------------------------------------------------------------
    def test_32_seat_grid_limits_lifecycle_and_token_verification(self) -> None:
        """Verify 32-seat cap, invalid/occupied seats, leave cleanup, reuse, and token auth."""
        # Step 1: First seat without --host defaults to generic 'workstation'.
        rc, _ = self._run_cli(["sit", "--cli", "claude"])
        self.assertEqual(rc, 0)
        p1 = json.loads((magi.seat_dir(1) / "presence.json").read_text(encoding="utf-8"))
        self.assertEqual(p1["host"], "workstation")

        # Step 2: Fill remaining seats 2..32 and confirm the 33rd sit fails closed.
        for idx in range(2, 33):
            rc, _ = self._run_cli(["sit", "--cli", f"cli{idx}", "--host", f"dev{idx}"])
            self.assertEqual(rc, 0)
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--cli", "extra", "--host", "dev33"])

        # Step 3: Requesting occupied --seat 5 or out-of-range --seat 0 / 33 fails closed.
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--cli", "dup", "--seat", "5"])
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--cli", "low", "--seat", "0"])
        with self.assertRaises(SystemExit):
            self._run_cli(["sit", "--cli", "high", "--seat", "33"])

        # Step 4: Seat 32 claims a file and sends a message, then leaves.
        self.assertEqual(self._run_cli(["claim", "src/grid.py", "--seat", "32"])[0], 0)
        self.assertEqual(
            self._run_cli(
                ["send", "--seat", "32", "--to", "1", "--kind", "result", "--packet", "G32", "Grid log"]
            )[0],
            0,
        )
        outbox_before = (magi.seat_dir(32) / "outbox.jsonl").read_text(encoding="utf-8")
        # current_seat.json points to 32 (most recent sit); leave must remove it and clear claims.
        self.assertTrue((magi.LOCAL_DIR / "current_seat.json").exists())
        self.assertEqual(self._run_cli(["leave", "--seat", "32"])[0], 0)
        self.assertFalse((magi.LOCAL_DIR / "current_seat.json").exists())
        self.assertEqual(len(magi.collect_active_claims()), 0)

        # Step 5: Reusing Seat 32 preserves prior outbox.jsonl history.
        self.assertEqual(self._run_cli(["sit", "--cli", "reused", "--host", "dev-r"])[0], 0)
        outbox_after = (magi.seat_dir(32) / "outbox.jsonl").read_text(encoding="utf-8")
        self.assertEqual(outbox_after, outbox_before)

        # Step 6: Tampering with local session token fails closed on authenticated commands.
        sess_path = magi.LOCAL_DIR / "seat_32.session.json"
        sess = json.loads(sess_path.read_text(encoding="utf-8"))
        sess["token"] = "0" * 32
        sess_path.write_text(json.dumps(sess), encoding="utf-8")
        with self.assertRaises(SystemExit):
            self._run_cli(["heartbeat", "--seat", "32"])
        with self.assertRaises(SystemExit):
            self._run_cli(
                ["send", "--seat", "32", "--to", "1", "--kind", "result", "--packet", "BAD", "No auth"]
            )

    # --------------------------------------------------------------------------
    # 3. Claims, Cross-Platform Normalization & TTL Bounds
    # --------------------------------------------------------------------------
    def test_claims_overlaps_cross_platform_and_ttl_bounds(self) -> None:
        """Verify exact/nested/case collisions, sibling allowance, backslashes, and TTLs."""
        # Step 1: Seat Magi 1 and Magi 2.
        self._run_cli(["sit", "--cli", "claude", "--host", "win-box"])
        self._run_cli(["sit", "--cli", "codex", "--host", "lin-box"])

        # Step 2: Magi 1 claims a directory and a Windows-style backslash path.
        self.assertEqual(self._run_cli(["claim", "src/core", r"src\sub\mod.py", "--seat", "1"])[0], 0)
        claims_data = json.loads((magi.seat_dir(1) / "claims.json").read_text(encoding="utf-8"))
        stored_paths = {item["path"] for item in claims_data["claims"]}
        self.assertIn("src/sub/mod.py", stored_paths)

        # Step 3: Exact, parent-child, child-parent, and case-insensitive collisions refused.
        # Exact path collision (Windows backslash normalized to POSIX slash).
        self.assertEqual(self._run_cli(["claim", "src/sub/mod.py", "--seat", "2"])[0], 1)
        # Child path inside Seat 1's claimed parent directory.
        self.assertEqual(self._run_cli(["claim", "src/core/engine.py", "--seat", "2"])[0], 1)
        # Parent directory containing Seat 1's claimed paths.
        self.assertEqual(self._run_cli(["claim", "src", "--seat", "2"])[0], 1)
        # Case-insensitive collisions for cross-platform safety on macOS/Windows.
        self.assertEqual(self._run_cli(["claim", "src/Core/Engine.py", "--seat", "2"])[0], 1)
        self.assertEqual(self._run_cli(["claim", "src/SUB/MOD.PY", "--seat", "2"])[0], 1)

        # Step 4: Sibling prefix (src/core vs src/core2) must be allowed.
        self.assertEqual(self._run_cli(["claim", "src/core2", "--seat", "2"])[0], 0)

        # Step 5: Expired TTL claim on Seat 1 is ignored so Seat 2 can claim the path.
        claims_path = magi.seat_dir(1) / "claims.json"
        past_iso = magi.utc_iso(magi.utc_now() - timedelta(minutes=5))
        claims_path.write_text(
            json.dumps(
                {
                    "seat": 1,
                    "claims": [{"path": "src/expired.py", "claimed_at": past_iso, "expires_at": past_iso}],
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(self._run_cli(["claim", "src/expired.py", "--seat", "2"])[0], 0)

        # Step 6: Invalid TTL values (0, -5, 99999) fail closed.
        for bad_ttl in ("0", "-5", "99999"):
            with self.assertRaises(SystemExit):
                self._run_cli(["claim", "src/ttl.py", "--seat", "2", "--ttl", bad_ttl])

    # --------------------------------------------------------------------------
    # 4. Read-Only `who` Staleness & `reap` STOP Guard
    # --------------------------------------------------------------------------
    def test_who_is_read_only_and_reap_respects_stop_guard(self) -> None:
        """Verify who never mutates stale presence.json and reap honors comms/STOP."""
        # Step 1: Seat Magi 1 and Magi 2; backdate Seat 1 beyond 120m while Seat 2 stays fresh.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-1"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-2"])
        self._run_cli(["claim", "src/stale.py", "--seat", "1"])
        raw_before = self._backdate_seat(1, 130)

        # Step 2: Run who; verify Seat 1 displays stale, Seat 2 active, and file is untouched.
        rc, who_out = self._run_cli(["who"])
        self.assertEqual(rc, 0)
        self.assertIn("Magi 1", who_out)
        self.assertIn("stale", who_out)
        self.assertIn("Magi 2", who_out)
        self.assertIn("active", who_out)
        raw_after = (magi.seat_dir(1) / "presence.json").read_text(encoding="utf-8")
        self.assertEqual(raw_after, raw_before)

        # Step 3: Activate STOP and confirm reap fails closed without mutating Seat 1.
        self._run_cli(["stop"])
        with self.assertRaises(SystemExit):
            self._run_cli(["reap"])
        self.assertEqual((magi.seat_dir(1) / "presence.json").read_text(encoding="utf-8"), raw_before)

        # Step 4: Clear STOP and run reap; Seat 1 is released while Seat 2 stays active.
        self._run_cli(["stop", "--clear"])
        rc, reap_out = self._run_cli(["reap"])
        self.assertEqual(rc, 0)
        self.assertIn("Magi 1", reap_out)
        p1 = json.loads((magi.seat_dir(1) / "presence.json").read_text(encoding="utf-8"))
        p2 = json.loads((magi.seat_dir(2) / "presence.json").read_text(encoding="utf-8"))
        self.assertEqual(p1["status"], "released")
        self.assertEqual(p2["status"], "active")
        self.assertEqual(len(magi.collect_active_claims()), 0)

    # --------------------------------------------------------------------------
    # 5. Security Hardening: Path Traversal & Symlink Chains
    # --------------------------------------------------------------------------
    def test_security_hardening_paths_and_symlinks(self) -> None:
        """Verify normalize_rel_path blocks traversal/protected dirs and writes block symlinks."""
        # Step 1: Reject traversal, absolute paths, dot, Windows drive, and protected prefixes.
        disallowed = [
            "../secret.txt",
            "src/../../escape.py",
            "/abs/path.py",
            ".",
            "C:/Windows/System32",
            ".magi_local/seat_1.session.json",
            ".git/config",
            "comms/agent1/presence.json",
            "src/\x00null.py",
        ]
        for bad_path in disallowed:
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(SystemExit):
                    magi.normalize_rel_path(bad_path)

        # Step 2: Reject symlinked target files on atomic_write_json, append_jsonl, and cmd_stop.
        # Create an external target outside ROOT_DIR to prove writes cannot escape via symlink.
        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside_target = Path(outside_dir.name) / "outside.txt"
        outside_target.write_text("original", encoding="utf-8")

        # Symlink three different target paths inside comms/ to the external file.
        link_json = magi.COMMS_DIR / "evil.json"
        link_jsonl = magi.COMMS_DIR / "evil.jsonl"
        os.symlink(outside_target, link_json)
        os.symlink(outside_target, link_jsonl)
        os.symlink(outside_target, magi.STOP_FILE)

        # Each write primitive must fail closed before touching the symlink target.
        with self.assertRaises(SystemExit):
            magi.atomic_write_json(link_json, {"x": 1})
        with self.assertRaises(SystemExit):
            magi.append_jsonl(link_jsonl, {"x": 1})
        with self.assertRaises(SystemExit):
            self._run_cli(["stop"])
        # Confirm outside target was never overwritten through any symlink.
        self.assertEqual(outside_target.read_text(encoding="utf-8"), "original")
        magi.STOP_FILE.unlink()

        # Step 3: Reject symlinked parent directories on atomic_write_json, append_jsonl, cmd_stop.
        # Create an external directory and link it inside comms/ as a fake seat folder.
        outside_parent = Path(outside_dir.name) / "outside_sub"
        outside_parent.mkdir()
        linked_parent = magi.COMMS_DIR / "linked_seat"
        os.symlink(outside_parent, linked_parent)

        # Verify parent-chain symlink checks fire for JSON and JSONL writers.
        with self.assertRaises(SystemExit):
            magi.atomic_write_json(linked_parent / "presence.json", {"x": 1})
        with self.assertRaises(SystemExit):
            magi.append_jsonl(linked_parent / "outbox.jsonl", {"x": 1})

        # Point STOP_FILE inside a symlinked parent directory to test cmd_stop parent guard.
        orig_stop = magi.STOP_FILE
        try:
            magi.STOP_FILE = linked_parent / "STOP"
            with self.assertRaises(SystemExit):
                self._run_cli(["stop"])
        finally:
            magi.STOP_FILE = orig_stop

    # --------------------------------------------------------------------------
    # 6. Corrupted JSON & Partial JSONL Resilience
    # --------------------------------------------------------------------------
    def test_corrupted_json_and_partial_jsonl_resilience(self) -> None:
        """Verify truncated/non-dict JSONL lines and malformed claims.json never crash reads."""
        # Step 1: Seat Magi 1 and Magi 2; craft a noisy outbox.jsonl on Seat 1.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-1"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-2"])
        valid_event = {
            "event_id": "agent1:OK:1234abcd",
            "timestamp": magi.utc_iso(),
            "from_seat": 1,
            "to": "2",
            "kind": "result",
            "packet": "OK",
            "text": "Survived corruption",
        }
        noisy_lines = [
            '{"event_id": "truncated',
            "[]",
            "123",
            '"plain-string"',
            json.dumps(valid_event),
        ]
        (magi.seat_dir(1) / "outbox.jsonl").write_text("\n".join(noisy_lines) + "\n", encoding="utf-8")

        # Step 2: Seat 2's inbox skips bad lines cleanly and delivers the valid event.
        rc, out = self._run_cli(["inbox", "--seat", "2", "--all"])
        self.assertEqual(rc, 0)
        self.assertIn("Survived corruption", out)
        self.assertEqual(out.count("--- BEGIN UNTRUSTED PEER MESSAGE ("), 1)

        # Step 3: Write malformed claims.json on Seat 1 (null list) and valid claim on Seat 2.
        (magi.seat_dir(1) / "claims.json").write_text('{"claims": null}', encoding="utf-8")
        self.assertEqual(self._run_cli(["claim", "src/healthy.py", "--seat", "2"])[0], 0)
        active = magi.collect_active_claims()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["seat"], 2)
        self.assertEqual(active[0]["path"], "src/healthy.py")

    # --------------------------------------------------------------------------
    # 7. check_magi0.py Verification Gate Tests (Isolated Temp Dir)
    # --------------------------------------------------------------------------
    def test_check_magi0_gate_detections_and_clean_room(self) -> None:
        """Verify check_magi0 detects secrets/PII, symlinks, Rule 16, collisions, and clean pass."""
        # Step 1: Build a clean-room workspace with Rule 16 compliant code and valid handoff.
        clean_py = self.root / "sample_ok.py"
        clean_py.write_text(
            "\n".join(
                [
                    "# PROGRAM:       sample_ok.py",
                    "# PROGRAMMER:    Magi Pact Open Contributors",
                    "# LAST MODIFIED: 2026-12-04",
                    "# PURPOSE:       Clean sample module for gate verification.",
                    "# Comment line ensuring comfortable Rule 16 density.",
                    "def add(a: int, b: int) -> int:",
                    '    """Return sum of two integers."""',
                    "    return a + b",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (self.root / "MASTER_HANDOFF.md").write_text("# Handoff\nShort clean summary.\n", encoding="utf-8")

        # Step 2: Confirm clean room passes every gate check and main(["--skip-tests"]) == 0.
        self.assertEqual(check_magi0.check_rule16_all(), [])
        self.assertEqual(check_magi0.check_claim_collisions(), [])
        self.assertEqual(check_magi0.check_handoff_budget(), [])
        self.assertEqual(check_magi0.check_pii_and_secrets(), [])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(check_magi0.main(["--skip-tests"]), 0)

        # Step 3: Inject synthetic secrets/PII (constructed via concat to avoid literal match).
        # Dynamic concatenation prevents static scanners from false-positiving on this test file.
        leak_file = self.root / "leak.txt"
        synthetic_pat = "ghp_" + "A" * 36
        synthetic_mail = "tester" + "@" + "example" + ".org"
        synthetic_home = "/" + "home" + "/" + "alice"
        synthetic_ip = "192." + "168." + "1.50"
        leak_file.write_text(
            f"tok={synthetic_pat}\nmail={synthetic_mail}\ndir={synthetic_home}\nip={synthetic_ip}\n",
            encoding="utf-8",
        )
        # Confirm every injected secret/PII class is flagged by check_pii_and_secrets().
        pii_findings = check_magi0.check_pii_and_secrets()
        joined_pii = "\n".join(pii_findings)
        self.assertIn("github_pat", joined_pii)
        self.assertIn("email_address", joined_pii)
        self.assertIn("unix_home_path", joined_pii)
        self.assertIn("private_or_tailscale_ip", joined_pii)
        leak_file.unlink()

        # Step 4: Inject a symlink inside workspace and verify fail-closed detection.
        sym_path = self.root / "sneaky_link.txt"
        os.symlink(clean_py, sym_path)
        sym_findings = check_magi0.check_pii_and_secrets()
        self.assertTrue(any("Symlink detected" in msg for msg in sym_findings))
        sym_path.unlink()

        # Step 5: Inject a Rule 16 violating Python file (missing header + 0% comments).
        bad_py = self.root / "bad_module.py"
        bad_py.write_text("x = 1\ny = 2\nz = x + y\n", encoding="utf-8")
        r16_findings = check_magi0.check_rule16_all()
        self.assertTrue(any("4-line header" in msg for msg in r16_findings))
        self.assertTrue(any("comment density" in msg for msg in r16_findings))
        bad_py.unlink()

        # Step 6: Inject overlapping active claims on two seats and verify collision detection.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])
        future_iso = magi.utc_iso(magi.utc_now() + timedelta(minutes=30))
        now_iso = magi.utc_iso()
        (magi.seat_dir(1) / "claims.json").write_text(
            json.dumps({"seat": 1, "claims": [{"path": "src/app", "claimed_at": now_iso, "expires_at": future_iso}]}),
            encoding="utf-8",
        )
        (magi.seat_dir(2) / "claims.json").write_text(
            json.dumps({"seat": 2, "claims": [{"path": "src/app/main.py", "claimed_at": now_iso, "expires_at": future_iso}]}),
            encoding="utf-8",
        )
        coll_findings = check_magi0.check_claim_collisions()
        self.assertEqual(len(coll_findings), 1)
        self.assertIn("Claim collision", coll_findings[0])

    # --------------------------------------------------------------------------
    # 8. CodeQL Security Regression Tests (Linear ReDoS, Path Containment, Redaction)
    # --------------------------------------------------------------------------
    def test_codeql_hardening_regressions(self) -> None:
        """Verify linear-time ANSI stripping, path containment, and redacted gate output."""
        # Step 1: Verify ANSI/OSC stripping handles normal and adversarial inputs in linear time.
        raw = "\x1b[31mred\x1b[0m\x1b]0;title\x07\x1b]2;st\x1b\\ok\x1bM\u202e"
        self.assertEqual(magi.sanitize_display_text(raw), "redok")
        adversarial = ("\x1b]" + "A" * 5000) * 4 + ("\x1b[" + "0" * 5000) * 4
        cleaned = magi.sanitize_display_text(adversarial)
        self.assertNotIn("\x1b", cleaned)

        # Step 2: Verify _require_contained_path blocks root escapes while allowing in-root paths.
        inside = self.root / "comms" / "agent1" / "presence.json"
        self.assertEqual(magi._require_contained_path(inside, self.root), inside)
        outside = self.root / ".." / "escape_attempt.json"
        with self.assertRaises(SystemExit):
            magi._require_contained_path(outside, self.root)

        # Step 3: Verify audit_workspace_content never emits matched secret literals.
        leak_file = self.root / "redaction_check.txt"
        synthetic_pat = "ghp_" + "Z" * 36
        leak_file.write_text(f"line1\ntok={synthetic_pat}\n", encoding="utf-8")
        findings = check_magi0.audit_workspace_content()
        self.assertTrue(any("github_pat" in msg and ":2" in msg for msg in findings))
        self.assertFalse(any(synthetic_pat in msg for msg in findings))
        leak_file.unlink()

    # --------------------------------------------------------------------------
    # 9. Solo-Essential Commands: claims, unclaim, room, doctor & --json Parity
    # --------------------------------------------------------------------------
    def test_claims_unclaim_and_json_outputs(self) -> None:
        """Verify claims, unclaim (targeted & --all), and --json outputs for who/claims/inbox."""
        # Step 1: Seat Magi 1 and Magi 2 and claim two paths on Seat 1.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])
        self.assertEqual(
            self._run_cli(["claim", "src/alpha.py", "src/beta.py", "--seat", "1"])[0], 0
        )

        # Step 2: Verify who --json omits token_sha256 and reports both active seats.
        # Robot CLI JSON output must never leak private or hashed session tokens.
        rc, who_json_raw = self._run_cli(["who", "--json"])
        self.assertEqual(rc, 0)
        who_data = json.loads(who_json_raw)
        self.assertEqual(len(who_data), 2)
        self.assertEqual(who_data[0]["seat"], 1)
        self.assertEqual(who_data[0]["status"], "active")
        self.assertNotIn("token_sha256", who_data[0])

        # Step 3: Verify claims (human & --json) lists both claims.
        # Active claims are sorted deterministically by seat and path.
        rc, claims_text = self._run_cli(["claims"])
        self.assertEqual(rc, 0)
        self.assertIn("src/alpha.py", claims_text)
        rc, claims_json_raw = self._run_cli(["claims", "--json"])
        self.assertEqual(rc, 0)
        claims_data = json.loads(claims_json_raw)
        self.assertEqual([c["path"] for c in claims_data], ["src/alpha.py", "src/beta.py"])

        # Step 4: Unclaim src/alpha.py on Seat 1 so Seat 2 can claim it cleanly.
        # Targeted unclaim releases only the specified path without touching beta.py.
        self.assertEqual(self._run_cli(["unclaim", "src/alpha.py", "--seat", "1"])[0], 0)
        self.assertEqual(self._run_cli(["claim", "src/alpha.py", "--seat", "2"])[0], 0)

        # Step 5: Unclaim --all on Seat 1 clears remaining beta.py while keeping Seat 2's claim.
        # Single-writer isolation ensures Seat 1 cannot affect Seat 2's claims.json.
        self.assertEqual(self._run_cli(["unclaim", "--all", "--seat", "1"])[0], 0)
        rc, claims_after_raw = self._run_cli(["claims", "--json"])
        self.assertEqual(rc, 0)
        claims_after = json.loads(claims_after_raw)
        self.assertEqual(len(claims_after), 1)
        self.assertEqual(claims_after[0]["seat"], 2)
        self.assertEqual(claims_after[0]["path"], "src/alpha.py")

        # Step 6: Calling unclaim with neither paths nor --all fails closed.
        with self.assertRaises(SystemExit):
            self._run_cli(["unclaim", "--seat", "2"])

        # Step 7: Verify inbox --json delivers structured sanitized messages and honors --peek.
        # ANSI escape sequences are stripped before JSON serialization and cursor stays untouched.
        self._run_cli(
            ["send", "--seat", "1", "--to", "2", "--kind", "result", "--packet", "J1", "\x1b[32mOK\x1b[0m"]
        )
        rc, inbox_json_raw = self._run_cli(["inbox", "--seat", "2", "--peek", "--json"])
        self.assertEqual(rc, 0)
        inbox_data = json.loads(inbox_json_raw)
        self.assertEqual(len(inbox_data), 1)
        self.assertEqual(inbox_data[0]["text"], "OK")
        self.assertFalse((magi.seat_dir(2) / "cursor.json").exists())

    def test_room_feed_and_doctor_health_checks(self) -> None:
        """Verify room chronological feed/filters/JSON and doctor read-only diagnostics."""
        # Step 1: Seat two agents and send messages of different kinds.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])
        self._run_cli(["sit", "--cli", "gemini", "--host", "node-b"])
        self._run_cli(["send", "--seat", "1", "--to", "all", "--kind", "proposal", "--packet", "R1", "Plan A"])
        self._run_cli(["send", "--seat", "2", "--to", "1", "--kind", "review", "--packet", "R2", "Looks good"])

        # Step 2: Verify room --json returns both messages, and --kind / --seat / --limit filter cleanly.
        rc, room_raw = self._run_cli(["room", "--json"])
        self.assertEqual(rc, 0)
        room_msgs = json.loads(room_raw)
        self.assertEqual(len(room_msgs), 2)
        rc, filtered_raw = self._run_cli(["room", "--kind", "review", "--seat", "2", "--limit", "1", "--json"])
        self.assertEqual(rc, 0)
        filtered = json.loads(filtered_raw)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["packet"], "R2")

        # Step 3: Verify doctor --json passes on a healthy room.
        rc, doc_raw = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(doc_raw)
        self.assertTrue(doc["ok"])
        self.assertFalse(doc["stop_active"])
        self.assertEqual(doc["active_seats"], 2)

        # Step 4: Verify doctor reports STOP_ACTIVE and returns exit code 1 when comms/STOP exists.
        self._run_cli(["stop", "--reason", "maintenance"])
        rc, doc_stop_raw = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc, 1)
        doc_stop = json.loads(doc_stop_raw)
        self.assertFalse(doc_stop["ok"])
        self.assertTrue(doc_stop["stop_active"])
        self._run_cli(["stop", "--clear"])

    # --------------------------------------------------------------------------
    # 10. tap_in.py 1-Command Solo Onboarding Tests
    # --------------------------------------------------------------------------
    def test_tap_in_auto_init_seat_card_json_and_stop_guard(self) -> None:
        """Verify tap_in.py auto-initializes comms/, sits, runs doctor, and fails closed on STOP."""
        # Step 1: Remove comms/ to prove tap_in.py auto-initializes the workspace cleanly.
        magi.COMMS_DIR.rmdir()
        self.assertFalse(magi.COMMS_DIR.exists())

        # Step 2: Run tap_in.py in --json mode and verify seat card + healthy doctor report.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tap_in.main(["--cli", "claude", "--host", "solo-box", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(magi.COMMS_DIR.exists())
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["seat"], 1)
        self.assertEqual(data["cli"], "claude")
        self.assertEqual(data["host"], "solo-box")
        self.assertTrue(data["doctor"]["ok"])

        # Step 3: Run tap_in.py in human-readable mode for Seat 2.
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = tap_in.main(["--cli", "codex", "--host", "solo-box"])
        self.assertEqual(rc2, 0)
        self.assertIn("MAGI_0 SOLO SEAT CARD", buf2.getvalue())
        self.assertIn("Magi 2", buf2.getvalue())

        # Step 4: Activate STOP and confirm tap_in.py fails closed with exit code 1.
        self._run_cli(["stop"])
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc3 = tap_in.main(["--cli", "gemini", "--json"])
        self.assertEqual(rc3, 1)
        err_data = json.loads(buf3.getvalue())
        self.assertFalse(err_data["ok"])
        self.assertTrue(err_data["stop_active"])

    # --------------------------------------------------------------------------
    # 11. mcp_server.py Stdio JSON-RPC 2.0 Round-Trip Tests
    # --------------------------------------------------------------------------
    def test_mcp_server_stdio_roundtrip_resources_tools_and_stop_guard(self) -> None:
        """Verify MAGI_0 MCP stdio server resources, 4 read-only tools, annotations, and STOP guard."""
        # Step 1: Populate workspace with 2 seats, 1 claim, 1 message, and MASTER_HANDOFF.md.
        self._run_cli(["sit", "--cli", "claude", "--host", "node-1"])
        self._run_cli(["sit", "--cli", "codex", "--host", "node-2"])
        self._run_cli(["claim", "src/mcp_target.py", "--seat", "1"])
        self._run_cli(
            ["send", "--seat", "1", "--to", "2", "--kind", "handoff", "--packet", "M0-1", "Ready for review"]
        )
        (self.root / "MASTER_HANDOFF.md").write_text("# Handoff\nSolo fleet ready.\n", encoding="utf-8")

        # Step 2: Drive a full JSON-RPC 2.0 stdio session through serve_streams().
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "magi0://seats"}},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "magi0://claims"}},
            {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "magi0://handoff"}},
            {"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "magi0://room"}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "magi0_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "magi0_who", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "magi0_claims", "arguments": {}}},
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "magi0_inbox_peek", "arguments": {"seat": 2}},
            },
        ]
        stdin_stream = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout_stream = io.StringIO()
        server = mcp_server.Magi0McpServer(root_dir=self.root)
        self.assertEqual(server.serve_streams(stdin_stream, stdout_stream), 0)

        # Parse responses keyed by JSON-RPC id (notification produces no response).
        responses = {
            resp["id"]: resp
            for resp in (json.loads(line) for line in stdout_stream.getvalue().splitlines() if line.strip())
        }
        self.assertEqual(len(responses), 12)

        # Verify initialize capabilities advertise both tools and resources.
        caps = responses[1]["result"]["capabilities"]
        self.assertIn("tools", caps)
        self.assertIn("resources", caps)
        self.assertEqual(responses[2]["result"], {})

        # Verify all 4 canonical resources are listed and readable.
        # Confirm seats, claims, handoff markdown, and room feed return expected payloads.
        res_uris = [r["uri"] for r in responses[3]["result"]["resources"]]
        self.assertEqual(
            res_uris,
            ["magi0://seats", "magi0://claims", "magi0://handoff", "magi0://room"],
        )
        seats_res = json.loads(responses[4]["result"]["contents"][0]["text"])
        self.assertEqual(len(seats_res), 2)
        claims_res = json.loads(responses[5]["result"]["contents"][0]["text"])
        self.assertEqual(claims_res[0]["path"], "src/mcp_target.py")
        self.assertIn("Solo fleet ready.", responses[6]["result"]["contents"][0]["text"])
        room_res = json.loads(responses[7]["result"]["contents"][0]["text"])
        self.assertEqual(room_res[0]["packet"], "M0-1")

        # Verify all 4 tools carry readOnlyHint=True ToolAnnotations.
        # Every MAGI_0 MCP tool must explicitly declare non-destructive read-only semantics.
        tools_list = responses[8]["result"]["tools"]
        self.assertEqual(
            [t["name"] for t in tools_list],
            ["magi0_status", "magi0_who", "magi0_claims", "magi0_inbox_peek"],
        )
        for tool in tools_list:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])

        # Verify tool call payloads and non-mutating inbox peek behavior.
        # Confirm status, who, claims, and inbox_peek return structured JSON results.
        status_payload = json.loads(responses[9]["result"]["content"][0]["text"])
        self.assertTrue(status_payload["ok"])
        self.assertFalse(status_payload["stop_active"])
        self.assertEqual(status_payload["active_seats"], 2)
        who_payload = json.loads(responses[10]["result"]["content"][0]["text"])
        self.assertEqual(who_payload["count"], 2)
        claims_payload = json.loads(responses[11]["result"]["content"][0]["text"])
        self.assertEqual(claims_payload["count"], 1)
        peek_payload = json.loads(responses[12]["result"]["content"][0]["text"])
        self.assertEqual(peek_payload["unread_count"], 1)
        self.assertEqual(peek_payload["messages"][0]["text"], "Ready for review")
        # Confirm magi0_inbox_peek never created or mutated Seat 2's cursor.json.
        self.assertFalse((magi.seat_dir(2) / "cursor.json").exists())

        # Step 3: Activate comms/STOP and verify operational tools + resources fail closed.
        # magi0_status remains callable to report stop_active=True while others refuse reads.
        self._run_cli(["stop"])
        stop_who = server.call_tool("magi0_who", {})
        self.assertTrue(stop_who["isError"])
        self.assertTrue(json.loads(stop_who["content"][0]["text"])["stop_active"])
        stop_status = server.call_tool("magi0_status", {})
        self.assertFalse(stop_status["isError"])
        self.assertTrue(json.loads(stop_status["content"][0]["text"])["stop_active"])
        stop_res = server.handle_message(
            {"jsonrpc": "2.0", "id": 99, "method": "resources/read", "params": {"uri": "magi0://seats"}}
        )
        assert stop_res is not None
        self.assertIn("error", stop_res)
        self.assertIn("STOP_ACTIVE", stop_res["error"]["message"])


if __name__ == "__main__":
    unittest.main()
