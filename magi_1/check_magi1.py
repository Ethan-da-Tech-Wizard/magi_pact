#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - AUTOMATED QUALITY, RULE 16, COLLISION & PII GATE
# ==============================================================================
# PROGRAM:       magi_1/check_magi1.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Fail-closed verification gate for MAGI_1 rooms. Audits Rule 16
#                comment density (configured via magi_config.json) and 4-line
#                file headers, case-insensitive cross-seat claim collisions,
#                symlink safety, expanded PII/secret leakage, binary/dropper
#                threats and optional YARA rules, MASTER_HANDOFF word budget,
#                and executes the MAGI_1 unit test suite.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_1 verification gate conforming to Rule 16.
#   2026-12-04  Magi 2  Hardened PII/secret scanner, fail-closed symlink audit,
#                       config-driven Rule 16 threshold, 4-line header check,
#                       case-insensitive collision check, and UTF-8 test runner.
#   2026-12-04  Magi 2  Added Gate 5 zero-dependency threat scanner (magic bytes,
#                       double extensions, dropper/reverse-shell/cred heuristics)
#                       and optional real YARA CLI integration.
#   2026-12-07  Magi 2  Wired executable DDD Boundaries gate (ddd_guard.py) that
#                       passes cleanly when no manifest exists and fails closed
#                       on exit-code 2 boundary violations.
# ==============================================================================

