#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - AUTOMATED QUALITY, RULE 16, COLLISION & PII GATE
# ==============================================================================
# PROGRAM:       magi_0/check_magi0.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Fail-closed pre-commit and pre-handoff verification gate for
#                MAGI_0. Audits Rule 16 headers and comment density (>=25%),
#                cross-seat claim and resource collisions, MASTER_HANDOFF word
#                budget (<=300 words), comprehensive PII/secret leakage (failing
#                closed on symlinks and oversized files), and runs unit tests.
#
# CHANGE HISTORY:
#   2026-12-04  Magi 2  Initial MAGI_0 fail-closed verification gate (Rule 16).
#   2026-12-07  Magi 5  Added cross-seat Resource Collisions gate for resources.json.
# ==============================================================================

"""Automated fail-closed pre-commit and pre-handoff gate for MAGI_0."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tokenize
from io import StringIO
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

# Ensure local magi.py can be imported regardless of current working directory.
ROOT_DIR: Path = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import magi  # noqa: E402

# Minimum comment + docstring line ratio required by Rule 16.
MIN_RULE16_PERCENT: float = 25.0

# Maximum allowed word count for MASTER_HANDOFF.md per Pillar 5.
MAX_HANDOFF_WORDS: int = 300

# Hard per-file read cap (2 MB) to prevent unbounded memory consumption.
MAX_SCAN_BYTES: int = 2 * 1024 * 1024

# Directories excluded from recursive scans.
SKIP_DIRS: Set[str] = {".git", ".magi_local", "__pycache__", ".pytest_cache"}

# Text, config, and code extensions audited by the PII and secret scanner.
TEXT_EXTENSIONS: Set[str] = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".yml",
    ".yaml",
    ".sh",
    ".toml",
    ".html",
    ".css",
    ".js",
    ".cfg",
    ".ini",
    ".env",
    ".ps1",
    ".bat",
    ".csv",
}

# Comprehensive high-confidence secret, credential, and PII detection patterns.
CONTENT_SCAN_RULES: List[Tuple[str, re.Pattern[str]]] = [
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    (
        "github_pat",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    ),
    (
        "openai_anthropic_key",
        re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk_live|rk_live)_[0-9A-Za-z]{16,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    (
        "jwt_token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "unix_home_path",
        re.compile(r"(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+)"),
    ),
    (
        "windows_user_path",
        re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+"),
    ),
    (
        "email_address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "private_or_tailscale_ip",
        re.compile(
            r"\b(?:"
            r"10\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|172\.(?:1[6-9]|2\d|3[0-1])\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|192\.168\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r")\b"
        ),
    ),
    (
        "mac_address",
        re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"),
    ),
]

# Backward-compatible alias for callers importing PII_PATTERNS directly.
PII_PATTERNS: List[Tuple[str, re.Pattern[str]]] = CONTENT_SCAN_RULES


# ------------------------------------------------------------------------------
# Safe Directory Walking & Bounded File Reading
# ------------------------------------------------------------------------------
def iter_workspace_entries(root: Path) -> Iterator[Tuple[Path, bool]]:
    """Yield (path, is_symlink) for entries under root, skipping excluded dirs.

    Does not follow symlinks so callers can fail closed whenever a symlink is found.

    Args:
        root: Workspace root directory to walk.

    Yields:
        Tuple[Path, bool]: Entry path and whether it is a symbolic link.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current_dir = Path(dirpath)
        kept_dirs: List[str] = []
        for dname in sorted(dirnames):
            if dname in SKIP_DIRS:
                continue
            dpath = current_dir / dname
            if dpath.is_symlink():
                yield dpath, True
            else:
                kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = current_dir / fname
            yield fpath, fpath.is_symlink()


def read_bounded_text(path: Path, max_bytes: int = MAX_SCAN_BYTES) -> Tuple[Optional[str], Optional[str]]:
    """Read a UTF-8 text file safely up to max_bytes, failing closed on symlinks.

    Args:
        path: File path to read.
        max_bytes: Maximum allowed file size in bytes.

    Returns:
        Tuple[Optional[str], Optional[str]]: (text, error_message).
    """
    if path.is_symlink():
        return None, "refusing to read symlink"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, f"cannot stat file ({exc})"
    if size > max_bytes:
        return None, f"file exceeds {max_bytes} byte scan limit ({size} bytes)"
    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as exc:
        return None, f"cannot read file ({exc})"


