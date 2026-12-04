#!/usr/bin/env python3
# ==============================================================================
# MAGI PACT - UNIT TESTS FOR STANDALONE EDITION PACKAGER
# ==============================================================================
# PROGRAM:       tests/test_package_editions.py
# PROGRAMMER:    Ethan-da-Tech-Wizard
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Verify scripts/package_editions.py packages standalone MAGI_1
#                and MAGI_0 archives cleanly into temporary directories,
#                bundles top-level legal/governance files, excludes secrets,
#                caches, runtime seats, and symlinks, and emits exact SHA-256
#                checksums in SHA256SUMS.txt without leaving repo artifacts.
# ==============================================================================

"""Unit tests for ``scripts/package_editions.py``.

Why these tests exist
---------------------
Release packaging is a security-sensitive boundary: a single missed exclusion
could ship private `.magi_local` tokens, live seat telemetry, or symlinked
host files in public downloads. Every test writes strictly inside
``tempfile.TemporaryDirectory`` so running the suite never dirties the repo.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Set

# Resolve the repository root relative to this test file so tests work
# regardless of the caller's working directory.
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import package_editions  # noqa: E402


def _read_archive_members(archive_path: Path) -> Set[str]:
    """Return the set of normalized member paths stored in a tar.gz or zip.

    Args:
        archive_path: Path to a ``.tar.gz`` or ``.zip`` archive.

    Returns:
        Set[str]: All member paths inside the archive using POSIX slashes.
    """
    if archive_path.name.endswith(".tar.gz"):
        with tarfile.open(archive_path, mode="r:gz") as tf:
            return {member.name for member in tf.getmembers()}
    if archive_path.name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            return set(zf.namelist())
    raise AssertionError(f"Unsupported archive format: {archive_path}")


def _sha256_file(path: Path) -> str:
    """Compute the independent SHA-256 hex digest of an archive for checks.

    Args:
        path: File path to hash.

    Returns:
        str: Lowercase 64-character SHA-256 hex digest.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestPackageEditions(unittest.TestCase):
    """End-to-end and hygiene tests for standalone MAGI release packaging.

    Each test operates on an isolated ``TemporaryDirectory`` so the repository
    working tree stays completely untouched and free of stray ``dist/`` output.
    """

    def test_package_real_editions_archives_and_checksums(self) -> None:
        """Package real magi_1 and magi_0 and verify contents + SHA256SUMS.txt.

        Why this test exists:
            Validates the real repository layout end-to-end through the CLI
            entrypoint, confirming both Unix (.tar.gz) and Windows (.zip)
            archives are generated with legal files and matching checksums.
        """
        version = "v2.0.0"
        # Core runtime entrypoints and legal documents every standalone bundle
        # must include so users can run and redistribute the pack safely.
        required_files = (
            "magi.py",
            "herder_gui.py",
            "README.md",
            "LICENSE",
            "SECURITY.md",
        )
        # All four archives (two editions x two formats) expected per release.
        expected_archives = (
            f"magi_0-{version}.tar.gz",
            f"magi_0-{version}.zip",
            f"magi_1-{version}.tar.gz",
            f"magi_1-{version}.zip",
        )

        # Isolate all build outputs inside a TemporaryDirectory so the repo
        # remains 100% clean after the test finishes.
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "dist"
            exit_code = package_editions.main(
                [
                    "--version",
                    version,
                    "--out-dir",
                    str(out_dir),
                    "--repo-root",
                    str(REPO_ROOT),
                ]
            )
            self.assertEqual(exit_code, 0)

            # Confirm all 4 archives and SHA256SUMS.txt were produced.
            for name in expected_archives:
                self.assertTrue(
                    (out_dir / name).is_file(),
                    f"Missing expected archive: {name}",
                )
            manifest_path = out_dir / "SHA256SUMS.txt"
            self.assertTrue(manifest_path.is_file())

            # Inspect every archive to verify its root folder, required files,
            # and absence of forbidden local secrets or caches.
            for edition in ("magi_0", "magi_1"):
                root_prefix = f"{edition}-{version}"
                for ext in (".tar.gz", ".zip"):
                    archive_path = out_dir / f"{root_prefix}{ext}"
                    members = _read_archive_members(archive_path)
                    self.assertTrue(members, f"Archive is empty: {archive_path}")

                    # Every member must live cleanly inside <edition>-<version>/.
                    for member in members:
                        self.assertTrue(
                            member.startswith(f"{root_prefix}/"),
                            f"Unexpected root path {member!r} in {archive_path.name}",
                        )
                        self.assertNotIn(".magi_local", member)
                        self.assertNotIn("__pycache__", member)
                        self.assertFalse(member.endswith(".pyc"))

                    # Every standalone bundle must carry core scripts and legal docs.
                    for req in required_files:
                        expected_member = f"{root_prefix}/{req}"
                        self.assertIn(
                            expected_member,
                            members,
                            f"{expected_member} missing from {archive_path.name}",
                        )

            # Verify SHA256SUMS.txt has exactly the 4 archives in sorted order
            # and every recorded digest matches the actual file on disk.
            raw_lines = [
                line
                for line in manifest_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(raw_lines), 4)

            recorded_names = []
            for line in raw_lines:
                # Standard sha256sum format uses two spaces between hash and name.
                parts = line.split("  ")
                self.assertEqual(len(parts), 2, f"Malformed SHA256SUMS line: {line!r}")
                recorded_hash, filename = parts
                recorded_names.append(filename)
                actual_hash = _sha256_file(out_dir / filename)
                self.assertEqual(
                    recorded_hash,
                    actual_hash,
                    f"SHA-256 mismatch for {filename}",
                )

            self.assertEqual(recorded_names, sorted(expected_archives))

    def test_fail_closed_exclusions_and_symlink_rejection(self) -> None:
        """Verify secrets, caches, runtime seats, conflicts, and symlinks are skipped.

        Why this test exists:
            Plants synthetic secrets, bytecode caches, Syncthing conflict files,
            active seat telemetry, and an out-of-tree symlink inside a temporary
            repo to prove fail-closed hygiene blocks every sensitive artifact.
        """
        version = "v2.0.0-test"

        # Build a synthetic minimal repository inside TemporaryDirectory so we
        # can plant secrets, bytecode caches, runtime seats, and symlinks safely.
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "repo"
            out_dir = Path(tmpdir) / "dist"
            # Place a sentinel file outside the repo to verify symlink targets
            # are never dereferenced or copied into release archives.
            outside_secret = Path(tmpdir) / "outside_host_secret.txt"
            outside_secret.write_text("DO_NOT_LEAK", encoding="utf-8")

            # Create top-level legal/governance files required for standalone packs.
            for legal in (
                "LICENSE",
                "LICENSE-MIT",
                "LICENSE-APACHE",
                "SECURITY.md",
                "CODE_OF_CONDUCT.md",
            ):
                legal_file = root / legal
                legal_file.parent.mkdir(parents=True, exist_ok=True)
                legal_file.write_text(f"Legal text for {legal}\n", encoding="utf-8")

            # Populate both editions with legitimate files plus forbidden artifacts.
            for edition in ("magi_0", "magi_1"):
                ed_dir = root / edition
                ed_dir.mkdir(parents=True, exist_ok=True)

                # Legitimate standalone files that MUST be packaged.
                (ed_dir / "magi.py").write_text("print('ok')\n", encoding="utf-8")
                (ed_dir / "herder_gui.py").write_text("print('gui')\n", encoding="utf-8")
                (ed_dir / "README.md").write_text("# Edition\n", encoding="utf-8")

                # Forbidden local secret inside .magi_local/.
                secret_path = ed_dir / ".magi_local" / "secret.key"
                secret_path.parent.mkdir(parents=True, exist_ok=True)
                secret_path.write_text("PRIVATE_TOKEN", encoding="utf-8")

                # Forbidden Python bytecode cache inside __pycache__/.
                pyc_path = ed_dir / "__pycache__" / "x.pyc"
                pyc_path.parent.mkdir(parents=True, exist_ok=True)
                pyc_path.write_bytes(b"\x00\x01\x02\x03")

                # Forbidden Syncthing conflict file.
                (ed_dir / "notes.sync-conflict-20261204-120000.md").write_text(
                    "conflict\n", encoding="utf-8"
                )

                # Runtime seat/agent state MUST be stripped, while .gitkeep stays.
                seat_file = ed_dir / "comms" / "seats" / "alice-1" / "presence.json"
                seat_file.parent.mkdir(parents=True, exist_ok=True)
                seat_file.write_text('{"seat":"alice-1"}\n', encoding="utf-8")

                gitkeep = ed_dir / "comms" / "seats" / ".gitkeep"
                gitkeep.write_text("", encoding="utf-8")

                agent_state = ed_dir / "comms" / "agent_01" / "outbox.jsonl"
                agent_state.parent.mkdir(parents=True, exist_ok=True)
                agent_state.write_text('{"msg":"private"}\n', encoding="utf-8")

                # Symlink pointing outside the repo MUST never be followed or archived.
                symlink_path = ed_dir / "leak_link.txt"
                os.symlink(outside_secret, symlink_path)

            archives, manifest_path = package_editions.package_all_editions(
                repo_root=root,
                out_dir=out_dir,
                version=version,
            )
            self.assertEqual(len(archives), 4)
            self.assertTrue(manifest_path.is_file())

            # Inspect every generated archive to confirm zero forbidden files leaked.
            for archive in archives:
                members = _read_archive_members(archive)
                edition = "magi_0" if archive.name.startswith("magi_0-") else "magi_1"
                prefix = f"{edition}-{version}"

                # Positive assertions: core files, legal docs, and .gitkeep present.
                self.assertIn(f"{prefix}/magi.py", members)
                self.assertIn(f"{prefix}/herder_gui.py", members)
                self.assertIn(f"{prefix}/README.md", members)
                self.assertIn(f"{prefix}/LICENSE", members)
                self.assertIn(f"{prefix}/SECURITY.md", members)
                self.assertIn(f"{prefix}/comms/seats/.gitkeep", members)

                # Negative assertions: secrets, bytecode, conflicts, seats, symlinks absent.
                self.assertNotIn(f"{prefix}/.magi_local/secret.key", members)
                self.assertNotIn(f"{prefix}/__pycache__/x.pyc", members)
                self.assertNotIn(f"{prefix}/leak_link.txt", members)
                self.assertNotIn(
                    f"{prefix}/notes.sync-conflict-20261204-120000.md", members
                )
                self.assertNotIn(
                    f"{prefix}/comms/seats/alice-1/presence.json", members
                )
                self.assertNotIn(
                    f"{prefix}/comms/agent_01/outbox.jsonl", members
                )

    def test_unsafe_version_is_rejected(self) -> None:
        """Verify version strings with path traversal characters fail closed.

        Why this test exists:
            Archive filenames and internal root folders embed the version tag;
            rejecting slashes, parent traversals, and blanks prevents writing
            archives outside the requested ``--out-dir``.
        """
        # Parent traversal, path separators, and empty/whitespace strings must
        # all raise ValueError before any filesystem write occurs.
        with self.assertRaises(ValueError):
            package_editions.validate_version("../evil")
        with self.assertRaises(ValueError):
            package_editions.validate_version("v2.0.0/bad")
        with self.assertRaises(ValueError):
            package_editions.validate_version("   ")


if __name__ == "__main__":
    unittest.main()
