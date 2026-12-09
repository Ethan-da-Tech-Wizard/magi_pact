#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - RESOURCE RESERVATIONS, ATOMIC SEQUENCES & ERGONOMICS TEST SUITE
# ==============================================================================
# PROGRAM:       magi_0/tests/test_magi0_resources_seq.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying MAGI_0 shared
#                non-file resource reservations, atomic monotonic sequence
#                allocation (including 8-thread concurrency and stale-lock
#                recovery), claims/unclaim, doctor --json, who/inbox --json,
#                and check_magi0.py Resource Collisions + --skip-tests gates.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 5  Initial test suite for MAGI_0 resource & sequence parity.
# ==============================================================================

"""Unit, concurrency, and security tests for MAGI_0 resources, sequences, and JSON CLI."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from typing import List, Set, Tuple

# Ensure magi_0 root is on sys.path for reliable unittest discovery.
MAGI0_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI0_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI0_ROOT))

import check_magi0  # noqa: E402
import magi  # noqa: E402


class TestMagi0ResourcesAndSequences(unittest.TestCase):
    """Tests for MAGI_0 resource reservations, atomic sequences, doctor, and JSON CLI."""

    def setUp(self) -> None:
        """Bind MAGI_0 and check_magi0 paths to a fresh isolated temp workspace."""
        # Step 1: Create temporary directory and snapshot original module globals.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig_magi = (magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE)
        self._orig_gate_root = check_magi0.ROOT_DIR
        # Step 2: Redirect all module paths into the isolated temporary directory.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        check_magi0.ROOT_DIR = self.root
        magi.ensure_layout()

    def tearDown(self) -> None:
        """Restore original module path bindings and clean up temp workspace."""
        magi.ROOT_DIR, magi.COMMS_DIR, magi.LOCAL_DIR, magi.STOP_FILE = self._orig_magi
        check_magi0.ROOT_DIR = self._orig_gate_root
        self.tmp.cleanup()

    def _run_cli(self, argv: List[str]) -> Tuple[int, str]:
        """Execute magi.main(argv) and return (exit_code, captured_stdout).

        Args:
            argv: CLI arguments passed to magi.main.

        Returns:
            Tuple[int, str]: Process exit code and captured stdout text.
        """
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def _backdate_seat(self, seat_num: int, minutes_ago: int) -> None:
        """Backdate a seat's presence.json last_seen to simulate inactivity.

        Args:
            seat_num: Seat number 1..32.
            minutes_ago: Minutes in the past for last_seen.
        """
        p_path = magi.seat_dir(seat_num) / "presence.json"
        presence = json.loads(p_path.read_text(encoding="utf-8"))
        presence["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=minutes_ago))
        p_path.write_text(json.dumps(presence, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # --------------------------------------------------------------------------
    # Shared Non-File Resource Reservations
    # --------------------------------------------------------------------------
    def test_reserve_collision_unreserve_and_prefix_filter(self) -> None:
        """Verify reserve, cross-seat collision refusal, prefix filtering, and unreserve."""
        # Step 1: Seat Magi 1 and Magi 2 in the isolated fleet.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)

        # Step 2: Magi 1 reserves two resources with --json output and verifies schema.
        rc, out = self._run_cli(
            [
                "reserve",
                "port:5432",
                "db:test_users",
                "--ttl",
                "30",
                "--reason",
                "integration suite",
                "--seat",
                "1",
                "--json",
            ]
        )
        # Confirm reservation succeeded and recorded both requested keys for Magi 1.
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["seat"], 1)
        self.assertEqual(len(data["reserved"]), 2)

        # Step 3: Magi 2 attempts to reserve an overlapping key (case-insensitive) and fails closed.
        rc_col, out_col = self._run_cli(
            ["reserve", "PORT:5432", "--seat", "2", "--json"]
        )
        # Collision JSON must report ok=False, normalized key, and owning seat number.
        self.assertEqual(rc_col, 1)
        col_data = json.loads(out_col)
        self.assertFalse(col_data["ok"])
        self.assertEqual(col_data["collisions"][0]["key"], "port:5432")
        self.assertEqual(col_data["collisions"][0]["owner_seat"], 1)

        # Step 4: Prefix filter returns only matching resources without touching disk.
        rc_res, out_res = self._run_cli(["resources", "--prefix", "port:", "--json"])
        self.assertEqual(rc_res, 0)
        listed = json.loads(out_res)
        self.assertEqual([r["key"] for r in listed], ["port:5432"])

        # Step 5: Magi 1 unreserves port:5432, then Magi 2 can acquire it cleanly.
        self.assertEqual(
            self._run_cli(["unreserve", "--key", "port:5432", "--seat", "1"])[0], 0
        )
        # Magi 2 now succeeds because port:5432 is no longer held by any active peer.
        self.assertEqual(
            self._run_cli(["reserve", "port:5432", "--seat", "2"])[0], 0
        )

        # Step 6: Unreserve --all clears remaining reservations for Magi 1.
        self.assertEqual(self._run_cli(["unreserve", "--all", "--seat", "1"])[0], 0)
        rc_after, out_after = self._run_cli(["resources", "--json"])
        self.assertEqual(rc_after, 0)
        # Only Magi 2's port:5432 reservation should remain active fleet-wide.
        remaining = json.loads(out_after)
        self.assertEqual([(r["seat"], r["key"]) for r in remaining], [(2, "port:5432")])

    def test_resource_key_validation_ttl_bounds_and_symlink_rejection(self) -> None:
        """Verify strict resource key regex, TTL bounds, and symlink fail-closed checks."""
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)

        # Step 1: Invalid keys (traversal, leading/trailing slash, control chars) must fail.
        for bad_key in ("../escape", "port:../1", "/leading", "trailing/", "bad\x07key", "a" * 65):
            with self.assertRaises(SystemExit):
                self._run_cli(["reserve", bad_key, "--seat", "1"])

        # Step 2: Out-of-range TTL values (0 and 1441) must fail closed.
        for bad_ttl in ("0", "1441"):
            with self.assertRaises(SystemExit):
                self._run_cli(["reserve", "port:8080", "--ttl", bad_ttl, "--seat", "1"])

        # Step 3: Symlinked resources.json must be rejected by reserve (fail-closed).
        res_path = magi.seat_dir(1) / "resources.json"
        if res_path.exists():
            res_path.unlink()
        # Point resources.json at an external file to verify symlink-chain rejection.
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        res_path.symlink_to(outside)
        with self.assertRaises(SystemExit):
            self._run_cli(["reserve", "port:8080", "--seat", "1"])

    def test_leave_and_reap_clear_resources(self) -> None:
        """Verify both leave and reap clear resources.json alongside claims.json."""
        # Step 1: Seat Magi 1 and Magi 2 and reserve resources on each.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)
        self.assertEqual(self._run_cli(["reserve", "port:3000", "--seat", "1"])[0], 0)
        self.assertEqual(self._run_cli(["reserve", "port:4000", "--seat", "2"])[0], 0)

        # Step 2: Magi 1 leaves -> resources.json cleared.
        self.assertEqual(self._run_cli(["leave", "--seat", "1"])[0], 0)
        res1 = json.loads((magi.seat_dir(1) / "resources.json").read_text(encoding="utf-8"))
        self.assertEqual(res1["resources"], [])

        # Step 3: Backdate Magi 2 past 120m and run reap -> resources.json cleared.
        self._backdate_seat(2, 130)
        self.assertEqual(self._run_cli(["reap"])[0], 0)
        res2 = json.loads((magi.seat_dir(2) / "resources.json").read_text(encoding="utf-8"))
        self.assertEqual(res2["resources"], [])

    # --------------------------------------------------------------------------
    # Claims / Unclaim, Who --json, Inbox --json, and Doctor --json
    # --------------------------------------------------------------------------
    def test_claims_unclaim_who_json_and_inbox_json(self) -> None:
        """Verify claims/unclaim, who --json, and inbox --json cursor behavior."""
        # Step 1: Seat Magi 1 and Magi 2, then check who --json output.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)
        rc_who, out_who = self._run_cli(["who", "--json"])
        self.assertEqual(rc_who, 0)
        seats = json.loads(out_who)
        self.assertEqual([s["seat"] for s in seats], [1, 2])
        self.assertTrue(all(s["status"] == "active" for s in seats))

        # Step 2: Claim two files, inspect via claims --json, then unclaim one and --all.
        self.assertEqual(
            self._run_cli(["claim", "src/a.py", "src/b.py", "--seat", "1"])[0], 0
        )
        # Verify both file claims appear in the fleet-wide JSON listing.
        rc_c, out_c = self._run_cli(["claims", "--json"])
        self.assertEqual(rc_c, 0)
        self.assertEqual({c["path"] for c in json.loads(out_c)}, {"src/a.py", "src/b.py"})

        # Release a single claim and verify only the sibling claim remains.
        self.assertEqual(
            self._run_cli(["unclaim", "--path", "src/a.py", "--seat", "1"])[0], 0
        )
        rc_c2, out_c2 = self._run_cli(["claims", "--json"])
        self.assertEqual(rc_c2, 0)
        self.assertEqual([c["path"] for c in json.loads(out_c2)], ["src/b.py"])

        # Release all remaining claims for Magi 1 and verify empty list.
        self.assertEqual(self._run_cli(["unclaim", "--all", "--seat", "1"])[0], 0)
        self.assertEqual(json.loads(self._run_cli(["claims", "--json"])[1]), [])

        # Step 3: Send mail from Magi 1 to Magi 2 and verify inbox --json --peek vs --all.
        self.assertEqual(
            self._run_cli(
                ["send", "--seat", "1", "--to", "2", "--kind", "proposal", "--packet", "P1", "hello"]
            )[0],
            0,
        )
        # Peek returns unread messages as a sanitized JSON list without advancing cursor.json.
        rc_peek, out_peek = self._run_cli(["inbox", "--seat", "2", "--peek", "--json"])
        self.assertEqual(rc_peek, 0)
        peek_data = json.loads(out_peek)
        self.assertEqual(len(peek_data), 1)
        self.assertEqual(peek_data[0]["text"], "hello")
        self.assertFalse((magi.seat_dir(2) / "cursor.json").exists())

        # --all acknowledges unread messages and persists cursor.json.
        rc_ack, out_ack = self._run_cli(["inbox", "--seat", "2", "--all", "--json"])
        self.assertEqual(rc_ack, 0)
        ack_data = json.loads(out_ack)
        self.assertEqual(len(ack_data), 1)
        self.assertTrue((magi.seat_dir(2) / "cursor.json").exists())

        # Step 4: Subsequent inbox --json poll reports zero unread messages.
        rc_empty, out_empty = self._run_cli(["inbox", "--seat", "2", "--all", "--json"])
        self.assertEqual(rc_empty, 0)
        self.assertEqual(json.loads(out_empty), [])

    def test_doctor_json_reports_seats_collisions_stop_and_sequences(self) -> None:
        """Verify doctor --json checks seats, stale seats, collisions, STOP, and sequences."""
        # Step 1: Seat 3 agents, allocate a sequence, and backdate seat 3 to stale.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "gemini", "--host", "node-c"])[0], 0)
        self.assertEqual(
            self._run_cli(["seq", "next", "migrations", "--width", "4", "--seat", "1"])[0], 0
        )
        self._backdate_seat(3, 130)

        # Step 2: Healthy doctor --json returns 0 with accurate fleet telemetry.
        rc_ok, out_ok = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc_ok, 0)
        report_ok = json.loads(out_ok)
        # Confirm active/stale seat counts, sequence discovery, and clear STOP state.
        self.assertTrue(report_ok["ok"])
        self.assertTrue(report_ok["healthy"])
        self.assertEqual(report_ok["active_seats"], 2)
        self.assertEqual(report_ok["stale_seats"], 1)
        self.assertEqual(report_ok["stale_seat_ids"], [3])
        self.assertEqual(report_ok["sequences"], ["migrations"])
        self.assertFalse(report_ok["stop_active"])

        # Step 3: Inject a split-brain resource collision and activate STOP -> doctor fails (1).
        exp = magi.utc_iso(magi.utc_now() + timedelta(minutes=30))
        now_iso = magi.utc_iso()
        # Simulate two seats reserving the exact same port before an offline sync.
        for seat_num in (1, 2):
            magi.atomic_write_json(
                magi.seat_dir(seat_num) / "resources.json",
                {
                    "seat": seat_num,
                    "resources": [
                        {"key": "port:9000", "reason": "conflict", "reserved_at": now_iso, "expires_at": exp}
                    ],
                },
            )
        # Engage the fleet STOP brake so doctor reports both STOP and collision issues.
        self.assertEqual(self._run_cli(["stop"])[0], 0)

        rc_bad, out_bad = self._run_cli(["doctor", "--json"])
        self.assertEqual(rc_bad, 1)
        report_bad = json.loads(out_bad)
        self.assertFalse(report_bad["healthy"])
        self.assertTrue(report_bad["stop_active"])
        self.assertTrue(any("Resource collision" in issue for issue in report_bad["issues"]))

    # --------------------------------------------------------------------------
    # Atomic Monotonic Sequence Allocator & Concurrency
    # --------------------------------------------------------------------------
    def test_seq_next_peek_list_reserve_and_stale_lock_recovery(self) -> None:
        """Verify seq next/peek/list, --reserve integration, and >30s stale lock recovery."""
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)

        # Step 1: Peek on an unallocated namespace does not mutate disk.
        rc_p0, out_p0 = self._run_cli(["seq", "peek", "migrations", "--width", "4", "--json"])
        self.assertEqual(rc_p0, 0)
        p0 = json.loads(out_p0)
        self.assertFalse(p0["exists"])
        self.assertEqual(p0["next_formatted"], "0001")
        self.assertFalse((magi.COMMS_DIR / "sequences" / "migrations.json").exists())

        # Step 2: Allocate with --start 10 --width 4 --reserve and verify resources.json.
        rc_n1, out_n1 = self._run_cli(
            [
                "seq",
                "next",
                "migrations",
                "--start",
                "10",
                "--width",
                "4",
                "--reserve",
                "--reason",
                "add users table",
                "--seat",
                "1",
                "--json",
            ]
        )
        # Verify returned allocation fields and automatic resource reservation key.
        self.assertEqual(rc_n1, 0)
        n1 = json.loads(out_n1)
        self.assertEqual(n1["value"], 10)
        self.assertEqual(n1["formatted"], "0010")
        self.assertEqual(n1["reserved_key"], "migrations:0010")

        # Confirm the reserved sequence key is visible via resources --json.
        active_res = json.loads(self._run_cli(["resources", "--json"])[1])
        self.assertEqual([r["key"] for r in active_res], ["migrations:0010"])

        # Step 3: Place a stale lockfile (>30s old) and verify seq next recovers cleanly.
        lock_path = magi.COMMS_DIR / "sequences" / ".migrations.lock"
        lock_path.write_text("pid=99999 ts=stale\n", encoding="utf-8")
        stale_ts = time.time() - 60.0
        os.utime(lock_path, (stale_ts, stale_ts))

        # Next allocation inherits width=4, reaps the stale lock, and yields 0011.
        rc_n2, out_n2 = self._run_cli(["seq", "next", "migrations", "--seat", "1", "--json"])
        self.assertEqual(rc_n2, 0)
        n2 = json.loads(out_n2)
        self.assertEqual(n2["formatted"], "0011")
        self.assertFalse(lock_path.exists())

        # Step 4: Verify seq list reports the namespace and next_formatted cleanly.
        rc_lst, out_lst = self._run_cli(["seq", "list", "--json"])
        self.assertEqual(rc_lst, 0)
        listed = json.loads(out_lst)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["namespace"], "migrations")
        self.assertEqual(listed[0]["formatted"], "0011")
        self.assertEqual(listed[0]["next_formatted"], "0012")

    def test_seq_next_eight_threads_concurrent_zero_duplicates(self) -> None:
        """Verify 8 concurrent threads allocating migrations --width 4 yield exact 0001..0008."""
        # Step 1: Seat 8 independent agents so each thread owns its own seat.
        for idx in range(1, 9):
            self.assertEqual(
                self._run_cli(["sit", "--cli", "codex", "--host", f"node-{idx}"])[0], 0
            )

        # Step 2: Launch 8 synchronized worker threads racing on allocate_next_sequence().
        barrier = threading.Barrier(8)
        results: List[str] = []
        errors: List[BaseException] = []
        results_lock = threading.Lock()

        def worker(seat_num: int) -> None:
            """Wait at barrier then allocate one sequence number for seat_num."""
            try:
                barrier.wait(timeout=5.0)
                alloc = magi.allocate_next_sequence(
                    namespace="migrations",
                    seat_num=seat_num,
                    width=4,
                    reason=f"worker-{seat_num}",
                )
                with results_lock:
                    results.append(str(alloc["formatted"]))
            except BaseException as exc:  # pragma: no cover - surfaced in assertion below
                with results_lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(1, 9)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15.0)

        # Step 3: Assert zero exceptions, 8 allocations, and exact set {"0001".."0008"}.
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        expected: Set[str] = {f"{i:04d}" for i in range(1, 9)}
        self.assertEqual(set(results), expected)

    # --------------------------------------------------------------------------
    # check_magi0.py Resource Collisions & --skip-tests Gate
    # --------------------------------------------------------------------------
    def test_check_magi0_resource_collisions_and_skip_tests_cli(self) -> None:
        """Verify check_resource_collisions() catches conflicts and --skip-tests passes."""
        # Step 1: Seat Magi 1 and Magi 2 and verify zero collisions initially.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "node-a"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "node-b"])[0], 0)
        self.assertEqual(check_magi0.check_resource_collisions(), [])

        # Step 2: Inject cross-seat duplicate resource reservation and verify gate catches it.
        exp = magi.utc_iso(magi.utc_now() + timedelta(minutes=30))
        now_iso = magi.utc_iso()
        for seat_num in (1, 2):
            magi.atomic_write_json(
                magi.seat_dir(seat_num) / "resources.json",
                {
                    "seat": seat_num,
                    "resources": [
                        {"key": "db:shared", "reason": "race", "reserved_at": now_iso, "expires_at": exp}
                    ],
                },
            )
        collisions = check_magi0.check_resource_collisions()
        self.assertEqual(len(collisions), 1)
        self.assertIn("db:shared", collisions[0])

        # Step 3: Execute real check_magi0.py --skip-tests against MAGI_0 root.
        proc = subprocess.run(
            [sys.executable, str(MAGI0_ROOT / "check_magi0.py"), "--skip-tests"],
            cwd=MAGI0_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
        self.assertIn("[PASS] Resource Collisions", proc.stdout)
        self.assertNotIn("Unit Tests", proc.stdout)

    # --------------------------------------------------------------------------
    # Per-Machine (--local), Pool Checkout (--any), and Auto-Release Lease
    # --------------------------------------------------------------------------
    def test_local_host_scope_pool_any_and_lease_auto_release(self) -> None:
        """Verify --local per-machine isolation, --any pool checkout, and lease auto-release."""
        # Step 1: Seat Magi 1 & Magi 2 on 'archbox', and Magi 3 on 'macbook-air'.
        self.assertEqual(self._run_cli(["sit", "--cli", "claude", "--host", "archbox"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "codex", "--host", "archbox"])[0], 0)
        self.assertEqual(self._run_cli(["sit", "--cli", "gemini", "--host", "macbook-air"])[0], 0)

        # Step 2: Magi 1 reserves the local DB stack on 'archbox' using --local scoping.
        rc1, out1 = self._run_cli(["reserve", "--local", "db:local", "--seat", "1", "--json"])
        self.assertEqual(rc1, 0)
        self.assertEqual(json.loads(out1)["reserved"][0]["key"], "host:archbox:db:local")

        # Magi 2 on the same host ('archbox') must be refused (one holder per machine).
        rc2, _ = self._run_cli(["reserve", "--local", "db:local", "--seat", "2", "--json"])
        self.assertEqual(rc2, 1)

        # Magi 3 on a different host ('macbook-air') must succeed independently.
        rc3, out3 = self._run_cli(["reserve", "--local", "db:local", "--seat", "3", "--json"])
        self.assertEqual(rc3, 0)
        self.assertEqual(json.loads(out3)["reserved"][0]["key"], "host:macbook-air:db:local")

        # Step 3: Pool checkout (--any) hands Magi 1 the first free simulator on 'archbox'.
        rc_p1, out_p1 = self._run_cli(
            ["reserve", "--local", "--any", "sim:ios-1", "sim:ios-2", "--seat", "1", "--json"]
        )
        self.assertEqual(rc_p1, 0)
        self.assertEqual(json.loads(out_p1)["reserved"][0]["key"], "host:archbox:sim:ios-1")

        # Pool checkout (--any) hands Magi 2 the second simulator without failing on the first.
        rc_p2, out_p2 = self._run_cli(
            ["reserve", "--local", "--any", "sim:ios-1", "sim:ios-2", "--seat", "2", "--json"]
        )
        self.assertEqual(rc_p2, 0)
        self.assertEqual(json.loads(out_p2)["reserved"][0]["key"], "host:archbox:sim:ios-2")

        # Release sim:ios-1 via unreserve --local so lease can acquire it from the pool.
        self.assertEqual(
            self._run_cli(["unreserve", "--local", "--key", "sim:ios-1", "--seat", "1"])[0], 0
        )

        # Step 4: Lease acquires the free pool simulator, exports MAGI_LEASED_RESOURCE,
        # propagates the child's non-zero exit code (7), and always releases the lease.
        probe_out = self.root / "lease_probe.txt"
        # Run a real Python subprocess inside the lease wrapper that records the leased
        # resource env var and exits non-zero to verify finally-block cleanup on failure.
        rc_lease, _ = self._run_cli(
            [
                "lease",
                "--local",
                "--any",
                "--seat",
                "1",
                "sim:ios-1",
                "sim:ios-2",
                "--",
                sys.executable,
                "-c",
                (
                    "import os, pathlib, sys; "
                    f"pathlib.Path({str(probe_out)!r}).write_text(os.environ['MAGI_LEASED_RESOURCE']); "
                    "sys.exit(7)"
                ),
            ]
        )
        # Confirm child exit code propagation and exact leased device env var.
        self.assertEqual(rc_lease, 7)
        self.assertEqual(probe_out.read_text(encoding="utf-8"), "host:archbox:sim:ios-1")

        # Step 5: Verify sim:ios-1 was auto-released while Magi 1's pre-existing db:local survived.
        # Unrelated reservations owned by Magi 1 and Magi 2 must remain intact after lease exit.
        active_keys = {r["key"] for r in magi.collect_active_resources()}
        self.assertNotIn("host:archbox:sim:ios-1", active_keys)
        self.assertIn("host:archbox:db:local", active_keys)
        self.assertIn("host:archbox:sim:ios-2", active_keys)


if __name__ == "__main__":
    unittest.main()
