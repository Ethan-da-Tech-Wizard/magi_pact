#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - AUTOMATED QUALITY, RULE 16, COLLISION & PII GATE
# ==============================================================================
# PROGRAM:       magi_1/check_magi1.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       Fail-closed verification gate for MAGI_1 rooms. Audits Rule 16
#                comment density (>=25%) and file headers, cross-seat claim
#                collisions, PII/secret leakage, MASTER_HANDOFF word budget,
#                and executes the MAGI_1 unit test suite.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_1 verification gate conforming to Rule 16.
# ==============================================================================

"""Automated fail-closed verification gate for MAGI_1."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tokenize
from io import StringIO
from pathlib import Path
from typing import Dict, List, Tuple

# Ensure local magi.py can be imported regardless of current working directory.
ROOT_DIR: Path = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import magi  # noqa: E402

# Minimum comment + docstring line ratio required by Rule 16.
MIN_RULE16_PERCENT: float = 25.0

# Maximum allowed word count for MASTER_HANDOFF.md per Pillar 5.
MAX_HANDOFF_WORDS: int = 300

# High-confidence secret and PII patterns that must never enter a public room.
PII_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("home_path", re.compile(r"(?:/home/[a-zA-Z0-9._-]+|/Users/[a-zA-Z0-9._-]+)")),
    ("email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@(?:gmail|hotmail|outlook|yahoo|icloud)\.[a-z]{2,}\b", re.IGNORECASE)),
]

# Directories skipped during recursive code and PII scans.
SKIP_DIRS = {".git", ".magi_local", "__pycache__", ".pytest_cache"}


# ------------------------------------------------------------------------------
# Rule 16 Comment Density & Header Verification
# ------------------------------------------------------------------------------
def measure_rule16(py_path: Path) -> Tuple[float, bool]:
    """Compute comment/docstring line percentage and header presence for a Python file.

    Args:
        py_path: Path to the Python source file.

    Returns:
        Tuple[float, bool]: (comment_percent, has_required_header).
    """
    source = py_path.read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    non_empty_lines = [idx + 1 for idx, line in enumerate(lines) if line.strip()]
    if not non_empty_lines:
        return 100.0, True

    # Step 1: Check the top 25 lines for canonical Rule 16 metadata markers.
    header_block = "\n".join(lines[:25])
    has_header = (
        "PROGRAM:" in header_block
        and "PROGRAMMER:" in header_block
        and "PURPOSE:" in header_block
    )

    # Step 2: Tokenize to count both '#' comment lines and docstring lines accurately.
    doc_and_comment_lines = set()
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
        # Fail closed on syntax/tokenization error.
        return 0.0, False

    ratio = (len(doc_and_comment_lines) / len(non_empty_lines)) * 100.0
    return round(ratio, 1), has_header


def check_rule16_all() -> List[str]:
    """Audit all Python files inside MAGI_1 against Rule 16 standards.

    Returns:
        List[str]: List of failure descriptions (empty if all pass).
    """
    failures: List[str] = []
    for py_file in sorted(ROOT_DIR.rglob("*.py")):
        if any(part in SKIP_DIRS for part in py_file.parts):
            continue
        pct, has_header = measure_rule16(py_file)
        rel = py_file.relative_to(ROOT_DIR).as_posix()
        if not has_header:
            failures.append(f"Rule 16 header missing in {rel}")
        if pct < MIN_RULE16_PERCENT:
            failures.append(
                f"Rule 16 comment density too low in {rel}: {pct:.1f}% < {MIN_RULE16_PERCENT:.1f}%"
            )
    return failures


# ------------------------------------------------------------------------------
# Claim Collision, Handoff Budget, and PII/Secret Audits
# ------------------------------------------------------------------------------
def check_claim_collisions() -> List[str]:
    """Detect any overlapping active file claims across different seats.

    Returns:
        List[str]: List of collision error messages.
    """
    failures: List[str] = []
    active = magi.collect_active_claims()
    for idx, claim_a in enumerate(active):
        for claim_b in active[idx + 1 :]:
            if claim_a["seat_id"] != claim_b["seat_id"] and magi.paths_overlap(
                claim_a["path"], claim_b["path"]
            ):
                failures.append(
                    f"Claim collision: {claim_a['seat_id']} ({claim_a['path']}) "
                    f"vs {claim_b['seat_id']} ({claim_b['path']})"
                )
    return failures


def check_handoff_budget() -> List[str]:
    """Verify MASTER_HANDOFF.md stays within the 300-word Pillar 5 limit.

    Returns:
        List[str]: Failure list if MASTER_HANDOFF.md exceeds word budget.
    """
    handoff = ROOT_DIR / "MASTER_HANDOFF.md"
    if not handoff.exists():
        return []
    words = handoff.read_text(encoding="utf-8", errors="replace").split()
    if len(words) > MAX_HANDOFF_WORDS:
        return [
            f"MASTER_HANDOFF.md has {len(words)} words (limit: {MAX_HANDOFF_WORDS})."
        ]
    return []


def check_pii_and_secrets() -> List[str]:
    """Scan all text files inside MAGI_1 for accidental PII or secret tokens.

    Returns:
        List[str]: List of findings (never prints the raw secret value).
    """
    failures: List[str] = []
    text_exts = {".py", ".md", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".sh", ".toml"}
    for file_path in sorted(ROOT_DIR.rglob("*")):
        if not file_path.is_file() or file_path.is_symlink():
            continue
        if any(part in SKIP_DIRS for part in file_path.parts):
            continue
        if file_path.suffix.lower() not in text_exts:
            continue
        # Skip scanning this checker's own regex definitions.
        if file_path.resolve() == Path(__file__).resolve():
            continue
        rel = file_path.relative_to(ROOT_DIR).as_posix()
        content = file_path.read_text(encoding="utf-8", errors="replace")
        for label, pattern in PII_PATTERNS:
            if pattern.search(content):
                failures.append(f"PII/secret pattern '{label}' detected in {rel}")
    return failures


def run_unit_tests() -> Tuple[bool, str]:
    """Execute the MAGI_1 stdlib unittest suite.

    Returns:
        Tuple[bool, str]: (passed, summary_output).
    """
    tests_dir = ROOT_DIR / "tests"
    if not tests_dir.exists():
        return True, "No tests/ directory found."
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(tests_dir), "-v"],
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
def main() -> int:
    """Run all MAGI_1 verification checks and fail closed on any violation.

    Returns:
        int: 0 if all gates pass, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description="MAGI_1 fail-closed quality & safety gate.")
    parser.add_argument("--skip-tests", action="store_true", help="Skip unittest execution")
    args = parser.parse_args()

    # Step 1: Collect failures across all static and protocol checks.
    all_failures: Dict[str, List[str]] = {
        "Rule 16": check_rule16_all(),
        "Claim Collisions": check_claim_collisions(),
        "Handoff Budget": check_handoff_budget(),
        "PII & Secrets": check_pii_and_secrets(),
    }

    # Step 2: Run unit tests unless explicitly skipped.
    test_ok = True
    test_out = ""
    if not args.skip_tests:
        test_ok, test_out = run_unit_tests()
        if not test_ok:
            all_failures["Unit Tests"] = ["Unit tests failed (see output below)."]

    # Step 3: Print concise report and fail closed on any non-empty bucket.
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