# ------------------------------------------------------------------------------
# Rule 16 Comment Density & 4-Line Header Verification
# ------------------------------------------------------------------------------
def measure_rule16(py_path: Path) -> Tuple[float, bool, Optional[str]]:
    """Compute comment/docstring line percentage and 4-line header compliance.

    Verifies presence of PROGRAM:, PROGRAMMER:, LAST MODIFIED:, and PURPOSE:
    within the top 25 lines and tokenizes the file to measure comment density.

    Args:
        py_path: Path to the Python source file.

    Returns:
        Tuple[float, bool, Optional[str]]: (comment_percent, has_header, read_error).
    """
    source, err = read_bounded_text(py_path)
    if err is not None or source is None:
        return 0.0, False, err or "unreadable file"

    lines = source.splitlines()
    non_empty_lines = [idx + 1 for idx, line in enumerate(lines) if line.strip()]
    if not non_empty_lines:
        return 100.0, True, None

    # Step 1: Check the top 25 lines for all 4 canonical Rule 16 header fields.
    header_block = "\n".join(lines[:25])
    has_header = (
        "PROGRAM:" in header_block
        and "PROGRAMMER:" in header_block
        and "LAST MODIFIED:" in header_block
        and "PURPOSE:" in header_block
    )

    # Step 2: Tokenize to count both '#' comment lines and docstring lines accurately.
    doc_and_comment_lines: Set[int] = set()
    try:
        tokens = list(tokenize.generate_tokens(StringIO(source).readline))
        prev_type = tokenize.INDENT
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                doc_and_comment_lines.add(tok.start[0])
            elif tok.type == tokenize.STRING and prev_type in (
                tokenize.INDENT,
                tokenize.NEWLINE,
                tokenize.NL,
                tokenize.ENCODING,
            ):
                # Count every non-empty line spanned by a module/class/function docstring.
                for line_no in range(tok.start[0], tok.end[0] + 1):
                    if lines[line_no - 1].strip():
                        doc_and_comment_lines.add(line_no)
            if tok.type not in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING):
                prev_type = tok.type
    except tokenize.TokenError:
        # Fail closed on syntax or tokenization errors.
        return 0.0, False, "tokenization error"

    ratio = (len(doc_and_comment_lines) / len(non_empty_lines)) * 100.0
    return round(ratio, 1), has_header, None


def check_rule16_all() -> List[str]:
    """Audit all Python files inside MAGI_0 against Rule 16 standards.

    Returns:
        List[str]: List of failure descriptions (empty if all pass).
    """
    failures: List[str] = []
    for entry, is_link in iter_workspace_entries(ROOT_DIR):
        if entry.suffix.lower() != ".py":
            continue
        rel = entry.relative_to(ROOT_DIR).as_posix()
        if is_link:
            failures.append(f"Symlinked Python file disallowed: {rel}")
            continue
        pct, has_header, err = measure_rule16(entry)
        if err:
            failures.append(f"Rule 16 read/parse error in {rel}: {err}")
            continue
        if not has_header:
            failures.append(
                f"Rule 16 4-line header (PROGRAM/PROGRAMMER/LAST MODIFIED/PURPOSE) missing in {rel}"
            )
        if pct < MIN_RULE16_PERCENT:
            failures.append(
                f"Rule 16 comment density too low in {rel}: {pct:.1f}% < {MIN_RULE16_PERCENT:.1f}%"
            )
    return failures


# ------------------------------------------------------------------------------
# Claim Collision, Handoff Budget, and Comprehensive PII/Secret Audits
# ------------------------------------------------------------------------------
def check_claim_collisions() -> List[str]:
    """Detect overlapping active file claims across comms/agent1..32/claims.json.

    Relies on magi.collect_active_claims() so expired claims and stale seats
    are automatically ignored.

    Returns:
        List[str]: List of collision error messages.
    """
    failures: List[str] = []
    active = magi.collect_active_claims()
    for idx, claim_a in enumerate(active):
        for claim_b in active[idx + 1 :]:
            if claim_a["seat"] != claim_b["seat"] and magi.paths_overlap(
                str(claim_a.get("path", "")), str(claim_b.get("path", ""))
            ):
                failures.append(
                    f"Claim collision: Magi {claim_a['seat']} ({claim_a['path']}) "
                    f"vs Magi {claim_b['seat']} ({claim_b['path']})"
                )
    return failures


def check_resource_collisions() -> List[str]:
    """Detect duplicate active resource reservations across comms/agent1..32/resources.json.

    Relies on magi.collect_active_resources() so expired reservations and stale
    seats are automatically ignored without mutating disk.

    Returns:
        List[str]: List of resource collision error messages.
    """
    # Step 1: Collect all live, non-expired resource reservations across active seats.
    failures: List[str] = []
    active = magi.collect_active_resources()
    # Step 2: Pairwise-compare distinct seats for case-insensitive exact key collisions.
    for idx, res_a in enumerate(active):
        key_a = str(res_a.get("key", "")).strip().lower()
        for res_b in active[idx + 1 :]:
            key_b = str(res_b.get("key", "")).strip().lower()
            if res_a["seat"] != res_b["seat"] and key_a and key_a == key_b:
                failures.append(
                    f"Resource collision: Magi {res_a['seat']} ({key_a}) "
                    f"vs Magi {res_b['seat']} ({key_b})"
                )
    return failures


