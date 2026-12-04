#!/usr/bin/env python3
# ==============================================================================
# MAGI PACT - STANDALONE EDITION RELEASE PACKAGER
# ==============================================================================
# PROGRAM:       scripts/package_editions.py
# PROGRAMMER:    Ethan-da-Tech-Wizard
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Zero-dependency release packager for standalone MAGI_1 and
#                MAGI_0 edition bundles. Produces clean .tar.gz and .zip
#                archives with top-level legal/governance files bundled,
#                fail-closed exclusion of secrets/caches/runtime seats/symlinks,
#                and a verified SHA256SUMS.txt manifest for distribution.
# ==============================================================================

"""Package standalone MAGI_1 and MAGI_0 release archives with SHA-256 checksums.

Why this script exists
----------------------
Users downloading a standalone MAGI_1 (multi-human room) or MAGI_0 (personal
multi-device fleet) release should receive a self-contained, legally complete
archive that never leaks local secrets (`.magi_local/`), bytecode caches,
Syncthing conflict artifacts, live seat/session state, or symlink escapes.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

# Ordered list of standalone editions packaged by every release run.
EDITIONS: Tuple[str, ...] = ("magi_0", "magi_1")

# Top-level legal and governance files copied into each standalone bundle so
# every downloaded archive remains legally self-contained outside the monorepo.
LEGAL_FILES: Tuple[str, ...] = (
    "LICENSE",
    "LICENSE-MIT",
    "LICENSE-APACHE",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
)

# Directory names excluded unconditionally anywhere inside an edition tree to
# prevent secrets, VCS internals, and Python/test caches from leaking.
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".magi_local",
        "__pycache__",
        ".git",
        ".pytest_cache",
    }
)

# Filename glob patterns excluded unconditionally to keep release archives free
# of compiled bytecode and Syncthing conflict leftovers.
EXCLUDED_FILE_PATTERNS: Tuple[str, ...] = (
    "*.pyc",
    "*.pyo",
    "*.sync-conflict-*",
)

# Structural placeholder/doc filenames allowed inside comms/seats/ or
# comms/agent*/ while all runtime seat/session payloads are stripped.
ALLOWED_COMMS_DOC_NAMES: frozenset[str] = frozenset(
    {
        ".gitkeep",
        "README.md",
    }
)

# Streaming buffer size (64 KiB) used when hashing archives for SHA256SUMS.txt.
HASH_CHUNK_BYTES: int = 65536


def validate_version(version: str) -> str:
    """Validate the release version string against path-traversal characters.

    Args:
        version: Release tag or version string (e.g., ``v2.0.0``).

    Returns:
        str: Trimmed, safe version string for archive and root-folder naming.

    Raises:
        ValueError: If the version is empty or contains path separators or
            parent-directory traversal segments.
    """
    # Strip accidental surrounding whitespace before validating the tag.
    cleaned = version.strip()
    if not cleaned:
        raise ValueError("Version string must not be empty.")

    # Reject path separators and traversal tokens so archive paths stay
    # strictly inside the requested output directory.
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(
            f"Version string contains unsafe path characters: {version!r}"
        )
    return cleaned


def is_excluded_rel_path(rel_path: Path) -> bool:
    """Return True if a relative path inside an edition must be excluded.

    Enforces fail-closed hygiene so private tokens, caches, VCS metadata,
    Syncthing conflict files, and runtime seat/session state never enter a
    public release archive.

    Args:
        rel_path: Path relative to the edition directory (e.g. ``magi_1``).

    Returns:
        bool: True when the file or directory must be omitted from packaging.
    """
    parts = rel_path.parts
    if not parts:
        return True

    # Step 1: Exclude any path that traverses a forbidden directory such as
    # .magi_local, __pycache__, .git, or .pytest_cache.
    for part in parts:
        if part in EXCLUDED_DIR_NAMES:
            return True

    # Step 2: Exclude compiled bytecode and Syncthing conflict artifacts by
    # matching the leaf filename against known hygiene patterns.
    leaf_name = parts[-1]
    for pattern in EXCLUDED_FILE_PATTERNS:
        if fnmatch.fnmatch(leaf_name, pattern):
            return True

    # Step 3: Strip runtime seat and agent session files inside comms/seats/
    # and comms/agent*/ while preserving optional .gitkeep or README.md docs.
    if len(parts) >= 2 and parts[0] == "comms":
        comms_subdir = parts[1]
        is_runtime_dir = comms_subdir == "seats" or comms_subdir.startswith(
            "agent"
        )
        if is_runtime_dir:
            # Only direct structural placeholders/docs in the runtime folder
            # are preserved; all nested seat directories and state files drop.
            if len(parts) == 3 and leaf_name in ALLOWED_COMMS_DOC_NAMES:
                return False
            return True

    return False


def collect_edition_files(
    repo_root: Path,
    edition: str,
) -> List[Tuple[Path, str]]:
    """Collect all eligible files for an edition in deterministic sorted order.

    Walks the edition directory without following symlinks, rejects any symlink
    file or directory, filters out excluded paths, and appends top-level legal
    and governance files from ``repo_root``.

    Args:
        repo_root: Root directory of the magi_pact repository.
        edition: Edition directory name (``magi_0`` or ``magi_1``).

    Returns:
        List[Tuple[Path, str]]: Sorted list of ``(source_path, rel_posix)``
        pairs ready to be written into archives under ``<edition>-<version>/``.

    Raises:
        FileNotFoundError: If the requested edition directory does not exist.
    """
    edition_dir = repo_root / edition
    if not edition_dir.is_dir() or edition_dir.is_symlink():
        raise FileNotFoundError(
            f"Edition directory missing or is a symlink: {edition_dir}"
        )

    # Track entries by POSIX relative path so legal files cannot create
    # duplicate archive members if an edition already contains one.
    collected: Dict[str, Path] = {}

    # Walk with followlinks=False so symlinked directories are never traversed.
    for dirpath, dirnames, filenames in os.walk(edition_dir, followlinks=False):
        current_dir = Path(dirpath)
        rel_dir = current_dir.relative_to(edition_dir)

        # Prune excluded directories and symlinked directories in-place so
        # os.walk never descends into secrets, caches, or symlink escapes.
        kept_dirs: List[str] = []
        for dirname in sorted(dirnames):
            candidate_dir = current_dir / dirname
            if candidate_dir.is_symlink():
                # Fail-closed: never traverse or include symlinked directories.
                continue
            rel_subdir = rel_dir / dirname if rel_dir != Path(".") else Path(dirname)
            if dirname in EXCLUDED_DIR_NAMES:
                continue
            # Also skip nested seat directories inside comms/seats/<seat>/ or
            # comms/agent*/<subpath>/ so runtime state is never walked.
            sub_parts = rel_subdir.parts
            if (
                len(sub_parts) >= 3
                and sub_parts[0] == "comms"
                and (sub_parts[1] == "seats" or sub_parts[1].startswith("agent"))
            ):
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        # Inspect every file in the current directory and keep only regular,
        # non-symlink files that pass the fail-closed exclusion rules.
        for filename in sorted(filenames):
            src_file = current_dir / filename
            if src_file.is_symlink() or not src_file.is_file():
                # Reject symlinks and special device/socket files.
                continue
            rel_file = (
                rel_dir / filename if rel_dir != Path(".") else Path(filename)
            )
            if is_excluded_rel_path(rel_file):
                continue
            collected[rel_file.as_posix()] = src_file

    # Bundle top-level legal and governance files into the edition root so
    # each standalone archive carries its own license and security policy.
    for legal_name in LEGAL_FILES:
        legal_path = repo_root / legal_name
        if legal_path.is_symlink() or not legal_path.is_file():
            # Skip missing or symlinked legal files rather than following links.
            continue
        collected[legal_name] = legal_path

    # Return deterministically sorted pairs so tar and zip contents are stable.
    return [(collected[rel], rel) for rel in sorted(collected)]


def write_tar_gz(
    archive_path: Path,
    bundle_root: str,
    files: Sequence[Tuple[Path, str]],
) -> None:
    """Write a gzip-compressed tar archive for a standalone edition bundle.

    Args:
        archive_path: Destination ``.tar.gz`` file path.
        bundle_root: Top-level folder name inside the archive
            (e.g. ``magi_1-v2.0.0``).
        files: Sequence of ``(source_path, rel_posix)`` pairs to archive.
    """
    # Use recursive=False on every file so tarfile never implicitly walks
    # directories or follows unexpected links behind our back.
    with tarfile.open(archive_path, mode="w:gz") as tf:
        for src_path, rel_posix in files:
            if src_path.is_symlink():
                # Defense-in-depth symlink rejection at archive write time.
                continue
            arcname = f"{bundle_root}/{rel_posix}"
            tf.add(src_path, arcname=arcname, recursive=False)


def write_zip(
    archive_path: Path,
    bundle_root: str,
    files: Sequence[Tuple[Path, str]],
) -> None:
    """Write a deflate-compressed zip archive for a standalone edition bundle.

    Args:
        archive_path: Destination ``.zip`` file path.
        bundle_root: Top-level folder name inside the archive
            (e.g. ``magi_1-v2.0.0``).
        files: Sequence of ``(source_path, rel_posix)`` pairs to archive.
    """
    # Use ZIP_DEFLATED for compact cross-platform archives readable on Linux,
    # macOS, and Windows without third-party extraction tools.
    with zipfile.ZipFile(
        archive_path, mode="w", compression=zipfile.ZIP_DEFLATED
    ) as zf:
        for src_path, rel_posix in files:
            if src_path.is_symlink():
                # Defense-in-depth symlink rejection at archive write time.
                continue
            arcname = f"{bundle_root}/{rel_posix}"
            zf.write(src_path, arcname=arcname)


def compute_sha256(file_path: Path) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of a file.

    Streams in fixed-size chunks so memory usage remains constant regardless
    of archive size.

    Args:
        file_path: Path to the file to hash.

    Returns:
        str: 64-character lowercase SHA-256 hex digest.
    """
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256sums(out_dir: Path, archive_paths: Iterable[Path]) -> Path:
    """Write ``SHA256SUMS.txt`` with sorted ``<sha256>  <filename>`` lines.

    Uses the standard two-space separator expected by ``sha256sum -c`` and
    sorts entries by filename for deterministic release verification.

    Args:
        out_dir: Directory where ``SHA256SUMS.txt`` will be written.
        archive_paths: Iterable of packaged archive paths to hash.

    Returns:
        Path: Path to the generated ``SHA256SUMS.txt`` file.
    """
    # Sort by basename so the manifest order is deterministic across platforms.
    sorted_archives = sorted(archive_paths, key=lambda p: p.name)
    lines = [
        f"{compute_sha256(archive)}  {archive.name}\n"
        for archive in sorted_archives
    ]
    manifest_path = out_dir / "SHA256SUMS.txt"
    manifest_path.write_text("".join(lines), encoding="utf-8")
    return manifest_path