"""Automated fail-closed verification gate for MAGI_1."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tokenize
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Ensure local magi.py can be imported regardless of current working directory.
ROOT_DIR: Path = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import magi  # noqa: E402

# Default minimum comment + docstring line ratio required by Rule 16.
DEFAULT_MIN_RULE16_PERCENT: float = 25.0

# Maximum allowed word count for MASTER_HANDOFF.md per Pillar 5.
MAX_HANDOFF_WORDS: int = 300

# Maximum bytes read per file during PII/secret scanning (2 MiB OOM guard).
MAX_SCAN_BYTES: int = 2 * 1024 * 1024

# Reusable IPv4 octet regex fragment (0-255) for private/Tailscale IP detection.
_IPV4_OCTET: str = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"

# Placeholder email domains explicitly ignored to avoid documentation false positives.
IGNORED_EMAIL_DOMAINS: Set[str] = {
    "example.com",
    "example.org",
    "example.net",
    "users.noreply.github.com",
}

# Loopback and unspecified IPv4 addresses explicitly ignored by IP scanning.
IGNORED_IPS: Set[str] = {
    "127.0.0.1",
    "0.0.0.0",
}

# High-confidence secret and PII patterns that must never enter a public room.
# Patterns are constructed so this file does not false-positive on its own source.
PII_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    (
        "private_key",
        re.compile(r"-{5}BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: [A-Z0-9]+)*-{5}"),
    ),
    (
        "github_token",
        re.compile(
            r"\b(?:(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
        ),
    ),
    (
        "openai_anthropic_key",
        re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
    (
        "aws_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    ),
    (
        "stripe_live_key",
        re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}\b"),
    ),
    (
        "huggingface_token",
        re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "unix_home_path",
        re.compile(r"(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+)"),
    ),
    (
        "windows_user_path",
        re.compile(r"\b[A-Za-z]:\\Users\\[A-Za-z0-9._-]+"),
    ),
    (
        "email_address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"),
    ),
    (
        "private_or_tailscale_ip",
        re.compile(
            rf"(?<![0-9.])("
            rf"192\.168\.{_IPV4_OCTET}\.{_IPV4_OCTET}"
            rf"|10\.{_IPV4_OCTET}\.{_IPV4_OCTET}\.{_IPV4_OCTET}"
            rf"|172\.(?:1[6-9]|2\d|3[01])\.{_IPV4_OCTET}\.{_IPV4_OCTET}"
            rf"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.{_IPV4_OCTET}\.{_IPV4_OCTET}"
            rf")(?![0-9.])"
        ),
    ),
    (
        "mac_address",
        re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b"),
    ),
]

# Directories excluded from symlink checks (VCS and local-only private state).
SYMLINK_EXEMPT_DIRS: Set[str] = {".git", ".magi_local"}

# Directories skipped during recursive code and PII scans.
SKIP_DIRS: Set[str] = {".git", ".magi_local", "__pycache__", ".pytest_cache", "node_modules"}

# File extensions audited for accidental PII or secret leakage.
SCANNED_EXTENSIONS: Set[str] = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".yml",
    ".yaml",
    ".toml",
    ".sh",
    ".env",
    ".ini",
    ".cfg",
    ".conf",
    ".pem",
    ".key",
    ".csv",
    ".log",
    ".js",
    ".ts",
    ".go",
    ".rs",
}

# Room content directories audited by the threat and YARA scanner.
THREAT_SCAN_DIRS: Tuple[str, ...] = ("workspace", "shared", "candidates", "plans")

# Subdirectories skipped during threat/YARA scans (includes ruleset directory).
THREAT_SKIP_DIRS: Set[str] = SKIP_DIRS | {"security"}

# Maximum seconds allowed per YARA CLI directory scan invocation.
YARA_TIMEOUT_SECONDS: int = 15

# Document/media lure extensions frequently abused in double-extension attacks.
DOUBLE_EXT_LURES: Set[str] = {
    ".pdf",
    ".md",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".zip",
}

# Executable or script final extensions flagged when paired with a lure extension.
DOUBLE_EXT_EXECS: Set[str] = {
    ".exe",
    ".sh",
    ".bat",
    ".cmd",
    ".scr",
    ".ps1",
    ".vbs",
    ".msi",
    ".dll",
    ".com",
    ".pif",
    ".hta",
}

# Binary magic-byte signatures constructed via concatenation to avoid self-hits.
ELF_MAGIC: bytes = b"\x7f" + b"ELF"
PE_DOS_MAGIC: bytes = b"M" + b"Z"
PE_NT_SIGNATURE: bytes = b"P" + b"E\x00\x00"
MACHO_MAGICS: Tuple[bytes, ...] = (
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xce",
)

# Zero-dependency heuristic patterns for droppers, reverse shells, and cred theft.
# Built via string concatenation so check_magi1.py never false-positives on itself.
THREAT_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    (
        "download_and_execute",
        re.compile(
            r"\b(?:cu" + r"rl|wg" + r"et)\s+[^\r\n|]{1,256}\|\s*(?:ba)?" + r"sh\b",
            re.IGNORECASE,
        ),
    ),
    (
        "encoded_powershell",
        re.compile(
            r"\bpower" + r"shell(?:\.exe)?\s+[^\r\n]{0,128}-(?:e|ec|enc|encodedcommand)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "reverse_shell_indicator",
        re.compile(
            r"(?:/dev/" + r"tcp/|\bnc(?:at)?\s+[^\r\n]{0,64}-e\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "credential_harvest_indicator",
        re.compile(
            r"(?:~/\.s" + r"sh/id_|/etc/sha" + r"dow\b|gh/hos" + r"ts\.yml\b)",
            re.IGNORECASE,
        ),
    ),
]


# ------------------------------------------------------------------------------
# Configuration & Rule 16 Comment Density / Header Verification
# ------------------------------------------------------------------------------
def get_min_rule16_percent() -> float:
    """Read rule16_min_comment_percent from magi_config.json with safe fallback.

    Returns:
        float: Configured minimum comment percentage, defaulting to 25.0 if
            missing, unreadable, non-numeric, boolean, or outside [0.0, 100.0].
    """
    # Step 1: Prefer ROOT_DIR/magi_config.json, falling back to magi.load_config().
    config_path = ROOT_DIR / "magi_config.json"
    raw_cfg: object
    if config_path.exists() and not config_path.is_symlink():
        try:
            raw_cfg = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw_cfg = {}
    else:
        raw_cfg = magi.load_config()

    # Step 2: Validate the numeric threshold and fall back safely on bad values.
    if not isinstance(raw_cfg, dict):
        return DEFAULT_MIN_RULE16_PERCENT
    raw_val = raw_cfg.get("rule16_min_comment_percent", DEFAULT_MIN_RULE16_PERCENT)
    if isinstance(raw_val, bool):
        return DEFAULT_MIN_RULE16_PERCENT
    try:
        pct = float(raw_val)
    except (TypeError, ValueError):
        return DEFAULT_MIN_RULE16_PERCENT
    if not math.isfinite(pct) or pct < 0.0 or pct > 100.0:
        return DEFAULT_MIN_RULE16_PERCENT
    return pct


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
    # Return early for empty files so they do not divide by zero.
    if not non_empty_lines:
        return 100.0, True

    # Step 1: Check the top 25 lines for all four canonical Rule 16 header markers.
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
    min_percent = get_min_rule16_percent()
    for py_file in sorted(ROOT_DIR.rglob("*.py")):
        if py_file.is_symlink():
            continue
        if any(part in SKIP_DIRS for part in py_file.relative_to(ROOT_DIR).parts):
            continue
        pct, has_header = measure_rule16(py_file)
        rel = py_file.relative_to(ROOT_DIR).as_posix()
        if not has_header:
            failures.append(f"Rule 16 4-line header missing in {rel}")
        if pct < min_percent:
            failures.append(
                f"Rule 16 comment density too low in {rel}: {pct:.1f}% < {min_percent:.1f}%"
            )
    return failures


# ------------------------------------------------------------------------------
# Claim Collision, Handoff Budget, and PII/Secret Audits
# ------------------------------------------------------------------------------
def _paths_overlap_case_insensitive(path_a: str, path_b: str) -> bool:
    """Check case-insensitively whether two relative paths are identical or nested.

    Args:
        path_a: First relative path.
        path_b: Second relative path.

    Returns:
        bool: True if exact match or one is an ancestor directory of the other.
    """
    # Normalize slashes and casing so collisions are caught on Windows/macOS too.
    norm_a = path_a.replace("\\", "/").strip().rstrip("/").lower()
    norm_b = path_b.replace("\\", "/").strip().rstrip("/").lower()
    if not norm_a or not norm_b:
        return False
    return (
        norm_a == norm_b
        or norm_a.startswith(norm_b + "/")
        or norm_b.startswith(norm_a + "/")
    )


def _fresh_active_seat_ids() -> Set[str]:
    """Return lowercase seat IDs that are active, unblocked, and not idle-stale.

    Uses the same idle timeout cutoff as magi.reap_idle_seats() without mutating
    any seat files on disk.

    Returns:
        Set[str]: Lowercase seat_id strings for live, non-stale active seats.
    """
    # Read config safely to resolve the room's idle timeout window.
    config = magi.load_config()
    raw_timeout = config.get("idle_timeout_minutes", magi.DEFAULT_IDLE_TIMEOUT_MINUTES)
    try:
        limit_min = max(1, int(raw_timeout))
    except (TypeError, ValueError):
        # Fall back to the default timeout when config contains a non-integer value.
        limit_min = magi.DEFAULT_IDLE_TIMEOUT_MINUTES
    cutoff = magi.utc_now() - timedelta(minutes=limit_min)
    blocked = magi.load_blocked_handles()

    fresh_seats: Set[str] = set()
    for seat_id, presence in magi.iter_all_seats():
        # Skip released seats and blocked handles.
        if presence.get("status") != "active":
            continue
        handle = str(presence.get("handle", "")).lower()
        if handle in blocked:
            continue
        # Ignore stale seats past the room's idle timeout threshold.
        last_seen_raw = str(presence.get("last_seen") or presence.get("joined_at") or "")
        last_seen = magi.parse_iso(last_seen_raw)
        if last_seen is None or last_seen <= cutoff:
            continue
        fresh_seats.add(seat_id.lower())
    return fresh_seats


def check_claim_collisions() -> List[str]:
    """Detect overlapping non-expired file claims across different live seats.

    Compares paths and seat IDs case-insensitively and ignores both expired
    claims and claims belonging to stale (idle-timed-out) seats.

    Returns:
        List[str]: List of collision error messages.
    """
    failures: List[str] = []
    now = magi.utc_now()
    fresh_seats = _fresh_active_seat_ids()

    # Step 1: Filter active claims to exclude expired leases and stale seats.
    live_claims = []
    for claim in magi.collect_active_claims():
        seat_key = str(claim.get("seat_id", "")).lower()
        if seat_key not in fresh_seats:
            continue
        expires = magi.parse_iso(str(claim.get("expires_at", "")))
        if not expires or expires <= now:
            continue
        live_claims.append(claim)

    # Step 2: Check every cross-seat pair for case-insensitive path overlap.
    for idx, claim_a in enumerate(live_claims):
        seat_a = str(claim_a.get("seat_id", ""))
        path_a = str(claim_a.get("path", ""))
        for claim_b in live_claims[idx + 1 :]:
            seat_b = str(claim_b.get("seat_id", ""))
            path_b = str(claim_b.get("path", ""))
            if seat_a.lower() != seat_b.lower() and _paths_overlap_case_insensitive(
                path_a, path_b
            ):
                failures.append(
                    f"Claim collision: {seat_a} ({path_a}) vs {seat_b} ({path_b})"
                )
    return failures


def check_resource_collisions() -> List[str]:
    """Detect colliding non-expired resource reservations across live seats.

    Compares resource keys and seat IDs case-insensitively and ignores expired
    reservations and reservations belonging to stale (idle-timed-out) seats.

    Returns:
        List[str]: List of resource collision error messages.
    """
    failures: List[str] = []
    now = magi.utc_now()
    fresh_seats = _fresh_active_seat_ids()

    # Step 1: Filter active resource reservations to exclude expired leases and stale seats.
    live_resources = []
    for res in magi.collect_active_resources():
        seat_key = str(res.get("seat_id", "")).lower()
        if seat_key not in fresh_seats:
            continue
        expires = magi.parse_iso(str(res.get("expires_at", "")))
        if not expires or expires <= now:
            continue
        live_resources.append(res)

    # Step 2: Check every cross-seat pair for case-insensitive exact key collisions.
    for idx, res_a in enumerate(live_resources):
        seat_a = str(res_a.get("seat_id", ""))
        key_a = str(res_a.get("key", "")).strip().lower()
        for res_b in live_resources[idx + 1 :]:
            seat_b = str(res_b.get("seat_id", ""))
            key_b = str(res_b.get("key", "")).strip().lower()
            if seat_a.lower() != seat_b.lower() and key_a and key_a == key_b:
                failures.append(
                    f"Resource collision: {seat_a} ({key_a}) vs {seat_b} ({key_b})"
                )
    return failures


def check_handoff_budget() -> List[str]:
    """Verify MASTER_HANDOFF.md stays within the 300-word Pillar 5 limit.

    Returns:
        List[str]: Failure list if MASTER_HANDOFF.md exceeds word budget.
    """
    handoff = ROOT_DIR / "MASTER_HANDOFF.md"
    if not handoff.exists() or handoff.is_symlink():
        return []
    words = handoff.read_text(encoding="utf-8", errors="replace").split()
    if len(words) > MAX_HANDOFF_WORDS:
        return [
            f"MASTER_HANDOFF.md has {len(words)} words (limit: {MAX_HANDOFF_WORDS})."
        ]
    return []


def _should_scan_file(file_path: Path) -> bool:
    """Determine whether a regular file should be audited for PII and secrets.

    Args:
        file_path: Candidate file path inside ROOT_DIR.

    Returns:
        bool: True if the file matches scanned extensions, .env* names, or is extensionless.
    """
    lower_name = file_path.name.lower()
    suffix = file_path.suffix.lower()
    if suffix in SCANNED_EXTENSIONS:
        return True
    if lower_name == ".env" or lower_name.startswith(".env."):
        return True
    # Include extensionless text files (e.g., Makefile, STOP, .gitignore).
    return suffix == ""


def _find_first_match_line(
    rule_name: str, pattern: re.Pattern[str], content: str
) -> Optional[int]:
    """Evaluate a single pattern and return the 1-based line number of the first hit.

    Honors explicit placeholder allowlists and never returns the matched literal.

    Args:
        rule_name: Pattern rule identifier.
        pattern: Compiled regular expression to evaluate.
        content: Text content read from the target file.

    Returns:
        Optional[int]: 1-based line number of the first real match, or None.
    """
    # Check email matches against explicit placeholder/noreply allowlist domains.
    if rule_name == "email_address":
        for match in pattern.finditer(content):
            domain = match.group(1).lower()
            if domain in IGNORED_EMAIL_DOMAINS:
                continue
            if any(domain.endswith("." + ignored) for ignored in IGNORED_EMAIL_DOMAINS):
                continue
            return content.count("\n", 0, match.start()) + 1
        return None

    # Check private/Tailscale IPv4 matches while explicitly ignoring loopback/unspecified IPs.
    if rule_name == "private_or_tailscale_ip":
        for match in pattern.finditer(content):
            if match.group(1) not in IGNORED_IPS:
                return content.count("\n", 0, match.start()) + 1
        return None

    # All other patterns fail closed on any match.
    hit = pattern.search(content)
    if hit is None:
        return None
    return content.count("\n", 0, hit.start()) + 1


def _match_has_real_finding(label: str, pattern: re.Pattern[str], content: str) -> bool:
    """Evaluate a single pattern while honoring explicit safe allowlists.

    Args:
        label: Pattern identifier name.
        pattern: Compiled regular expression to evaluate.
        content: Text content read from the target file.

    Returns:
        bool: True if at least one non-allowlisted match is present.
    """
    return _find_first_match_line(label, pattern, content) is not None


def audit_redacted_patterns() -> List[str]:
    """Scan MAGI_1 files for symlinks and disallowed patterns (fail-closed, redacted).

    Reports any symlink found inside ROOT_DIR (outside .git and .magi_local),
    caps per-file reads at 2 MiB to prevent OOM, and emits only safe redacted
    metadata (relative path, rule name, and 1-based line number).

    Returns:
        List[str]: List of redacted finding descriptions (empty if clean).
    """
    findings: List[str] = []

    # Step 1: Walk ROOT_DIR without following symlinks so every symlink is caught.
    for dirpath, dirnames, filenames in os.walk(ROOT_DIR, followlinks=False):
        current_dir = Path(dirpath)
        dirnames.sort()
        filenames.sort()

        # Step 2: Audit subdirectories for symlinks and prune skipped trees.
        kept_dirs: List[str] = []
        for dname in dirnames:
            sub_path = current_dir / dname
            rel_dir = sub_path.relative_to(ROOT_DIR).as_posix()
            if dname in SYMLINK_EXEMPT_DIRS:
                continue
            if sub_path.is_symlink():
                findings.append(f"Symlink detected inside MAGI_1: {rel_dir}")
                continue
            if dname in SKIP_DIRS:
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        # Step 3: Audit files for symlinks, then scan eligible text files up to 2 MiB.
        for fname in filenames:
            file_path = current_dir / fname
            rel = file_path.relative_to(ROOT_DIR).as_posix()
            if file_path.is_symlink():
                findings.append(f"Symlink detected inside MAGI_1: {rel}")
                continue
            if not file_path.is_file() or not _should_scan_file(file_path):
                continue
            try:
                with open(file_path, "rb") as handle:
                    raw_bytes = handle.read(MAX_SCAN_BYTES)
            except OSError as exc:
                findings.append(f"Unreadable file in MAGI_1 ({rel}): {type(exc).__name__}")
                continue
            content = raw_bytes.decode("utf-8", errors="replace")
            for rule_name, pattern in PII_PATTERNS:
                line_no = _find_first_match_line(rule_name, pattern, content)
                if line_no is not None:
                    findings.append(
                        f"Redacted pattern '{rule_name}' detected in {rel}:{line_no}"
                    )
    return findings


def check_pii_and_secrets() -> List[str]:
    """Backwards-compatible alias for audit_redacted_patterns().

    Returns:
        List[str]: List of redacted finding descriptions (empty if clean).
    """
    return audit_redacted_patterns()


# ------------------------------------------------------------------------------
# Threat Heuristics & Optional YARA CLI Audit
# ------------------------------------------------------------------------------
def _has_disguised_double_extension(file_path: Path) -> bool:
    """Return True if a filename ends with a lure extension plus an executable suffix.

    Args:
        file_path: File path to inspect.

    Returns:
        bool: True for patterns like '.pdf.exe', '.md.sh', '.txt.bat', '.png.scr'.
    """
    # Require at least two suffixes so normal single-extension files pass quickly.
    suffixes = [sfx.lower() for sfx in file_path.suffixes]
    if len(suffixes) < 2:
        return False
    return suffixes[-2] in DOUBLE_EXT_LURES and suffixes[-1] in DOUBLE_EXT_EXECS


def _detect_binary_magic(raw_bytes: bytes) -> Optional[str]:
    """Inspect leading bytes for ELF, PE, or Mach-O executable headers.

    Args:
        raw_bytes: Raw file prefix bytes.

    Returns:
        Optional[str]: Executable format label if detected, otherwise None.
    """
    # Check ELF magic bytes at offset 0.
    if raw_bytes.startswith(ELF_MAGIC):
        return "ELF executable"
    # Check Windows PE header (MZ at offset 0 plus PE\\0\\0 within header region).
    if raw_bytes.startswith(PE_DOS_MAGIC) and PE_NT_SIGNATURE in raw_bytes[:4096]:
        return "PE executable"
    # Check 32-bit and 64-bit Mach-O magic headers at offset 0.
    if raw_bytes.startswith(MACHO_MAGICS):
        return "Mach-O executable"
    return None


def _run_optional_yara_scan(base_dir: Path, target_dir: Path) -> List[str]:
    """Run the system yara CLI against a room directory when available.

    Args:
        base_dir: Room root directory containing security/magi_rules.yar.
        target_dir: Existing subdirectory to scan recursively.

    Returns:
        List[str]: List of YARA rule hit or execution error messages.
    """
    # Step 1: Verify both the yara binary and the room ruleset exist.
    yara_bin = shutil.which("yara")
    rules_path = base_dir / "security" / "magi_rules.yar"
    if not yara_bin or not rules_path.is_file() or rules_path.is_symlink():
        return []

    # Step 2: Execute yara recursively with a bounded 15-second timeout.
    try:
        proc = subprocess.run(
            [yara_bin, "-r", str(rules_path), str(target_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=YARA_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        rel_dir = target_dir.relative_to(base_dir).as_posix()
        return [f"YARA scan timed out after {YARA_TIMEOUT_SECONDS}s in {rel_dir}"]
    except OSError as exc:
        rel_dir = target_dir.relative_to(base_dir).as_posix()
        return [f"YARA scan failed to execute in {rel_dir}: {exc}"]

    # Step 3: Fail closed on YARA syntax/runtime errors and collect rule hits.
    findings: List[str] = []
    if proc.returncode != 0:
        err_msg = proc.stderr.strip() or f"exit code {proc.returncode}"
        findings.append(f"YARA CLI error: {err_msg}")
        return findings

    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        rule_name = parts[0]
        raw_match_path = parts[1] if len(parts) > 1 else str(target_dir)
        try:
            match_rel = Path(raw_match_path).resolve().relative_to(base_dir.resolve())
            if any(seg in THREAT_SKIP_DIRS for seg in match_rel.parts):
                continue
            display_path = match_rel.as_posix()
        except ValueError:
            display_path = raw_match_path
        findings.append(f"YARA rule '{rule_name}' matched in {display_path}")
    return findings


def check_threats_and_yara(root_dir: Optional[Path] = None) -> List[str]:
    """Audit room content directories for binaries, droppers, and YARA hits.

    Scans workspace/, shared/, candidates/, and plans/ (when present) using a
    built-in zero-dependency heuristic scanner plus optional system yara CLI.

    Args:
        root_dir: Optional override for the MAGI_1 root directory (defaults to ROOT_DIR).

    Returns:
        List[str]: List of threat findings (empty if clean).
    """
    base_dir = root_dir if root_dir is not None else ROOT_DIR
    failures: List[str] = []

    # Step 1: Iterate over each room content directory if it exists and is safe.
    for dir_name in THREAT_SCAN_DIRS:
        target_dir = base_dir / dir_name
        if not target_dir.exists() or target_dir.is_symlink() or not target_dir.is_dir():
            continue

        # Step 2: Walk files without following symlinks and apply built-in heuristics.
        for dirpath, dirnames, filenames in os.walk(target_dir, followlinks=False):
            current_dir = Path(dirpath)
            dirnames.sort()
            filenames.sort()
            dirnames[:] = [
                dname
                for dname in dirnames
                if dname not in THREAT_SKIP_DIRS and not (current_dir / dname).is_symlink()
            ]

            for fname in filenames:
                file_path = current_dir / fname
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                rel = file_path.relative_to(base_dir).as_posix()

                # Check for disguised double extensions (e.g., notes.pdf.exe).
                if _has_disguised_double_extension(file_path):
                    failures.append(f"Disguised double-extension file detected in {rel}")

                # Read up to MAX_SCAN_BYTES once for both magic-byte and text scans.
                try:
                    with open(file_path, "rb") as handle:
                        raw_bytes = handle.read(MAX_SCAN_BYTES)
                except OSError as exc:
                    failures.append(f"Unreadable file during threat scan ({rel}): {exc}")
                    continue

                # Check binary executable magic headers.
                binary_kind = _detect_binary_magic(raw_bytes)
                if binary_kind is not None:
                    failures.append(f"Binary {binary_kind} detected in {rel}")
                    continue

                # Check text-based dropper, reverse-shell, and credential heuristics.
                content = raw_bytes.decode("utf-8", errors="replace")
                for label, pattern in THREAT_PATTERNS:
                    if pattern.search(content):
                        failures.append(f"Threat heuristic '{label}' detected in {rel}")

        # Step 3: Run optional system yara CLI scan over the same target directory.
        failures.extend(_run_optional_yara_scan(base_dir, target_dir))

    return failures


def check_ddd_boundaries(root_dir: Optional[Path] = None) -> List[str]:
    """Run ddd_guard.py when ddd_contexts.json exists; fail closed on exit code 2.

    When no ``ddd_contexts.json`` manifest is present, passes cleanly so rooms
    without bounded-context manifests are unaffected. When a manifest exists,
    invokes ``ddd_guard.py --root <base_dir> --json`` and surfaces all boundary
    violations or manifest errors.

    Args:
        root_dir: Optional override for the MAGI_1 root directory (defaults to ROOT_DIR).

    Returns:
        List[str]: List of DDD boundary violation or error messages (empty if clean).
    """
    base_dir = root_dir if root_dir is not None else ROOT_DIR
    manifest_path = base_dir / "ddd_contexts.json"

    # Step 1: Reject symlinked manifest files fail-closed; skip cleanly if absent.
    if manifest_path.is_symlink():
        return ["Symlink detected at ddd_contexts.json (fail-closed)."]
    if not manifest_path.exists():
        return []

    # Step 2: Locate ddd_guard.py safely without following symlinks.
    guard_script = base_dir / "ddd_guard.py"
    if not guard_script.exists():
        guard_script = Path(__file__).resolve().parent / "ddd_guard.py"
    if guard_script.is_symlink() or not guard_script.is_file():
        return ["DDD guard script (ddd_guard.py) is missing or symlinked."]

    # Step 3: Execute ddd_guard.py in a contained subprocess with a 30s timeout.
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(guard_script), "--root", str(base_dir), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ["DDD boundary check timed out after 30s."]
    except OSError as exc:
        return [f"DDD boundary check failed to execute: {exc}"]

    # Step 4: Exit 0 passes; exit 2 (or any non-zero) fails closed with details.
    if proc.returncode == 0:
        return []

    failures: List[str] = []
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, TypeError):
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        return [f"DDD guard failed (exit {proc.returncode}): {detail}"]

    if isinstance(payload, dict):
        violations = payload.get("violations")
        if isinstance(violations, list) and violations:
            for item in violations:
                if isinstance(item, dict):
                    kind = str(item.get("kind", "violation"))
                    msg = str(item.get("message", ""))
                    failures.append(f"[{kind}] {msg}")
        elif payload.get("error"):
            failures.append(f"DDD manifest error: {payload['error']}")
    if not failures:
        failures.append(f"DDD guard failed with exit code {proc.returncode}.")
    return failures


def run_unit_tests() -> Tuple[bool, str]:
    """Execute the MAGI_1 stdlib unittest suite with explicit UTF-8 decoding.

    Returns:
        Tuple[bool, str]: (passed, summary_output).
    """
    # Step 1: Discover and run the unittest suite with explicit UTF-8 decoding.
    tests_dir = ROOT_DIR / "tests"
    if not tests_dir.exists():
        return True, "No tests/ directory found."
    # Use encoding='utf-8' with errors='replace' for cross-platform Windows/Linux safety.
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(tests_dir), "-v"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    # Combine stdout and stderr so failure tracebacks are always visible.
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

    # Step 1: Collect failures across all static, security, and protocol checks.
    all_failures: Dict[str, List[str]] = {
        "Rule 16": check_rule16_all(),
        "Claim Collisions": check_claim_collisions(),
        "Resource Collisions": check_resource_collisions(),
        "Handoff Budget": check_handoff_budget(),
        "PII & Secrets": audit_redacted_patterns(),
        "Threats & YARA": check_threats_and_yara(),
        "DDD Boundaries": check_ddd_boundaries(),
    }

    # Inform CLI users when optional system yara or ddd_contexts.json is absent.
    if shutil.which("yara") is None:
        print("[INFO] Optional 'yara' CLI not found; using built-in heuristic threat scanner.")
    if not (ROOT_DIR / "ddd_contexts.json").exists():
        print("[INFO] No ddd_contexts.json manifest configured; DDD Boundaries gate passed (no_manifest).")

    # Step 2: Run unit tests unless explicitly skipped, always reporting gate status.
    test_ok = True
    test_out = ""
    if not args.skip_tests:
        test_ok, test_out = run_unit_tests()
        all_failures["Unit Tests"] = (
            [] if test_ok else ["Unit tests failed (see output below)."]
        )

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