def check_handoff_budget() -> List[str]:
    """Verify MASTER_HANDOFF.md stays within the 300-word Pillar 5 limit.

    Returns:
        List[str]: Failure list if MASTER_HANDOFF.md is symlinked, oversized, or >300 words.
    """
    handoff = ROOT_DIR / "MASTER_HANDOFF.md"
    if not handoff.exists() and not handoff.is_symlink():
        return []
    content, err = read_bounded_text(handoff)
    if err is not None or content is None:
        return [f"MASTER_HANDOFF.md error: {err}"]
    words = content.split()
    if len(words) > MAX_HANDOFF_WORDS:
        return [
            f"MASTER_HANDOFF.md has {len(words)} words (limit: {MAX_HANDOFF_WORDS})."
        ]
    return []


def audit_workspace_content() -> List[str]:
    """Scan text/config/code files in MAGI_0 for disallowed patterns and symlinks.

    Fails closed on any symlink encountered inside the workspace (excluding
    .git/ and .magi_local/) and caps per-file read size at 2 MB. Reports only
    safe metadata (relative path, rule name, and 1-based line number) and never
    captures or emits matched content.

    Returns:
        List[str]: List of redacted metadata findings.
    """
    findings: List[str] = []
    self_path = Path(__file__).resolve()
    for entry, is_link in iter_workspace_entries(ROOT_DIR):
        rel = entry.relative_to(ROOT_DIR).as_posix()
        if is_link:
            findings.append(f"Symlink detected in workspace (fail-closed): {rel}")
            continue
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        # Skip scanning this gate script's own regex definitions.
        if entry.resolve() == self_path:
            continue
        content, err = read_bounded_text(entry, max_bytes=MAX_SCAN_BYTES)
        if err is not None or content is None:
            findings.append(f"Scan error on {rel}: {err}")
            continue
        for rule_name, pattern in CONTENT_SCAN_RULES:
            match = pattern.search(content)
            if match is not None:
                # Compute 1-based line number without capturing matched text.
                line_no = content.count("\n", 0, match.start()) + 1
                findings.append(
                    f"Disallowed pattern '{rule_name}' detected in {rel}:{line_no} (redacted)"
                )
    return findings


def check_pii_and_secrets() -> List[str]:
    """Compatibility wrapper for audit_workspace_content().

    Returns:
        List[str]: List of redacted metadata findings.
    """
    return audit_workspace_content()


def run_unit_tests() -> Tuple[bool, str]:
    """Execute the MAGI_0 stdlib unittest suite (unittest discover -s tests -v).

    Returns:
        Tuple[bool, str]: (passed, combined_output).
    """
    tests_dir = ROOT_DIR / "tests"
    if not tests_dir.exists():
        return True, "No tests/ directory found."
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode == 0, output


# ------------------------------------------------------------------------------
# Main Gate Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    """Run all MAGI_0 verification gates and fail closed on any violation.

    Args:
        argv: Optional CLI argument list.

    Returns:
        int: 0 if all gates pass, 1 otherwise.
    """
    parser = argparse.ArgumentParser(
        description="MAGI_0 fail-closed pre-commit & pre-handoff verification gate."
    )
    parser.add_argument(
        "--skip-tests", action="store_true", help="Skip unittest execution"
    )
    args = parser.parse_args(argv)

    # Step 1: Collect failures across all static, protocol, and content checks.
    all_failures: Dict[str, List[str]] = {
        "Rule 16": check_rule16_all(),
        "Claim Collisions": check_claim_collisions(),
        "Resource Collisions": check_resource_collisions(),
        "Handoff Budget": check_handoff_budget(),
        "PII & Secrets": audit_workspace_content(),
    }

    # Step 2: Run unit tests unless explicitly skipped, reporting [PASS] on success.
    test_ok = True
    test_out = ""
    if not args.skip_tests:
        test_ok, test_out = run_unit_tests()
        all_failures["Unit Tests"] = (
            [] if test_ok else ["Unit tests failed (see output below)."]
        )

    # Step 3: Print concise report and fail closed on any non-empty failure bucket.
    failed_any = False
    for gate_name, issues in all_failures.items():
        if issues:
            failed_any = True
            print(f"[FAIL] {gate_name}:")
            for issue in issues:
                print(f"       - {issue}")
        else:
            print(f"[PASS] {gate_name}")

    if not args.skip_tests and not test_ok:
        print("\n--- Unit Test Output ---")
        print(test_out)

    return 1 if failed_any else 0


if __name__ == "__main__":
    sys.exit(main())