def package_all_editions(
    repo_root: Path,
    out_dir: Path,
    version: str,
) -> Tuple[List[Path], Path]:
    """Package both MAGI_0 and MAGI_1 into .tar.gz/.zip archives + SHA256SUMS.

    Args:
        repo_root: Path to the magi_pact repository root.
        out_dir: Destination directory for generated archives and checksums.
        version: Release version label (e.g. ``v2.0.0``).

    Returns:
        Tuple[List[Path], Path]: List of all 4 created archive paths and the
        path to ``SHA256SUMS.txt``.
    """
    safe_version = validate_version(version)
    resolved_root = repo_root.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    created_archives: List[Path] = []

    # Package each edition into both .tar.gz (Unix-native) and .zip
    # (Windows-native) archives using the same deterministic file list.
    for edition in EDITIONS:
        bundle_root = f"{edition}-{safe_version}"
        files = collect_edition_files(resolved_root, edition)

        tar_path = out_dir / f"{bundle_root}.tar.gz"
        zip_path = out_dir / f"{bundle_root}.zip"

        write_tar_gz(tar_path, bundle_root, files)
        write_zip(zip_path, bundle_root, files)

        created_archives.extend([tar_path, zip_path])

    # Generate the unified checksum manifest covering all 4 release archives.
    manifest_path = write_sha256sums(out_dir, created_archives)
    return created_archives, manifest_path


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for standalone edition packaging.

    Returns:
        argparse.ArgumentParser: Configured parser accepting ``--version``,
        ``--out-dir``, and optional ``--repo-root``.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Package standalone MAGI_1 and MAGI_0 release archives "
            "(.tar.gz and .zip) with SHA256SUMS.txt."
        )
    )
    parser.add_argument(
        "--version",
        required=True,
        help="Release version tag used for archive and root folder names (e.g. v2.0.0).",
    )
    parser.add_argument(
        "--out-dir",
        required=True,
        help="Output directory where archives and SHA256SUMS.txt will be written.",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Path to the magi_pact repository root (default: current directory).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for building standalone MAGI edition release bundles.

    Args:
        argv: Optional argument list; defaults to ``sys.argv[1:]``.

    Returns:
        int: Process exit code (0 on success, non-zero on error).
    """
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        archives, manifest_path = package_all_editions(
            repo_root=Path(args.repo_root),
            out_dir=Path(args.out_dir),
            version=args.version,
        )
    except (ValueError, FileNotFoundError, OSError) as exc:
        # Print a concise diagnostic to stderr and fail closed with exit 1.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # Report every created artifact so CI logs clearly record release outputs.
    for archive in sorted(archives, key=lambda p: p.name):
        print(f"CREATED: {archive}")
    print(f"CREATED: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
