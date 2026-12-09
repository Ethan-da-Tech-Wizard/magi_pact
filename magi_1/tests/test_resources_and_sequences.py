#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - SHARED NON-FILE RESOURCES & ATOMIC SEQUENCE ALLOCATOR TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_resources_and_sequences.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Deterministic stdlib unittest suite verifying the Shared
#                Non-File Resource Coordinator (reserve/unreserve/resources,
#                collision fail-closed, TTL expiry, invalid key rejection,
#                leave/reap/kick cleanup, doctor & check_magi1 collision gates)
#                and the Atomic Monotonic Sequence Allocator (seq next/peek/list,
#                --width, --start, --reserve, stale-lock recovery, and 8-way
#                real concurrent allocation with zero duplicates).
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial resource coordinator & sequence allocator tests.
# ==============================================================================

"""Unit and concurrency tests for MAGI_1 resources and atomic sequences."""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from typing import List, Set, Tuple

# Add magi_1 root to import path for deterministic unittest discovery.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import check_magi1  # noqa: E402
import herder_gui  # noqa: E402
import magi  # noqa: E402


class TestResourcesAndSequences(unittest.TestCase):
    """End-to-end tests for non-file resource reservations and atomic sequences."""

    def setUp(self) -> None:
        """Create an isolated temporary MAGI_1 room for each test case.

        Rebinds module-level path globals to a fresh TemporaryDirectory so
        tests never touch or pollute real workspace state.
        """
        # Step 1: Allocate a fresh temporary workspace directory.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # Step 2: Snapshot original magi.py and check_magi1.py path bindings.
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
            check_magi1.ROOT_DIR,
        )
        # Step 3: Rebind every MAGI_1 path constant to the isolated temp dir.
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
        check_magi1.ROOT_DIR = self.root
        magi.ensure_layout()

    def tearDown(self) -> None:
        """Restore original module path globals and delete temporary files."""
        # Step 1: Restore all original module-level path constants.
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
            check_magi1.ROOT_DIR,
        ) = self._orig_paths
        # Step 2: Clean up temporary directory tree on disk.
        self.tmp.cleanup()

    def _run_cli(self, argv: List[str]) -> Tuple[int, str]:
        """Run magi.main(argv) while capturing stdout for assertions.

        Args:
            argv: CLI argument list passed to magi.main().

        Returns:
            Tuple[int, str]: (return_code, captured_stdout).
        """
        # Capture stdout in an in-memory buffer for deterministic inspection.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def _sit(self, user: str, cli: str = "codex") -> str:
        """Sit a new seat for user and return its assigned seat_id.

        Args:
            user: Human handle slug.
            cli: AI CLI label.

        Returns:
            str: Assigned seat_id (e.g. 'alice-1').
        """
        # Use --json so seat_id parsing is deterministic across platforms.
        rc, out = self._run_cli(["sit", "--user", user, "--cli", cli, "--json"])
        self.assertEqual(rc, 0)
        return str(json.loads(out)["seat_id"])

    # --------------------------------------------------------------------------
    # Shared Non-File Resource Coordinator Tests
    # --------------------------------------------------------------------------
    def test_reserve_success_and_collision_fail_closed(self) -> None:
        """Verify reserve succeeds without a plan file and fails closed on collision."""
        # Step 1: Sit two distinct seats (alice-1 and bob-1).
        seat_a = self._sit("alice")
        seat_b = self._sit("bob")

        # Step 2: Seat A reserves port:5432 and db:test_users without any plans/ file.
        rc, out = self._run_cli(
            [
                "reserve",
                "Port:5432",
                "db:test_users",
                "--ttl",
                "30",
                "--reason",
                "integration tests",
                "--chunk",
                "auth-db",
                "--seat",
                seat_a,
                "--json",
            ]
        )
        # Verify Seat A's batch reservation succeeded and normalized keys to lowercase.
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual([r["key"] for r in payload["reserved"]], ["port:5432", "db:test_users"])

        # Step 3: Seat B attempts to reserve an overlapping key; must fail closed (rc=1).
        rc_b, out_b = self._run_cli(
            [
                "reserve",
                "port:5432",
                "env:staging",
                "--seat",
                seat_b,
                "--json",
            ]
        )
        # Confirm collision response identifies both the conflicting key and owner seat.
        self.assertEqual(rc_b, 1)
        payload_b = json.loads(out_b)
        self.assertFalse(payload_b["ok"])
        self.assertEqual(payload_b["collisions"][0]["key"], "port:5432")
        self.assertEqual(payload_b["collisions"][0]["owner_seat"], seat_a)

        # Step 4: Verify Seat B did NOT write env:staging when the batch collided.
        res_b = magi.read_json_safe(magi.SEATS_DIR / seat_b / "resources.json")
        self.assertIsNone(res_b)

        # Step 5: Verify Seat A can refresh its own reservation without self-collision.
        rc_refresh, _ = self._run_cli(
            ["reserve", "port:5432", "--ttl", "45", "--seat", seat_a]
        )
        # Self-refresh must succeed cleanly without triggering a false collision.
        self.assertEqual(rc_refresh, 0)

    def test_unreserve_single_and_all(self) -> None:
        """Verify unreserve --key releases one key and --all releases every key."""
        # Step 1: Sit one seat and reserve three distinct non-file resources.
        seat = self._sit("alice")
        rc, _ = self._run_cli(
            ["reserve", "port:5432", "port:6379", "env:staging", "--seat", seat]
        )
        self.assertEqual(rc, 0)

        # Step 2: Release only port:5432 via --key.
        rc, _ = self._run_cli(["unreserve", "--key", "port:5432", "--seat", seat])
        self.assertEqual(rc, 0)
        remaining_keys = {r["key"] for r in magi.collect_active_resources()}
        self.assertEqual(remaining_keys, {"port:6379", "env:staging"})

        # Step 3: Release all remaining reservations via --all.
        rc, _ = self._run_cli(["unreserve", "--all", "--seat", seat])
        self.assertEqual(rc, 0)
        self.assertEqual(magi.collect_active_resources(), [])

    def test_resources_prefix_and_json(self) -> None:
        """Verify resources subcommand filters by --prefix and emits valid JSON."""
        # Step 1: Reserve resources across multiple prefixes from two seats.
        seat_a = self._sit("alice")
        seat_b = self._sit("bob")
        self._run_cli(["reserve", "port:5432", "migration:0042", "--seat", seat_a])
        self._run_cli(["reserve", "port:8080", "db:test_users", "--seat", seat_b])

        # Step 2: Query with --prefix port: --json and verify exact filtered keys.
        rc, out = self._run_cli(["resources", "--prefix", "port:", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual({r["key"] for r in rows}, {"port:5432", "port:8080"})

        # Step 3: Query without --json to verify human-readable output renders cleanly.
        rc_txt, out_txt = self._run_cli(["resources", "--prefix", "migration:"])
        self.assertEqual(rc_txt, 0)
        self.assertIn("migration:0042", out_txt)

    def test_resource_ttl_expiry(self) -> None:
        """Verify expired resource reservations are filtered out without mutating disk."""
        # Step 1: Sit two seats and have Seat A reserve port:5432.
        seat_a = self._sit("alice")
        seat_b = self._sit("bob")
        self._run_cli(["reserve", "port:5432", "--ttl", "10", "--seat", seat_a])

        # Step 2: Backdate expires_at in Seat A's resources.json to simulate TTL expiry.
        res_path = magi.SEATS_DIR / seat_a / "resources.json"
        data = magi.read_json_safe(res_path)
        assert isinstance(data, dict)
        expired_iso = magi.utc_iso(magi.utc_now() - timedelta(minutes=5))
        data["resources"][0]["expires_at"] = expired_iso
        magi.atomic_write_json(res_path, data)

        # Step 3: Verify collect_active_resources() ignores the expired entry.
        self.assertEqual(magi.collect_active_resources(), [])

        # Step 4: Verify Seat B can now reserve port:5432 cleanly.
        rc, _ = self._run_cli(["reserve", "port:5432", "--seat", seat_b])
        self.assertEqual(rc, 0)

    def test_invalid_resource_key_rejection(self) -> None:
        """Verify normalize_resource_key rejects traversal, bad slashes, and control chars."""
        # Step 1: Verify valid representative keys normalize cleanly.
        self.assertEqual(magi.normalize_resource_key("  Port:5432 "), "port:5432")
        self.assertEqual(magi.normalize_resource_key("migration:0042"), "migration:0042")
        self.assertEqual(magi.normalize_resource_key("db:test_users"), "db:test_users")
        self.assertEqual(magi.normalize_resource_key("env:staging"), "env:staging")

        # Step 2: Verify invalid keys fail closed with SystemExit.
        bad_keys = [
            "",               # Empty key must be rejected.
            "   ",            # Whitespace-only key must be rejected.
            "../etc/passwd",  # Path traversal sequence must be rejected.
            "port..5432",     # Embedded double-dot must be rejected.
            "/port:5432",     # Leading slash must be rejected.
            "port:5432/",     # Trailing slash must be rejected.
            "port:5432\x00",  # NUL byte control character must be rejected.
            "port:\n5432",    # Newline control character must be rejected.
            "port:\t5432",    # Tab control character must be rejected.
            "-leading-dash",  # Leading punctuation must be rejected.
            "a" * 65,         # Keys exceeding 64 chars must be rejected.
            "has space",      # Embedded whitespace must be rejected.
        ]
        # Assert every malformed key triggers a fail-closed SystemExit.
        for bad in bad_keys:
            with self.assertRaises(SystemExit, msg=f"Expected rejection for {bad!r}"):
                magi.normalize_resource_key(bad)

    def test_leave_reap_kick_and_herder_clear_resources(self) -> None:
        """Verify leave, reap_idle_seats, kick_handle, and herder_gui clear resources.json."""
        # Step 1: Test cmd_leave clears resources.json.
        seat_leave = self._sit("alice")
        self._run_cli(["reserve", "port:5432", "--seat", seat_leave])
        rc, _ = self._run_cli(["leave", "--seat", seat_leave])
        self.assertEqual(rc, 0)
        self.assertEqual(
            magi.read_json_safe(magi.SEATS_DIR / seat_leave / "resources.json")["resources"],
            [],
        )

        # Step 2: Test reap_idle_seats clears resources.json for stale seats.
        seat_reap = self._sit("bob")
        self._run_cli(["reserve", "port:5433", "--seat", seat_reap])
        pres_path = magi.SEATS_DIR / seat_reap / "presence.json"
        pres = magi.read_json_safe(pres_path)
        assert isinstance(pres, dict)
        pres["last_seen"] = magi.utc_iso(magi.utc_now() - timedelta(minutes=180))
        magi.atomic_write_json(pres_path, pres)
        reaped = magi.reap_idle_seats(timeout_minutes=120)
        self.assertIn(seat_reap, reaped)
        self.assertEqual(
            magi.read_json_safe(magi.SEATS_DIR / seat_reap / "resources.json")["resources"],
            [],
        )

        # Step 3: Test kick_handle clears resources.json.
        seat_kick = self._sit("carol")
        self._run_cli(["reserve", "port:5434", "--seat", seat_kick])
        kicked = magi.kick_handle("carol", block_after=False)
        self.assertIn(seat_kick, kicked)
        self.assertEqual(
            magi.read_json_safe(magi.SEATS_DIR / seat_kick / "resources.json")["resources"],
            [],
        )

        # Step 4: Test herder_gui.kick_seat clears resources.json.
        seat_gui = self._sit("dave")
        self._run_cli(["reserve", "port:5435", "--seat", seat_gui])
        herder_gui.kick_seat(seat_gui, reason="test_gui_kick", block=False)
        self.assertEqual(
            magi.read_json_safe(magi.SEATS_DIR / seat_gui / "resources.json")["resources"],
            [],
        )

    def test_doctor_and_check_magi1_detect_resource_collisions(self) -> None:
        """Verify doctor and check_magi1 detect split-brain cross-seat resource collisions."""
        # Step 1: Sit two active seats and simulate an offline split-brain collision on port:5432.
        seat_a = self._sit("alice")
        seat_b = self._sit("bob")
        expires = magi.utc_iso(magi.utc_now() + timedelta(minutes=30))
        entry = {
            "key": "port:5432",
            "reason": "split-brain",
            "chunk": "",
            "reserved_at": magi.utc_iso(),
            "expires_at": expires,
        }
        magi.atomic_write_json(
            magi.SEATS_DIR / seat_a / "resources.json",
            {"seat_id": seat_a, "resources": [entry]},
        )
        magi.atomic_write_json(
            magi.SEATS_DIR / seat_b / "resources.json",
            {"seat_id": seat_b, "resources": [entry]},
        )

        # Step 2: Verify magi.py doctor fails with exit code 1 and reports Resource collision.
        rc, out = self._run_cli(["doctor", "--json"])
        # Doctor JSON payload must flag unhealthy state and count both active resources.
        self.assertEqual(rc, 1)
        doc = json.loads(out)
        self.assertFalse(doc["healthy"])
        self.assertEqual(doc["active_resources"], 2)
        self.assertTrue(any("Resource collision" in issue for issue in doc["issues"]))

        # Step 3: Verify check_magi1.check_resource_collisions() reports the same collision.
        gate_issues = check_magi1.check_resource_collisions()
        # Static gate must return exactly one collision entry naming port:5432.
        self.assertEqual(len(gate_issues), 1)
        self.assertIn("port:5432", gate_issues[0])

    # --------------------------------------------------------------------------
    # Atomic Monotonic Sequence Allocator Tests
    # --------------------------------------------------------------------------
    def test_seq_next_peek_list_and_reserve(self) -> None:
        """Verify seq next (--width, --start, --reserve, --json), seq peek, and seq list."""
        # Step 1: Sit a seat and peek an uninitialized sequence namespace.
        seat = self._sit("alice")
        rc, out = self._run_cli(["seq", "peek", "migrations", "--width", "4", "--json"])
        self.assertEqual(rc, 0)
        peek0 = json.loads(out)
        self.assertFalse(peek0["exists"])
        self.assertEqual(peek0["value"], 0)
        self.assertEqual(peek0["next_formatted"], "0001")

        # Step 2: Allocate first migration with --width 4 and --reserve.
        rc, out = self._run_cli(
            [
                "seq",
                "next",
                "migrations",
                "--width",
                "4",
                "--reserve",
                "--reason",
                "add users table",
                "--seat",
                seat,
                "--json",
            ]
        )
        # Verify zero-padded formatting and automatic resource reservation key.
        self.assertEqual(rc, 0)
        alloc1 = json.loads(out)
        self.assertEqual(alloc1["value"], 1)
        self.assertEqual(alloc1["formatted"], "0001")
        self.assertEqual(alloc1["reserved_key"], "migrations:0001")

        # Step 3: Confirm 'migrations:0001' was recorded in this seat's resources.json.
        active_keys = {r["key"] for r in magi.collect_active_resources()}
        self.assertIn("migrations:0001", active_keys)

        # Step 4: Allocate second sequence with --start 100 and verify monotonic jump.
        rc, out = self._run_cli(
            ["seq", "next", "schema-id", "--start", "100", "--seat", seat, "--json"]
        )
        # First allocation on schema-id must honor --start 100.
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["value"], 100)

        # Step 5: Verify --start below current value never moves backwards.
        rc, out = self._run_cli(
            ["seq", "next", "schema-id", "--start", "50", "--seat", seat, "--json"]
        )
        # Monotonicity guarantees 101 even when caller passes --start 50.
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["value"], 101)

        # Step 6: Verify seq peek reports current=0001, next=0002 without mutating.
        rc, out = self._run_cli(["seq", "peek", "migrations", "--json"])
        # Peek must preserve stored width=4 and never increment the counter.
        self.assertEqual(rc, 0)
        peek1 = json.loads(out)
        self.assertTrue(peek1["exists"])
        self.assertEqual(peek1["formatted"], "0001")
        self.assertEqual(peek1["next_formatted"], "0002")

        # Step 7: Verify seq list returns both namespaces in sorted order.
        rc, out = self._run_cli(["seq", "list", "--json"])
        # Listing must exclude dotfiles/locks and sort alphabetically by namespace.
        self.assertEqual(rc, 0)
        listed = json.loads(out)
        self.assertEqual([item["namespace"] for item in listed], ["migrations", "schema-id"])

    def test_seq_stale_lock_recovery(self) -> None:
        """Verify stale sequence lockfiles older than 30s are automatically reaped."""
        # Step 1: Sit a seat and plant a stale lockfile with mtime 60s in the past.
        seat = self._sit("alice")
        seq_dir = magi._sequences_dir()
        seq_dir.mkdir(parents=True, exist_ok=True)
        stale_lock = seq_dir / ".migrations.lock"
        stale_lock.write_text("stale\n", encoding="utf-8")
        old_mtime = time.time() - 60.0
        os.utime(stale_lock, (old_mtime, old_mtime))

        # Step 2: Allocate next sequence; stale lock must be reaped and cleaned up.
        alloc = magi.allocate_next_sequence("migrations", seat_id=seat, width=4)
        self.assertEqual(alloc["formatted"], "0001")
        self.assertFalse(stale_lock.exists())

    def test_seq_next_concurrent_8_threads_zero_duplicates(self) -> None:
        """Verify 8 concurrent threads allocating migrations yield exact set 0001..0008."""
        # Step 1: Sit a seat and prepare a barrier so all 8 threads contend simultaneously.
        seat = self._sit("alice")
        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def _worker(idx: int) -> str:
            """Wait on barrier then atomically allocate the next migration number."""
            barrier.wait(timeout=5.0)
            res = magi.allocate_next_sequence(
                "migrations",
                seat_id=f"{seat}",
                width=4,
                reason=f"worker-{idx}",
            )
            return str(res["formatted"])

        # Step 2: Launch 8 threads in parallel and collect all allocated values.
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(_worker, idx) for idx in range(worker_count)]
            results = [fut.result(timeout=10.0) for fut in futures]

        # Step 3: Assert exact set {'0001', ..., '0008'} with zero duplicates or gaps.
        expected: Set[str] = {f"{n:04d}" for n in range(1, worker_count + 1)}
        self.assertEqual(len(results), worker_count)
        self.assertEqual(set(results), expected)

        # Step 4: Confirm persisted sequence file records value=8 and 8 audit entries.
        seq_data = magi.read_json_safe(magi._sequences_dir() / "migrations.json")
        assert isinstance(seq_data, dict)
        self.assertEqual(seq_data["value"], 8)
        self.assertEqual(len(seq_data["allocations"]), 8)

    def test_local_host_scope_pool_any_and_lease_auto_release(self) -> None:
        """Verify --local per-machine isolation, --any pool checkout, and lease auto-release."""
        # Step 1: Seat two homies on 'archbox' and one homie on 'macbook-air'.
        rc1, out1 = self._run_cli(["sit", "--user", "alice", "--cli", "claude", "--host", "archbox", "--json"])
        self.assertEqual(rc1, 0)
        seat_a = json.loads(out1)["seat_id"]

        # Seat second worker on the exact same machine to verify per-machine contention.
        rc2, out2 = self._run_cli(["sit", "--user", "bob", "--cli", "codex", "--host", "archbox", "--json"])
        self.assertEqual(rc2, 0)
        seat_b = json.loads(out2)["seat_id"]

        # Seat third worker on a separate machine to verify cross-host isolation.
        rc3, out3 = self._run_cli(["sit", "--user", "carol", "--cli", "gemini", "--host", "macbook-air", "--json"])
        self.assertEqual(rc3, 0)
        seat_c = json.loads(out3)["seat_id"]

        # Step 2: Seat A reserves the local DB stack on 'archbox' using --local scoping.
        rc_r1, out_r1 = self._run_cli(["reserve", "--local", "db:local", "--seat", seat_a, "--json"])
        self.assertEqual(rc_r1, 0)
        self.assertEqual(json.loads(out_r1)["reserved"][0]["key"], "host:archbox:db:local")

        # Seat B on the same host ('archbox') must be refused (one holder per machine).
        rc_r2, _ = self._run_cli(["reserve", "--local", "db:local", "--seat", seat_b, "--json"])
        self.assertEqual(rc_r2, 1)

        # Seat C on 'macbook-air' must acquire its own local DB stack independently.
        rc_r3, out_r3 = self._run_cli(["reserve", "--local", "db:local", "--seat", seat_c, "--json"])
        self.assertEqual(rc_r3, 0)
        self.assertEqual(json.loads(out_r3)["reserved"][0]["key"], "host:macbook-air:db:local")

        # Step 3: Pool checkout (--any) assigns distinct booted emulators to Seat A and Seat B.
        rc_p1, out_p1 = self._run_cli(
            ["reserve", "--local", "--any", "emu:pixel-1", "emu:pixel-2", "--seat", seat_a, "--json"]
        )
        self.assertEqual(rc_p1, 0)
        self.assertEqual(json.loads(out_p1)["reserved"][0]["key"], "host:archbox:emu:pixel-1")

        # Seat B receives the second booted emulator from the pool automatically.
        rc_p2, out_p2 = self._run_cli(
            ["reserve", "--local", "--any", "emu:pixel-1", "emu:pixel-2", "--seat", seat_b, "--json"]
        )
        self.assertEqual(rc_p2, 0)
        self.assertEqual(json.loads(out_p2)["reserved"][0]["key"], "host:archbox:emu:pixel-2")

        # Release emu:pixel-1 via unreserve --local so lease can acquire it from the pool.
        self.assertEqual(
            self._run_cli(["unreserve", "--local", "--key", "emu:pixel-1", "--seat", seat_a])[0], 0
        )

        # Step 4: Lease acquires the free pool emulator, exports MAGI_LEASED_RESOURCE,
        # propagates the child's non-zero exit code (9), and always releases the lease.
        probe_out = self.root / "lease_probe.txt"
        rc_lease, _ = self._run_cli(
            [
                "lease",
                "--local",
                "--any",
                "--seat",
                seat_a,
                "emu:pixel-1",
                "emu:pixel-2",
                "--",
                sys.executable,
                "-c",
                (
                    "import os, pathlib, sys; "
                    f"pathlib.Path({str(probe_out)!r}).write_text(os.environ['MAGI_LEASED_RESOURCE']); "
                    "sys.exit(9)"
                ),
            ]
        )
        # Confirm child exit code propagation and exact leased device env var.
        self.assertEqual(rc_lease, 9)
        self.assertEqual(probe_out.read_text(encoding="utf-8"), "host:archbox:emu:pixel-1")

        # Step 5: Verify emu:pixel-1 was auto-released while Seat A's db:local survived.
        active_keys = {r["key"] for r in magi.collect_active_resources()}
        self.assertNotIn("host:archbox:emu:pixel-1", active_keys)
        self.assertIn("host:archbox:db:local", active_keys)
        self.assertIn("host:archbox:emu:pixel-2", active_keys)


if __name__ == "__main__":
    unittest.main()
