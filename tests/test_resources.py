"""Unit and integration tests for the zero-dependency Resource & Sequence Coordinator."""

from __future__ import annotations

import json
import multiprocessing
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import List, Tuple

from pact.herder import PactHerder
from pact.protocol import (
    KIND_RESOURCE_LEASE,
    KIND_RESOURCE_RELEASE,
    KIND_SEQUENCE_ALLOC,
    VALID_KINDS,
)
from pact.resources import ResourceCoordinator, resolve_git_common_dir


def _worker_next_seq(args: Tuple[str, str, int]) -> List[int]:
    """Multiprocessing worker allocating `count` sequence numbers concurrently."""
    state_path_str, holder, count = args
    coord = ResourceCoordinator(state_path=Path(state_path_str))
    allocated: List[int] = []
    for _ in range(count):
        res = coord.next_seq(namespace="migration", holder=holder, width=4)
        allocated.append(res["value"])
    return allocated


def _git(cwd: Path, *args: str) -> str:
    """Run git in a temporary test repository and assert exit code 0."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr}"
        )
    return proc.stdout.strip()


class TestResourceCoordinator(unittest.TestCase):
    """Tests for sequence allocation, logical leases, TTL expiry, and CLI."""

    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="magi_res_test_"))
        self.state_path = self.tmp_dir / "resources.json"
        self.coord = ResourceCoordinator(state_path=self.state_path, repo_root=self.tmp_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_concurrent_multiprocessing_next_seq_zero_duplicates(self) -> None:
        """Parallel processes calling next_seq produce zero duplicates and a contiguous range."""
        workers = 6
        per_worker = 10
        tasks = [(str(self.state_path), f"worker-{i}", per_worker) for i in range(workers)]

        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(processes=workers) as pool:
            results = pool.map(_worker_next_seq, tasks)

        all_values = [v for batch in results for v in batch]
        expected_total = workers * per_worker
        self.assertEqual(len(all_values), expected_total)
        self.assertEqual(len(set(all_values)), expected_total)
        self.assertEqual(sorted(all_values), list(range(1, expected_total + 1)))

    def test_seed_dir_monotonic_seeding(self) -> None:
        """next_seq scans seed_dir so allocated IDs always exceed max_on_disk."""
        mig_dir = self.tmp_dir / "migrations"
        mig_dir.mkdir()
        (mig_dir / "0001_init.sql").write_text("-- init\n", encoding="utf-8")
        (mig_dir / "0005_add_users.sql").write_text("-- users\n", encoding="utf-8")
        (mig_dir / "README.md").write_text("docs\n", encoding="utf-8")

        r1 = self.coord.next_seq(
            namespace="migration",
            holder="seat-01",
            width=4,
            seed_dir=mig_dir,
            intent="add sessions",
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["value"], 6)
        self.assertEqual(r1["formatted"], "0006")
        self.assertEqual(r1["next"], 7)

        # Even if a higher file appears on disk later, next_seq advances past it.
        (mig_dir / "0010_manual_hotfix.sql").write_text("-- hotfix\n", encoding="utf-8")
        r2 = self.coord.next_seq(
            namespace="migration",
            holder="seat-02",
            width=4,
            seed_dir=mig_dir,
        )
        self.assertEqual(r2["value"], 11)
        self.assertEqual(r2["formatted"], "0011")

        # Prefixed sequences (e.g. Flyway V0003__foo.sql) are also seeded accurately.
        flyway_dir = self.tmp_dir / "flyway"
        flyway_dir.mkdir()
        (flyway_dir / "V0003__billing.sql").write_text("-- billing\n", encoding="utf-8")
        r3 = self.coord.next_seq(
            namespace="flyway",
            holder="seat-03",
            width=4,
            prefix="V",
            seed_dir=flyway_dir,
        )
        self.assertEqual(r3["value"], 4)
        self.assertEqual(r3["formatted"], "V0004")

    def test_port_auto_allocation_and_socket_probe(self) -> None:
        """port:auto picks the lowest unleased, unbound loopback port in port_range."""
        # Bind a real TCP socket on an ephemeral loopback port to simulate a busy server.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy_sock:
            busy_sock.bind(("127.0.0.1", 0))
            busy_sock.listen(1)
            busy_port = busy_sock.getsockname()[1]

            # Choose a tight range starting at busy_port (clamped safely below 65535).
            end_port = min(65535, busy_port + 20)
            r1 = self.coord.reserve(
                resource="port:auto",
                holder="seat-01",
                intent="dev server 1",
                port_range=(busy_port, end_port),
                check_socket=True,
            )
            self.assertTrue(r1["ok"])
            self.assertNotEqual(r1["port"], busy_port)
            self.assertGreater(r1["port"], busy_port)
            self.assertEqual(r1["resource"], f"port:{r1['port']}")

            # Second port:auto must skip both busy_port and the already leased port.
            r2 = self.coord.reserve(
                resource="port:auto",
                holder="seat-02",
                intent="dev server 2",
                port_range=(busy_port, end_port),
                check_socket=True,
            )
            self.assertTrue(r2["ok"])
            self.assertNotIn(r2["port"], {busy_port, r1["port"]})

    def test_reserve_contention_idempotent_refresh_ttl_expiry_and_release(self) -> None:
        """Verify contention refusal, idempotent refresh, TTL expiry, and lease release."""
        # 1. Acquire lease.
        r1 = self.coord.reserve(
            resource="db:test_pg",
            holder="seat-01",
            ttl=60,
            intent="integration tests",
        )
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["refreshed"])

        # 2. Idempotent refresh by the same holder succeeds.
        r_refresh = self.coord.reserve(
            resource="db:test_pg",
            holder="seat-01",
            ttl=120,
            intent="extended tests",
        )
        self.assertTrue(r_refresh["ok"])
        self.assertTrue(r_refresh["refreshed"])
        self.assertEqual(r_refresh["intent"], "extended tests")

        # 3. Contention by another holder is refused with owner/worktree/expires_in.
        r_conflict = self.coord.reserve(
            resource="db:test_pg",
            holder="seat-02",
            ttl=60,
            intent="competing suite",
        )
        self.assertFalse(r_conflict["ok"])
        self.assertEqual(r_conflict["error"], "RESOURCE_HELD")
        self.assertEqual(r_conflict["holder"], "seat-01")
        self.assertIn("worktree", r_conflict)
        self.assertGreater(r_conflict["expires_in"], 0)

        # 4. Non-owner release fails with NOT_OWNER.
        rel_denied = self.coord.release(resource="db:test_pg", holder="seat-02")
        self.assertFalse(rel_denied["ok"])
        self.assertEqual(rel_denied["error"], "NOT_OWNER")

        # 5. Owner release succeeds; another holder can now reserve.
        rel_ok = self.coord.release(resource="db:test_pg", holder="seat-01")
        self.assertTrue(rel_ok["ok"])
        self.assertEqual(rel_ok["released"], ["db:test_pg"])

        # 6. TTL expiry: reserve with very short TTL, wait briefly, confirm expiry.
        r_short = self.coord.reserve(
            resource="schema:prisma",
            holder="seat-02",
            ttl=0.05,
            intent="short lease",
        )
        self.assertTrue(r_short["ok"])
        time.sleep(0.08)

        state = self.coord.list_state()
        self.assertNotIn("schema:prisma", state["leases"])

        r_takeover = self.coord.reserve(
            resource="schema:prisma",
            holder="seat-03",
            ttl=60,
            intent="takeover after expiry",
        )
        self.assertTrue(r_takeover["ok"])
        self.assertEqual(r_takeover["holder"], "seat-03")

        # 7. release_all releases only caller's leases.
        self.coord.reserve(resource="env:staging", holder="seat-03", ttl=60)
        self.coord.reserve(resource="custom:redis", holder="seat-04", ttl=60)
        rel_all = self.coord.release(holder="seat-03", release_all=True)
        self.assertTrue(rel_all["ok"])
        self.assertEqual(set(rel_all["released"]), {"schema:prisma", "env:staging"})
        remaining = self.coord.list_state()["leases"]
        self.assertIn("custom:redis", remaining)
        self.assertNotIn("schema:prisma", remaining)

    def test_herder_and_protocol_integration(self) -> None:
        """PactHerder exposes resource & sequence helpers and logs valid envelopes."""
        self.assertIn(KIND_RESOURCE_LEASE, VALID_KINDS)
        self.assertIn(KIND_RESOURCE_RELEASE, VALID_KINDS)
        self.assertIn(KIND_SEQUENCE_ALLOC, VALID_KINDS)

        ws = self.tmp_dir / "mesh_ws"
        herder = PactHerder(ws)
        herder.initialize_workspace(host_occupant="Host", host_agent="Magi")

        seq = herder.next_seq(seat_id=1, namespace="adr", width=4, intent="new RFC")
        self.assertEqual(seq["formatted"], "0001")

        rsv = herder.reserve_resource(
            seat_id=1,
            resource="port:auto",
            port_range=(45000, 45100),
            check_socket=False,
            intent="preview",
        )
        self.assertTrue(rsv["ok"])
        self.assertEqual(rsv["resource"], "port:45000")

        listed = herder.list_resources()
        self.assertEqual(listed["active_lease_count"], 1)
        self.assertEqual(listed["sequence_count"], 1)

        rel = herder.release_resource(seat_id=1, resource="port:45000")
        self.assertTrue(rel["ok"])

        msgs = herder.get_messages(limit=20)
        kinds = [m["kind"] for m in msgs]
        self.assertIn(KIND_SEQUENCE_ALLOC, kinds)
        self.assertIn(KIND_RESOURCE_LEASE, kinds)
        self.assertIn(KIND_RESOURCE_RELEASE, kinds)

    def test_standalone_cli_json_workflow(self) -> None:
        """python3 -m pact.resources CLI supports next-seq, reserve, list, release --json."""
        base_cmd = [sys.executable, "-m", "pact.resources", "--state", str(self.state_path), "--json"]

        p_seq = subprocess.run(
            [*base_cmd, "next-seq", "migration", "--holder", "cli-1"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_seq.returncode, 0, p_seq.stderr)
        self.assertEqual(json.loads(p_seq.stdout)["formatted"], "0001")
        self.assertTrue(self.state_path.exists())

        p_rsv = subprocess.run(
            [*base_cmd, "reserve", "port:auto", "--holder", "cli-1", "--port-range", "46000-46010", "--no-check-socket"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_rsv.returncode, 0, p_rsv.stderr)
        rsv_data = json.loads(p_rsv.stdout)
        self.assertEqual(rsv_data["resource"], "port:46000")

        p_list = subprocess.run(
            [*base_cmd, "list"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_list.returncode, 0, p_list.stderr)
        list_data = json.loads(p_list.stdout)
        self.assertIn("port:46000", list_data["leases"])

        p_rel = subprocess.run(
            [*base_cmd, "release", "port:46000", "--holder", "cli-1"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_rel.returncode, 0, p_rel.stderr)
        self.assertTrue(json.loads(p_rel.stdout)["ok"])


class TestCrossWorktreeConflictDetection(unittest.TestCase):
    """Real temp-git-repo tests for shared git-common-dir state and check_conflicts."""

    def setUp(self) -> None:
        self.base_tmp = Path(tempfile.mkdtemp(prefix="magi_wt_test_"))
        self.main_repo = self.base_tmp / "repo"
        self.main_repo.mkdir()

        _git(self.main_repo, "init", "-b", "main")
        _git(self.main_repo, "config", "user.email", "test@example.com")
        _git(self.main_repo, "config", "user.name", "Magi Tester")

        # Initial commit with an existing migration 0001 and a package-lock.json.
        (self.main_repo / "migrations").mkdir()
        (self.main_repo / "migrations" / "0001_init.sql").write_text("CREATE TABLE init (id INT);\n", encoding="utf-8")
        (self.main_repo / "docs" / "adr").mkdir(parents=True)
        (self.main_repo / "docs" / "adr" / "0001-initial.md").write_text("# ADR 1\n", encoding="utf-8")
        (self.main_repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")

        _git(self.main_repo, "add", ".")
        _git(self.main_repo, "commit", "-m", "initial commit")

        # Create two sibling worktrees on distinct branches.
        self.wt1 = self.base_tmp / "wt-agent1"
        self.wt2 = self.base_tmp / "wt-agent2"
        _git(self.main_repo, "worktree", "add", str(self.wt1), "-b", "feat/agent-1")
        _git(self.main_repo, "worktree", "add", str(self.wt2), "-b", "feat/agent-2")

    def tearDown(self) -> None:
        shutil.rmtree(self.base_tmp, ignore_errors=True)

    def test_default_state_path_shared_across_worktrees(self) -> None:
        """Both sibling worktrees resolve to the exact same <git-common-dir>/magi_resources.json."""
        common_1 = resolve_git_common_dir(self.wt1)
        common_2 = resolve_git_common_dir(self.wt2)
        self.assertIsNotNone(common_1)
        self.assertEqual(common_1, common_2)

        coord_1 = ResourceCoordinator(repo_root=self.wt1)
        coord_2 = ResourceCoordinator(repo_root=self.wt2)
        self.assertEqual(coord_1.state_path, coord_2.state_path)

        a1 = coord_1.next_seq("migration", holder="agent-1", seed_dir=self.wt1 / "migrations")
        a2 = coord_2.next_seq("migration", holder="agent-2", seed_dir=self.wt2 / "migrations")
        self.assertEqual(a1["formatted"], "0002")
        self.assertEqual(a2["formatted"], "0003")

    def test_detects_duplicate_migration_prefix_and_unreserved_lockfile(self) -> None:
        """check_conflicts detects duplicate migration prefixes across worktrees and unreserved lockfiles."""
        coord = ResourceCoordinator(repo_root=self.main_repo)

        # Clean state initially.
        clean = coord.check_conflicts(
            base="main",
            migration_dir="migrations",
            adr_dir="docs/adr",
            repo_root=self.main_repo,
        )
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["conflicts"], [])
        self.assertEqual(len(clean["checked_worktrees"]), 3)

        # Both worktrees independently create migration 0002_*.sql with different filenames!
        (self.wt1 / "migrations" / "0002_add_auth.sql").write_text("CREATE TABLE auth (id INT);\n", encoding="utf-8")
        _git(self.wt1, "add", "migrations/0002_add_auth.sql")
        _git(self.wt1, "commit", "-m", "agent1 migration 0002")

        (self.wt2 / "migrations" / "0002_add_billing.sql").write_text("CREATE TABLE billing (id INT);\n", encoding="utf-8")
        _git(self.wt2, "add", "migrations/0002_add_billing.sql")
        _git(self.wt2, "commit", "-m", "agent2 migration 0002")

        # Agent 2 also edits package-lock.json without reserving lockfile:package-lock.json.
        (self.wt2 / "package-lock.json").write_text('{"lockfileVersion": 3, "edited": true}\n', encoding="utf-8")

        report = coord.check_conflicts(
            base="main",
            migration_dir="migrations",
            adr_dir="docs/adr",
            repo_root=self.main_repo,
        )
        self.assertFalse(report["ok"])

        kinds = [c["kind"] for c in report["conflicts"]]
        self.assertIn("duplicate_migration_prefix", kinds)
        self.assertIn("unreserved_shared_file", kinds)

        mig_conflict = next(c for c in report["conflicts"] if c["kind"] == "duplicate_migration_prefix")
        self.assertEqual(mig_conflict["number"], 2)
        self.assertEqual(mig_conflict["prefix"], "0002")
        colliding_files = {e["file"] for e in mig_conflict["entries"]}
        self.assertEqual(
            colliding_files,
            {"migrations/0002_add_auth.sql", "migrations/0002_add_billing.sql"},
        )

        # Reserving lockfile:package-lock.json clears the unreserved_shared_file conflict.
        rsv = coord.reserve("lockfile:package-lock.json", holder="agent-2", intent="deps update")
        self.assertTrue(rsv["ok"])

        report_after = coord.check_conflicts(
            base="main",
            migration_dir="migrations",
            adr_dir="docs/adr",
            repo_root=self.main_repo,
        )
        kinds_after = [c["kind"] for c in report_after["conflicts"]]
        self.assertNotIn("unreserved_shared_file", kinds_after)
        self.assertIn("duplicate_migration_prefix", kinds_after)


if __name__ == "__main__":
    unittest.main()
