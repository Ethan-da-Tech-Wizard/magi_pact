#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - PERSONAL MULTI-DEVICE AI FLEET ENGINE (32 SEATS, ZERO PII)
# ==============================================================================
# PROGRAM:       magi_0/magi.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       PII-scrubbed, zero-dependency, cross-platform CLI for running a
#                personal multi-device AI fleet (seats 1-32, first-come-first-served,
#                no orchestrator). Each seat writes strictly to comms/agentN/
#                so Syncthing or Git never hits write conflicts across your machines.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial scrubbed MAGI_0 public template conforming to Rule 16.
#   2026-12-04  Magi 2  Hardened symlink chains, path traversal, inbox sanitization,
#                       read-only who, constant-time token compare, and JSON resilience.
#   2026-12-05  Magi 2  Split exact-root return before startswith() containment guard
#                       in _require_contained_path and has_symlink_in_chain for CodeQL.
#   2026-12-07  Magi 2  Added solo-essential commands (claims, unclaim, room, doctor)
#                       and Robot CLI --json output parity across read commands.
#   2026-12-07  Magi 5  Added shared non-file resource reservations, atomic monotonic
#                       sequences (O_CREAT|O_EXCL lockfile), and unified doctor/JSON.
# ==============================================================================

"""MAGI_0: Personal 32-seat multi-device AI fleet CLI (stdlib-only, zero PII).

Architecture & Concurrency:
    Directory layout:
        - comms/agentN/ (synced): Per-seat state owned by seat N (1..32):
          presence.json, outbox.jsonl, claims.json, and cursor.json.
        - comms/STOP (synced): Fleet-wide emergency brake halting mutating commands.
        - .magi_local/ (local-only, 0o700, gitignored/stignored): Private per-seat
          session tokens (seat_N.session.json, 0o600) and current_seat.json pointer.

    Single-writer-per-seat-dir model:
        Each active seat writes exclusively inside its own comms/agentN/ directory
        and treats all other seats' directories as strictly read-only. This isolates
        writes per machine so Syncthing or Git sync never encounters multi-writer
        file conflicts across personal devices.

    Atomic os.replace() + retry vs. fcntl.flock:
        State files are written to a unique sibling temp file, fsync'd, and swapped
        via os.replace() with linear backoff retry (_replace_with_retry). Advisory
        POSIX locks (fcntl.flock) are intentionally avoided because they are
        unavailable on Windows and do not propagate across Syncthing/Git boundaries,
        whereas atomic replace prevents torn reads on all platforms and tolerates
        transient Windows file-handle locks.

    Known TOCTOU boundaries:
        Without a central lock server, check-then-act windows exist on:
        - sit: Two unsynced devices could pick the same open seat simultaneously.
        - claim: Two seats could check collect_active_claims() before either writes.
        - reap: A reap sweep could release a stale seat just as it sends a heartbeat.
        These are expected trade-offs of a zero-orchestrator synced filesystem bus
        and are surfaced on the next sync/poll or check_magi0.py audit.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# ------------------------------------------------------------------------------
# Constants & Canonical Paths
# ------------------------------------------------------------------------------
# All paths are resolved relative to this script for full portability.
ROOT_DIR: Path = Path(__file__).resolve().parent
COMMS_DIR: Path = ROOT_DIR / "comms"
LOCAL_DIR: Path = ROOT_DIR / ".magi_local"
STOP_FILE: Path = COMMS_DIR / "STOP"

# Fixed 32-seat personal fleet grid (strictly first-come, first-served; no orchestrator).
SEAT_NUMBERS: Tuple[int, ...] = tuple(range(1, 33))

# Mandatory 2-hour (120-minute) inactivity timeout before automatic force-leave.
IDLE_TIMEOUT_MINUTES: int = 120

# Claim and resource reservation TTL bounds in minutes (1m min, 24h max, 60m default).
DEFAULT_CLAIM_TTL_MINUTES: int = 60
MIN_CLAIM_TTL_MINUTES: int = 1
MAX_CLAIM_TTL_MINUTES: int = 1440

# Non-file resource key pattern (e.g. port:5432, migration:0042, db:test_users).
SAFE_RESOURCE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.:/-]{0,63}$")

# Atomic monotonic sequence lockfile and formatting bounds (cross-platform stdlib).
SEQUENCE_LOCK_TIMEOUT_SEC: float = 5.0
SEQUENCE_LOCK_STALE_SEC: float = 30.0
MAX_SEQUENCE_ALLOCATIONS_HISTORY: int = 50
MAX_SEQUENCE_WIDTH: int = 16

# Hard read size caps to prevent memory exhaustion on corrupted or hostile files.
MAX_OUTBOX_BYTES: int = 10 * 1024 * 1024
MAX_JSON_BYTES: int = 2 * 1024 * 1024

# Valid message packet kinds for peer-to-peer fleet communication.
VALID_KINDS: Set[str] = {
    "proposal",
    "claim",
    "result",
    "review",
    "question",
    "blocked",
    "heartbeat",
    "handoff",
}

# Protected top-level directories that may never be claimed by peer agents.
SENSITIVE_PREFIXES: Set[str] = {".magi_local", ".git", "comms"}

MAX_MESSAGE_CHARS: int = 2000
SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# Terminal and Unicode display sanitization patterns (C0/C1 control chars, bidi).
# ANSI/OSC escape sequences are stripped in linear O(N) time by _strip_ansi_osc_linear().
CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
BIDI_CHARS_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")


# ------------------------------------------------------------------------------
# Utility Helpers (Time, Symlink Safety, Atomic JSON, Display Sanitization)
# ------------------------------------------------------------------------------
def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime.

    Returns:
        datetime: Current UTC time.
    """
    return datetime.now(timezone.utc)


def utc_iso(dt: Optional[datetime] = None) -> str:
    """Format a UTC datetime as an ISO-8601 string with trailing Z.

    Args:
        dt: Optional datetime; defaults to current UTC time.

    Returns:
        str: ISO-8601 UTC timestamp string.
    """
    return (dt or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a UTC datetime.

    Args:
        value: ISO-8601 timestamp string.

    Returns:
        Optional[datetime]: Parsed datetime, or None if invalid.
    """
    try:
        cleaned = value.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        return datetime.fromisoformat(cleaned).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def sanitize_slug(raw: str, label: str = "value") -> str:
    """Normalize a CLI or host label into a safe lowercase slug.

    Args:
        raw: Raw string input.
        label: Field label used in error messages.

    Returns:
        str: Safe slug string.

    Raises:
        SystemExit: If the normalized slug is empty or violates SAFE_SLUG_RE.
    """
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    if not slug or not SAFE_SLUG_RE.match(slug):
        raise SystemExit(f"Error: invalid {label} '{raw}'.")
    return slug


def _strip_ansi_osc_linear(text: str) -> str:
    """Strip ANSI CSI, OSC, and 2-byte ESC sequences in strict linear O(N) time.

    Replaces regex-based escape stripping with a single-pass scanner so
    polynomial-time ReDoS is mathematically impossible on untrusted peer text.

    Args:
        text: Untrusted string that may contain terminal escape sequences.

    Returns:
        str: String with ANSI/OSC/2-byte ESC sequences removed.
    """
    if "\x1b" not in text:
        return text
    out: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch != "\x1b":
            out.append(ch)
            i += 1
            continue
        # Step 1: Handle OSC sequence: ESC ] ... (BEL | ESC \)
        if i + 1 < n and text[i + 1] == "]":
            j = i + 2
            while j < n and text[j] not in ("\x07", "\x1b"):
                j += 1
            if j < n and text[j] == "\x07":
                i = j + 1
                continue
            if j + 1 < n and text[j] == "\x1b" and text[j + 1] == "\\":
                i = j + 2
                continue
            # Unterminated OSC: strip the 2-byte ESC ] introducer.
            i += 2
            continue
        # Step 2: Handle CSI sequence: ESC [ [0-?]* [ -/]* [@-~]
        if i + 1 < n and text[i + 1] == "[":
            j = i + 2
            while j < n and 0x30 <= ord(text[j]) <= 0x3F:
                j += 1
            while j < n and 0x20 <= ord(text[j]) <= 0x2F:
                j += 1
            if j < n and 0x40 <= ord(text[j]) <= 0x7E:
                i = j + 1
                continue
            # Unterminated CSI: drop ESC byte so downstream control filter matches.
            i += 1
            continue
        # Step 3: Handle 2-byte ESC sequence: ESC [@-Z\-_]
        if i + 1 < n:
            nxt = ord(text[i + 1])
            if (0x40 <= nxt <= 0x5A) or (0x5C <= nxt <= 0x5F):
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def sanitize_display_text(text: str, max_chars: Optional[int] = None) -> str:
    """Strip terminal escape sequences, control characters, and Unicode bidi overrides.

    Preserves newline ('\\n') and tab ('\\t') for readable multi-line messages while
    blocking ANSI/OSC injection, C0/C1 control codes, and Trojan Source bidi chars.

    Args:
        text: Untrusted peer text to sanitize before terminal output.
        max_chars: Optional maximum length cap after sanitization.

    Returns:
        str: Sanitized plain text safe for terminal display.
    """
    cleaned = _strip_ansi_osc_linear(str(text))
    cleaned = CTRL_CHARS_RE.sub("", cleaned)
    cleaned = BIDI_CHARS_RE.sub("", cleaned)
    if max_chars is not None and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
    return cleaned


def normalize_resource_key(raw: str) -> str:
    """Normalize and validate a named non-file resource key.

    Supports logical shared resources outside files such as 'port:5432',
    'migration:0042', 'db:test_users', and 'env:staging'. Rejects control
    characters, path traversal ('..'), and leading/trailing slashes.

    Args:
        raw: Raw user-supplied resource key string.

    Returns:
        str: Lowercase, stripped, validated resource key.

    Raises:
        SystemExit: If the key is empty, contains disallowed patterns, or fails regex.
    """
    # Step 1: Reject non-string inputs and embedded C0/C1 control characters before strip.
    if not isinstance(raw, str) or any(
        ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in raw
    ):
        raise SystemExit(
            f"Error: invalid resource key '{sanitize_display_text(str(raw))}'. "
            "Control characters are not allowed."
        )
    # Step 2: Normalize whitespace and case, then reject traversal and bad slashes.
    key = raw.strip().lower()
    if (
        not key
        or ".." in key
        or key.startswith("/")
        or key.endswith("/")
        or not SAFE_RESOURCE_KEY_RE.match(key)
    ):
        raise SystemExit(
            f"Error: invalid resource key '{sanitize_display_text(raw)}'. "
            "Use 1-64 lowercase chars matching [a-z0-9][a-z0-9_.:/-]* "
            "without '..' or leading/trailing '/'."
        )
    return key


def scope_resource_key(raw: str, host_label: str, local: bool) -> str:
    """Normalize a resource key and optionally scope it to a single host machine.

    When ``local`` is True, prefixes the key with ``host:<host_slug>:`` (unless
    already prefixed for that host) so machine-local resources such as a shared
    local database stack or booted emulator/simulator enforce one holder per
    machine without blocking seats on other machines.

    Args:
        raw: Raw user-supplied resource key string.
        host_label: Host slug recorded in the active seat's presence.json.
        local: Whether to scope the key to the calling seat's host machine.

    Returns:
        str: Validated global or host-scoped resource key.
    """
    # Step 1: Validate the base resource key before applying optional host scoping.
    base_key = normalize_resource_key(raw)
    if not local:
        return base_key
    # Step 2: Scrub the host label into a safe lowercase slug (fallback: workstation).
    raw_host = str(host_label or "workstation").strip().lower()
    host_slug = re.sub(r"[^a-z0-9_-]+", "-", raw_host).strip("-") or "workstation"
    prefix = f"host:{host_slug}:"
    if base_key.startswith(prefix):
        return base_key
    # Step 3: Re-validate the combined host-scoped key against SAFE_RESOURCE_KEY_RE.
    return normalize_resource_key(f"{prefix}{base_key}")


def _remove_seat_resources(
    seat_num: int,
    presence: Dict[str, Any],
    keys: List[str],
) -> List[str]:
    """Remove specific resource keys from THIS seat's resources.json atomically.

    Preserves any other active reservations held by the same seat and refreshes
    the seat's presence heartbeat.

    Args:
        seat_num: Seat number 1..32.
        presence: Verified presence.json dictionary for this seat.
        keys: Normalized resource keys to release.

    Returns:
        List[str]: Keys that were actually removed from resources.json.
    """
    # Step 1: Validate resources.json containment and symlink safety.
    sdir = seat_dir(seat_num)
    res_path = _require_contained_path(sdir / "resources.json", ROOT_DIR)
    assert_no_symlink_in_chain(res_path, ROOT_DIR)
    target_set = {k.strip().lower() for k in keys if k}
    # Step 2: Filter out only the targeted keys so unrelated reservations survive.
    current = read_json_safe(res_path)
    raw_items = current.get("resources") if isinstance(current, dict) else []
    items = (
        [r for r in raw_items if isinstance(r, dict)]
        if isinstance(raw_items, list)
        else []
    )
    removed: List[str] = []
    remaining: List[Dict[str, Any]] = []
    for item in items:
        item_key = str(item.get("key", "")).strip().lower()
        if item_key in target_set:
            removed.append(item_key)
        else:
            remaining.append(item)
    # Step 3: Atomically persist updated resources.json and refresh heartbeat.
    atomic_write_json(res_path, {"seat": seat_num, "resources": remaining})
    presence["last_seen"] = utc_iso()
    atomic_write_json(sdir / "presence.json", presence)
    return removed


def _sequences_dir() -> Path:
    """Return the validated directory for atomic monotonic sequence files.

    Resolves dynamically from COMMS_DIR so unit tests that monkeypatch
    COMMS_DIR automatically isolate sequence storage.

    Returns:
        Path: Validated Path to comms/sequences inside ROOT_DIR.
    """
    # Step 1: Build comms/sequences dynamically and verify root containment.
    seq_dir = _require_contained_path(COMMS_DIR / "sequences", ROOT_DIR)
    # Step 2: Reject any symlink in the directory chain before callers use it.
    assert_no_symlink_in_chain(seq_dir, ROOT_DIR)
    return seq_dir


def _require_contained_path(path: Path, root: Optional[Path] = None) -> Path:
    """Validate and return a normalized path strictly contained within root.

    Uses os.path.normpath(os.path.abspath(...)) plus prefix verification so
    lexical traversal cannot escape root, while intentionally not resolving
    symlinks so downstream symlink-chain checks remain effective.

    Args:
        path: Candidate filesystem path to validate.
        root: Anchor directory; defaults to ROOT_DIR.

    Returns:
        Path: Normalized path guaranteed to lie at or beneath root.

    Raises:
        SystemExit: If the normalized target path escapes root.
    """
    base = root if root is not None else ROOT_DIR
    norm_root = os.path.normpath(os.path.abspath(str(base)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    # Return the untainted root boundary directly on exact match so the startswith()
    # containment guard strictly dominates return Path(norm_target) for static analysis.
    if norm_target == norm_root:
        return Path(norm_root)
    if not norm_target.startswith(norm_root + os.sep):
        raise SystemExit(
            f"Security error: path '{path}' escapes workspace root '{norm_root}'."
        )
    return Path(norm_target)


def _chmod_safe(path: Path, mode: int) -> None:
    """Apply POSIX file permissions best-effort (no-op if unsupported by OS).

    Args:
        path: Target file or directory path inside ROOT_DIR.
        mode: Octal permission bits (e.g., 0o700 or 0o600).
    """
    safe_path = _require_contained_path(path, ROOT_DIR)
    try:
        os.chmod(safe_path, mode)
    except OSError:
        # Windows or restricted filesystems may not support POSIX chmod bits.
        pass


def _replace_with_retry(
    src: Path, dst: Path, retries: int = 5, delay: float = 0.05
) -> None:
    """Atomically replace dst with src, retrying transient Windows file locks.

    Args:
        src: Temporary source file path inside ROOT_DIR.
        dst: Destination file path inside ROOT_DIR.
        retries: Maximum retry attempts on PermissionError.
        delay: Base sleep delay in seconds between retries.
    """
    safe_src = _require_contained_path(src, ROOT_DIR)
    safe_dst = _require_contained_path(dst, ROOT_DIR)
    for attempt in range(retries):
        try:
            os.replace(safe_src, safe_dst)
            return
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(delay * (attempt + 1))


def has_symlink_in_chain(path: Path, root: Optional[Path] = None) -> bool:
    """Return True if root, path, or any intermediate component is a symlink.

    Also returns True if path lexically escapes root.

    Args:
        path: Target path to inspect.
        root: Anchor directory; defaults to ROOT_DIR.

    Returns:
        bool: True if a symlink or root escape is detected.
    """
    base = root if root is not None else ROOT_DIR
    # Step 1: Enforce lexical containment before touching the filesystem.
    norm_root = os.path.normpath(os.path.abspath(str(base)))
    norm_target = os.path.normpath(os.path.abspath(str(path)))
    # Handle exact root match directly so the startswith() guard strictly dominates
    # subsequent Path(norm_target) filesystem checks for static analysis.
    if norm_target == norm_root:
        return Path(norm_root).is_symlink()
    if not norm_target.startswith(norm_root + os.sep):
        return True
    safe_base = Path(norm_root)
    safe_target = Path(norm_target)
    if safe_base.is_symlink() or safe_target.is_symlink():
        return True
    try:
        rel = safe_target.relative_to(safe_base)
    except ValueError:
        return True
    cur = safe_base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def assert_no_symlink_in_chain(path: Path, root: Optional[Path] = None) -> None:
    """Fail closed if root, path, or any intermediate directory is a symlink.

    Args:
        path: Target path to verify.
        root: Anchor directory; defaults to ROOT_DIR.

    Raises:
        SystemExit: If root, path, or any intermediate component is a symlink or escapes root.
    """
    base = root if root is not None else ROOT_DIR
    if has_symlink_in_chain(path, base):
        raise SystemExit(
            f"Security error: symlink or root escape detected in path '{path}'."
        )


def ensure_layout() -> None:
    """Ensure comms/ and private .magi_local/ (0o700) directories exist."""
    assert_no_symlink_in_chain(COMMS_DIR, ROOT_DIR)
    assert_no_symlink_in_chain(LOCAL_DIR, ROOT_DIR)
    COMMS_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    _chmod_safe(LOCAL_DIR, 0o700)


def seat_dir(seat_num: int) -> Path:
    """Return the canonical comms directory for seat N (comms/agentN).

    Args:
        seat_num: Seat number in range 1..32.

    Returns:
        Path: Path to comms/agent<N>.
    """
    if seat_num not in SEAT_NUMBERS:
        raise SystemExit(f"Error: seat must be between 1 and 32 (got {seat_num}).")
    return COMMS_DIR / f"agent{seat_num}"


def atomic_write_text(
    path: Path, text: str, mode: Optional[int] = None
) -> None:
    """Write UTF-8 text atomically with LF endings, symlink checks, and retry.

    Cleans up any orphaned temporary file if writing or replacing fails.

    Args:
        path: Target file path inside ROOT_DIR.
        text: Text content to write.
        mode: Optional POSIX permission mode applied before replace.
    """
    safe_path = _require_contained_path(path, ROOT_DIR)
    assert_no_symlink_in_chain(safe_path, ROOT_DIR)
    safe_parent = _require_contained_path(safe_path.parent, ROOT_DIR)
    safe_parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _require_contained_path(
        safe_path.with_suffix(f".{os.getpid()}.{secrets.token_hex(4)}.tmp"),
        ROOT_DIR,
    )
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            if mode is not None:
                _chmod_safe(tmp_path, mode)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp_path, safe_path)
    except BaseException:
        # Remove orphaned .tmp file on any I/O failure or interrupt.
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(
    path: Path, payload: Any, mode: Optional[int] = None
) -> None:
    """Write JSON atomically via temp file and os.replace(), rejecting symlinks.

    Args:
        path: Target file path.
        payload: JSON-serializable object.
        mode: Optional POSIX permission mode (e.g., 0o600 for private files).
    """
    safe_path = _require_contained_path(path, ROOT_DIR)
    assert_no_symlink_in_chain(safe_path, ROOT_DIR)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    atomic_write_text(safe_path, text, mode=mode)


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    """Append one JSON record to an outbox.jsonl file with fsync and symlink checks.

    Args:
        path: Outbox file path.
        record: Event dictionary.
    """
    safe_path = _require_contained_path(path, ROOT_DIR)
    assert_no_symlink_in_chain(safe_path, ROOT_DIR)
    safe_parent = _require_contained_path(safe_path.parent, ROOT_DIR)
    safe_parent.mkdir(parents=True, exist_ok=True)
    with open(safe_path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_json_safe(path: Path) -> Optional[Any]:
    """Read a JSON file safely, returning None if absent, oversized, invalid, or symlinked.

    Args:
        path: JSON file path.

    Returns:
        Optional[Any]: Parsed object or None.
    """
    if has_symlink_in_chain(path, ROOT_DIR):
        return None
    safe_path = _require_contained_path(path, ROOT_DIR)
    if not safe_path.exists():
        return None
    try:
        if safe_path.stat().st_size > MAX_JSON_BYTES:
            return None
        return json.loads(safe_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def normalize_rel_path(raw_path: str) -> str:
    """Normalize a relative workspace path and block traversal, symlinks, and protected dirs.

    Rejects empty strings, '.', '..', leading '/', Windows drive prefixes, null bytes,
    symlinked chains, and sensitive prefixes (.magi_local, .git, comms).

    Args:
        raw_path: User-supplied relative file path.

    Returns:
        str: Normalized POSIX relative path inside MAGI_0.

    Raises:
        SystemExit: If the path is empty, absolute, contains null bytes or traversal
            segments, targets a protected prefix, contains symlinks, or escapes ROOT_DIR.
    """
    if "\x00" in raw_path:
        raise SystemExit("Security error: path cannot contain null bytes.")
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        raise SystemExit("Error: path cannot be empty.")
    if cleaned.startswith("/") or WIN_DRIVE_RE.match(cleaned):
        raise SystemExit(
            f"Security error: path '{raw_path}' must be relative inside MAGI_0."
        )
    cleaned = cleaned.rstrip("/")
    if not cleaned:
        raise SystemExit("Error: path cannot be empty.")

    # Step 1: Reject empty, '.', or '..' path segments before resolution.
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SystemExit(
            f"Security error: path '{raw_path}' contains disallowed segment."
        )

    # Step 2: Block claims targeting protected control or repository directories.
    if parts[0].lower() in SENSITIVE_PREFIXES:
        raise SystemExit(
            f"Security error: path '{raw_path}' targets protected prefix '{parts[0]}'."
        )

    # Step 3: Verify no symlink exists anywhere in the path chain inside ROOT_DIR.
    candidate = ROOT_DIR.joinpath(*parts)
    assert_no_symlink_in_chain(candidate, ROOT_DIR)

    # Step 4: Confirm canonical resolved path stays strictly inside ROOT_DIR.
    resolved = candidate.resolve()
    try:
        rel = resolved.relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError as exc:
        raise SystemExit(f"Security error: path '{raw_path}' escapes MAGI_0.") from exc
    if not rel or rel == "." or rel.split("/")[0].lower() in SENSITIVE_PREFIXES:
        raise SystemExit(f"Security error: path '{raw_path}' is disallowed.")
    return rel


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Check case-insensitively if two normalized relative paths are identical or nested.

    Args:
        path_a: First relative path.
        path_b: Second relative path.

    Returns:
        bool: True if paths overlap on case-sensitive or case-insensitive filesystems.
    """
    a = path_a.replace("\\", "/").strip().rstrip("/").lower()
    b = path_b.replace("\\", "/").strip().rstrip("/").lower()
    if not a or not b:
        return False
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def check_stop_brake() -> None:
    """Fail closed if comms/STOP exists."""
    if STOP_FILE.exists() or STOP_FILE.is_symlink():
        raise SystemExit(
            "STOP ACTIVE: comms/STOP exists. Run 'python3 magi.py stop --clear' to resume."
        )


def is_seat_stale(
    presence: Dict[str, Any],
    now: Optional[datetime] = None,
    timeout_minutes: int = IDLE_TIMEOUT_MINUTES,
) -> bool:
    """Determine whether an active seat has exceeded the inactivity timeout.

    Args:
        presence: Parsed presence.json dictionary.
        now: Optional reference UTC datetime.
        timeout_minutes: Inactivity threshold in minutes.

    Returns:
        bool: True if the seat is active but stale (inactive >= timeout_minutes).
    """
    if presence.get("status") != "active":
        return False
    ref_now = now or utc_now()
    cutoff = ref_now - timedelta(minutes=max(1, int(timeout_minutes)))
    last_seen = parse_iso(
        str(presence.get("last_seen") or presence.get("joined_at") or "")
    )
    return last_seen is None or last_seen <= cutoff


# ------------------------------------------------------------------------------
# Local Session & Claim Helpers
# ------------------------------------------------------------------------------
def save_local_session(seat_num: int, token: str) -> None:
    """Store the private local connection token in .magi_local/ with 0o600 permissions.

    Args:
        seat_num: Seat number 1..32.
        token: Private 32-hex session token.
    """
    assert_no_symlink_in_chain(LOCAL_DIR, ROOT_DIR)
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    _chmod_safe(LOCAL_DIR, 0o700)
    atomic_write_json(
        LOCAL_DIR / f"seat_{seat_num}.session.json",
        {"seat": seat_num, "token": token, "saved_at": utc_iso()},
        mode=0o600,
    )
    atomic_write_json(
        LOCAL_DIR / "current_seat.json",
        {"seat": seat_num},
        mode=0o600,
    )


def resolve_local_seat(explicit_seat: Optional[int] = None) -> Tuple[int, str]:
    """Resolve the active local seat number and private token.

    Args:
        explicit_seat: Optional explicit seat number.

    Returns:
        Tuple[int, str]: (seat_num, token).
    """
    seat_num = explicit_seat
    if seat_num is None:
        pointer = read_json_safe(LOCAL_DIR / "current_seat.json")
        if isinstance(pointer, dict) and isinstance(pointer.get("seat"), int):
            seat_num = pointer["seat"]
    if seat_num is None:
        raise SystemExit("Error: no active local seat. Run 'python3 magi.py sit' first.")
    session = read_json_safe(LOCAL_DIR / f"seat_{seat_num}.session.json")
    if not isinstance(session, dict) or not session.get("token"):
        raise SystemExit(f"Error: missing local token for seat {seat_num}.")
    return seat_num, str(session["token"])


def verify_ownership(seat_num: int, token: str) -> Dict[str, Any]:
    """Verify seat_num is active and matches the caller's private token hash.

    Uses constant-time hmac.compare_digest() to prevent timing side-channels.

    Args:
        seat_num: Seat number 1..32.
        token: Local private token.

    Returns:
        Dict[str, Any]: The seat's presence.json dictionary.

    Raises:
        SystemExit: If the seat is not active or its SHA-256 token hash does not match.
    """
    presence = read_json_safe(seat_dir(seat_num) / "presence.json")
    if not isinstance(presence, dict) or presence.get("status") != "active":
        raise SystemExit(f"Error: seat {seat_num} is not active. Run 'python3 magi.py sit'.")
    actual_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expected_hash = presence.get("token_sha256")
    if not isinstance(expected_hash, str) or not hmac.compare_digest(
        expected_hash, actual_hash
    ):
        raise SystemExit(f"Error: token mismatch for seat {seat_num}.")
    return presence


def collect_active_claims() -> List[Dict[str, Any]]:
    """Aggregate all active, non-expired claims across non-stale seats 1..32.

    Ignores released seats, stale seats (>= 120m idle), expired claims, and
    malformed non-list/non-dict JSON entries.

    Returns:
        List[Dict[str, Any]]: Active claims across the personal fleet.
    """
    # Step 1: Capture a single UTC reference timestamp so staleness and TTL checks are consistent.
    now = utc_now()
    active: List[Dict[str, Any]] = []
    # Step 2: Scan every seat 1..32 read-only to gather live, unexpired claims.
    for num in SEAT_NUMBERS:
        sdir = seat_dir(num)
        presence = read_json_safe(sdir / "presence.json")
        # Skip unoccupied, released, or unreadable seats so abandoned claims cannot block peers.
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        # Treat stale seats' claims as inactive without mutating their files.
        if is_seat_stale(presence, now=now):
            continue
        claims = read_json_safe(sdir / "claims.json")
        if not isinstance(claims, dict):
            continue
        raw_claims = claims.get("claims")
        # Defensively ignore malformed claims.json payloads (e.g., corrupted sync or hand edits).
        if not isinstance(raw_claims, list):
            continue
        # Step 3: Filter out malformed or expired entries and tag each valid claim with its seat.
        for item in raw_claims:
            if not isinstance(item, dict):
                continue
            path_val = item.get("path")
            if not isinstance(path_val, str) or not path_val.strip():
                continue
            exp = parse_iso(str(item.get("expires_at", "")))
            if exp and exp > now:
                # Copy before annotating with seat number so caller mutations do not alias raw data.
                enriched = dict(item)
                enriched["seat"] = num
                active.append(enriched)
    return active


def collect_active_resources() -> List[Dict[str, Any]]:
    """Aggregate all active, non-expired resource reservations across seats 1..32.

    Read-only aggregation across comms/agent<N>/resources.json. Never mutates
    peer seat files; released seats, stale seats (>= 120m idle), expired TTLs,
    and malformed entries are ignored dynamically.

    Returns:
        List[Dict[str, Any]]: Active non-file resource reservation records.
    """
    # Step 1: Capture a single UTC timestamp so staleness and TTL checks agree.
    now = utc_now()
    active: List[Dict[str, Any]] = []
    # Step 2: Scan every seat 1..32 read-only to gather live resource leases.
    for num in SEAT_NUMBERS:
        sdir = seat_dir(num)
        presence = read_json_safe(sdir / "presence.json")
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        if is_seat_stale(presence, now=now):
            continue
        res_path = _require_contained_path(sdir / "resources.json", ROOT_DIR)
        res_data = read_json_safe(res_path)
        if not isinstance(res_data, dict):
            continue
        raw_resources = res_data.get("resources")
        if not isinstance(raw_resources, list):
            continue
        # Step 3: Filter out malformed or expired leases and attach seat number.
        for item in raw_resources:
            if not isinstance(item, dict):
                continue
            key_val = item.get("key")
            if not isinstance(key_val, str) or not key_val.strip():
                continue
            exp = parse_iso(str(item.get("expires_at", "")))
            if exp and exp > now:
                enriched = dict(item)
                enriched["seat"] = num
                active.append(enriched)
    return active


def _record_seat_resources(
    seat_num: int,
    presence: Dict[str, Any],
    keys: List[str],
    ttl_minutes: int,
    reason: str = "",
) -> List[Dict[str, Any]]:
    """Persist one or more resource reservations in THIS seat's resources.json.

    Preserves non-expired existing reservations on other keys, replaces any
    overlapping keys owned by this same seat with refreshed TTLs, and refreshes
    the seat's last_seen heartbeat.

    Args:
        seat_num: Verified local seat number (1..32).
        presence: Verified seat presence dictionary.
        keys: Validated, normalized resource keys to record.
        ttl_minutes: Reservation TTL in minutes (already validated in [1..1440]).
        reason: Optional sanitized reason string.

    Returns:
        List[Dict[str, Any]]: Newly created or refreshed reservation entries.
    """
    # Step 1: Validate resources.json path for containment and symlink safety.
    now = utc_now()
    expires = now + timedelta(minutes=ttl_minutes)
    sdir = seat_dir(seat_num)
    res_path = _require_contained_path(sdir / "resources.json", ROOT_DIR)
    assert_no_symlink_in_chain(res_path, ROOT_DIR)

    # Step 2: Retain still-valid existing reservations for keys not being refreshed.
    current = read_json_safe(res_path)
    items: List[Dict[str, Any]] = []
    key_set = set(keys)
    if isinstance(current, dict) and isinstance(current.get("resources"), list):
        for item in current["resources"]:
            if not isinstance(item, dict):
                continue
            exp = parse_iso(str(item.get("expires_at", "")))
            existing_key = str(item.get("key", "")).strip().lower()
            if exp and exp > now and existing_key and existing_key not in key_set:
                items.append(item)

    # Step 3: Append new/refreshed reservations and write atomically.
    now_iso = utc_iso(now)
    exp_iso = utc_iso(expires)
    created: List[Dict[str, Any]] = []
    for key in keys:
        entry: Dict[str, Any] = {
            "key": key,
            "reason": reason,
            "reserved_at": now_iso,
            "expires_at": exp_iso,
        }
        items.append(entry)
        created.append(entry)

    atomic_write_json(res_path, {"seat": seat_num, "resources": items})
    # Step 4: Refresh own last_seen timestamp so active holders stay live.
    presence["last_seen"] = now_iso
    atomic_write_json(sdir / "presence.json", presence)
    return created


def _acquire_sequence_lock(lock_path: Path, namespace: str) -> None:
    """Acquire an exclusive cross-platform lockfile with jittered retry/backoff.

    Uses atomic O_CREAT | O_EXCL creation so concurrent threads and processes
    serialize cleanly on Linux, macOS, and Windows without fcntl. Automatically
    reaps stale lockfiles older than SEQUENCE_LOCK_STALE_SEC (30s).

    Args:
        lock_path: Validated path to the namespace lockfile inside ROOT_DIR.
        namespace: Sanitized sequence namespace name for diagnostics.

    Raises:
        SystemExit: If the lock cannot be acquired within SEQUENCE_LOCK_TIMEOUT_SEC.
    """
    # Step 1: Validate lockfile path containment and symlink safety upfront.
    safe_lock = _require_contained_path(lock_path, ROOT_DIR)
    assert_no_symlink_in_chain(safe_lock, ROOT_DIR)
    deadline = time.monotonic() + SEQUENCE_LOCK_TIMEOUT_SEC

    # Step 2: Spin with jittered 10-50ms sleeps until exclusive lockfile is created.
    while True:
        assert_no_symlink_in_chain(safe_lock, ROOT_DIR)
        try:
            fd = os.open(
                str(safe_lock),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            try:
                # Write diagnostic PID/timestamp and close immediately for Windows unlink safety.
                payload = f"pid={os.getpid()} ts={utc_iso()}\n".encode("utf-8")
                os.write(fd, payload)
            finally:
                os.close(fd)
            return
        except FileExistsError:
            # Step 3: Check whether the existing lockfile is stale (> 30s old) and reap it.
            try:
                if safe_lock.exists() and not safe_lock.is_symlink():
                    age = time.time() - safe_lock.stat().st_mtime
                    if age > SEQUENCE_LOCK_STALE_SEC:
                        safe_lock.unlink(missing_ok=True)
                        continue
            except OSError:
                pass
            # Step 4: Fail closed on timeout; otherwise back off with jitter.
            if time.monotonic() >= deadline:
                raise SystemExit(
                    f"Error: timed out waiting for sequence lock on namespace '{namespace}'."
                )
            time.sleep(random.uniform(0.01, 0.05))


def _release_sequence_lock(lock_path: Path) -> None:
    """Release a sequence lockfile safely without following symlinks.

    Args:
        lock_path: Path to the namespace lockfile inside ROOT_DIR.
    """
    try:
        safe_lock = _require_contained_path(lock_path, ROOT_DIR)
        if not safe_lock.is_symlink():
            safe_lock.unlink(missing_ok=True)
    except OSError:
        pass


def allocate_next_sequence(
    namespace: str,
    seat_num: int,
    width: Optional[int] = None,
    start: Optional[int] = None,
    reason: str = "",
) -> Dict[str, Any]:
    """Atomically allocate the next monotonic integer in a named sequence.

    Serializes concurrent callers via an exclusive lockfile in comms/sequences/,
    persists updated state with atomic_write_json(), and retains the last 50
    allocation audit entries.

    Args:
        namespace: Raw sequence namespace string (validated via sanitize_slug).
        seat_num: Verified caller seat number (1..32).
        width: Optional zero-padding width in [0..16]; inherits prior width if None.
        start: Optional minimum starting integer (>= 0) for the allocation.
        reason: Optional sanitized reason string recorded in allocation history.

    Returns:
        Dict[str, Any]: Allocation record with namespace, value, formatted, width,
            seat, and allocated_at.
    """
    # Step 1: Validate namespace, width, and start bounds before touching disk.
    clean_ns = sanitize_slug(namespace, "sequence namespace")
    if width is not None and not (0 <= int(width) <= MAX_SEQUENCE_WIDTH):
        raise SystemExit(
            f"Error: --width must be between 0 and {MAX_SEQUENCE_WIDTH} (got {width})."
        )
    if start is not None and int(start) < 0:
        raise SystemExit(f"Error: --start must be >= 0 (got {start}).")

    # Step 2: Prepare and validate comms/sequences/, lockfile, and sequence JSON paths.
    seq_dir = _sequences_dir()
    seq_dir.mkdir(parents=True, exist_ok=True)
    lock_path = _require_contained_path(seq_dir / f".{clean_ns}.lock", ROOT_DIR)
    seq_path = _require_contained_path(seq_dir / f"{clean_ns}.json", ROOT_DIR)
    assert_no_symlink_in_chain(lock_path, ROOT_DIR)
    assert_no_symlink_in_chain(seq_path, ROOT_DIR)

    # Step 3: Acquire exclusive lockfile, compute monotonic value, and persist atomically.
    _acquire_sequence_lock(lock_path, clean_ns)
    try:
        assert_no_symlink_in_chain(seq_path, ROOT_DIR)
        existing = read_json_safe(seq_path)
        if isinstance(existing, dict) and isinstance(existing.get("value"), int):
            current_val = int(existing["value"])
            next_val = max(current_val + 1, int(start)) if start is not None else current_val + 1
            effective_width = (
                int(width)
                if width is not None
                else max(0, min(MAX_SEQUENCE_WIDTH, int(existing.get("width", 0))))
            )
            raw_allocs = existing.get("allocations")
            allocations = (
                [a for a in raw_allocs if isinstance(a, dict)]
                if isinstance(raw_allocs, list)
                else []
            )
        else:
            next_val = int(start) if start is not None else 1
            effective_width = int(width) if width is not None else 0
            allocations = []

        # Step 4: Format value, append history (capped at last 50), and save atomically.
        formatted = str(next_val).zfill(effective_width) if effective_width > 0 else str(next_val)
        now_iso = utc_iso()
        alloc_entry: Dict[str, Any] = {
            "value": next_val,
            "formatted": formatted,
            "seat": seat_num,
            "allocated_at": now_iso,
            "reason": reason,
        }
        allocations.append(alloc_entry)
        allocations = allocations[-MAX_SEQUENCE_ALLOCATIONS_HISTORY:]

        payload: Dict[str, Any] = {
            "namespace": clean_ns,
            "value": next_val,
            "width": effective_width,
            "updated_at": now_iso,
            "last_seat": seat_num,
            "allocations": allocations,
        }
        atomic_write_json(seq_path, payload)
        return {
            "namespace": clean_ns,
            "value": next_val,
            "formatted": formatted,
            "width": effective_width,
            "seat": seat_num,
            "allocated_at": now_iso,
        }
    finally:
        # Step 5: Always release the exclusive lockfile even on error.
        _release_sequence_lock(lock_path)


def list_sequence_states() -> List[Dict[str, Any]]:
    """Read all allocated sequence namespace records from comms/sequences/ (read-only).

    Returns:
        List[Dict[str, Any]]: Sorted list of sequence state summaries.
    """
    seq_dir = _sequences_dir()
    items: List[Dict[str, Any]] = []
    if not seq_dir.exists() or not seq_dir.is_dir():
        return items
    for entry in sorted(seq_dir.iterdir(), key=lambda p: p.name):
        # Skip lockfiles (leading dot), non-JSON files, and symlinks.
        if entry.name.startswith(".") or entry.suffix != ".json" or entry.is_symlink():
            continue
        safe_entry = _require_contained_path(entry, ROOT_DIR)
        data = read_json_safe(safe_entry)
        if not isinstance(data, dict) or not isinstance(data.get("value"), int):
            continue
        ns = str(data.get("namespace") or entry.stem)
        val = int(data["value"])
        width = max(0, min(MAX_SEQUENCE_WIDTH, int(data.get("width", 0))))
        fmt_cur = str(val).zfill(width) if width > 0 else str(val)
        fmt_next = str(val + 1).zfill(width) if width > 0 else str(val + 1)
        items.append(
            {
                "namespace": ns,
                "value": val,
                "next_value": val + 1,
                "formatted": fmt_cur,
                "next_formatted": fmt_next,
                "width": width,
                "updated_at": str(data.get("updated_at", "")),
                "last_seat": data.get("last_seat"),
            }
        )
    return items


def reap_idle_seats(timeout_minutes: int = IDLE_TIMEOUT_MINUTES) -> List[int]:
    """Force-release any MAGI_0 seat inactive for >= 2 hours (120 minutes).

    Clears stale file claims and non-file resource reservations on force-released
    seats so personal multi-device seating stays clean and organized.

    Args:
        timeout_minutes: Idle threshold in minutes (law default: 120).

    Returns:
        List[int]: Seat numbers that were force-released.
    """
    # Step 1: Compute the reference UTC timestamp for inactivity checks.
    now = utc_now()
    threshold = max(1, int(timeout_minutes))
    reaped: List[int] = []
    # Step 2: Check all 32 seats and force-release any active seat past the cutoff.
    for num in SEAT_NUMBERS:
        sdir = seat_dir(num)
        presence = read_json_safe(sdir / "presence.json")
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        if is_seat_stale(presence, now=now, timeout_minutes=threshold):
            presence["status"] = "released"
            presence["released_at"] = utc_iso(now)
            presence["release_reason"] = f"idle_timeout_{threshold}m"
            atomic_write_json(sdir / "presence.json", presence)
            atomic_write_json(sdir / "claims.json", {"seat": num, "claims": []})
            atomic_write_json(sdir / "resources.json", {"seat": num, "resources": []})
            reaped.append(num)
    return reaped


# ------------------------------------------------------------------------------
# Subcommands
# ------------------------------------------------------------------------------
def cmd_sit(args: argparse.Namespace) -> int:
    """Take the lowest open or stale seat (1-32) for this personal device.

    Args:
        args: Parsed CLI arguments (cli, host, seat, json).

    Returns:
        int: 0 on success.

    Raises:
        SystemExit: If comms/STOP is active, CLI/host slugs or seat numbers are invalid,
            all 32 seats (or the requested seat) are actively occupied, or a symlink is found.
    """
    # Step 1: Verify workspace layout, STOP brake, and sanitized caller identifiers.
    ensure_layout()
    check_stop_brake()
    cli_name = sanitize_slug(args.cli, "cli name")
    # Default host to generic 'workstation' so real machine hostnames never leak.
    raw_host = args.host.strip() if args.host else "workstation"
    host_label = sanitize_slug(raw_host, "host label")

    # Step 2: Choose requested seat or lowest open/stale seat in 1..32 (FCFS).
    now = utc_now()
    chosen: Optional[int] = None
    reclaimed_stale = False
    candidates = [args.seat] if args.seat else list(SEAT_NUMBERS)
    for num in candidates:
        p = read_json_safe(seat_dir(num) / "presence.json")
        if not isinstance(p, dict) or p.get("status") != "active":
            chosen = num
            break
        # Reclaim seats past the 2-hour idle timeout so abandoned sessions do not starve the grid.
        if is_seat_stale(p, now=now):
            chosen = num
            reclaimed_stale = True
            break
    if chosen is None:
        raise SystemExit(
            "Error: all 32 seats are currently active (or requested seat is occupied)."
        )

    # Step 3: Verify symlink safety, mint a fresh 128-bit session token, and publish only its hash.
    sdir = seat_dir(chosen)
    assert_no_symlink_in_chain(sdir, ROOT_DIR)
    sdir.mkdir(parents=True, exist_ok=True)
    # Keep the raw token strictly local in .magi_local/ while syncing only its SHA-256 digest.
    token = secrets.token_hex(16)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now_iso = utc_iso(now)
    payload = {
        "seat": chosen,
        "cli": cli_name,
        "host": host_label,
        "status": "active",
        "joined_at": now_iso,
        "last_seen": now_iso,
        "token_sha256": token_hash,
    }
    atomic_write_json(sdir / "presence.json", payload)
    claims_path = sdir / "claims.json"
    resources_path = sdir / "resources.json"
    # Reset claims and resources when taking over a stale seat so prior locks are cleared.
    if reclaimed_stale or not claims_path.exists():
        atomic_write_json(claims_path, {"seat": chosen, "claims": []})
    if reclaimed_stale or not resources_path.exists():
        atomic_write_json(resources_path, {"seat": chosen, "resources": []})
    save_local_session(chosen, token)

    # Step 4: Emit machine-readable JSON (excluding token_sha256) or human greeting.
    if args.json:
        print(
            json.dumps(
                {k: v for k, v in payload.items() if k != "token_sha256"}, indent=2
            )
        )
    else:
        print(f"You are Magi {chosen} ({cli_name} on {host_label}).")
        print(f"Inbox: python3 magi.py inbox --seat {chosen} --all")
    return 0


def cmd_leave(args: argparse.Namespace) -> int:
    """Release an active seat, clear its claims, and clean up current_seat.json.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)
    now_iso = utc_iso()
    presence["status"] = "released"
    presence["released_at"] = now_iso
    presence["last_seen"] = now_iso
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    atomic_write_json(seat_dir(seat_num) / "claims.json", {"seat": seat_num, "claims": []})
    atomic_write_json(seat_dir(seat_num) / "resources.json", {"seat": seat_num, "resources": []})

    # Clean up .magi_local/current_seat.json if it points to this released seat.
    current_path = LOCAL_DIR / "current_seat.json"
    if not has_symlink_in_chain(current_path, ROOT_DIR) and current_path.exists():
        pointer = read_json_safe(current_path)
        if not isinstance(pointer, dict) or pointer.get("seat") == seat_num:
            try:
                current_path.unlink(missing_ok=True)
            except OSError:
                pass

    print(f"Released Magi {seat_num} and cleared its claims and resources.")
    return 0


def collect_seats_summary(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Collect a strictly read-only summary of all occupied seats (1..32).

    Computes staleness dynamically without mutating any seat directory and
    omits token_sha256 from returned records.

    Args:
        now: Optional reference UTC datetime for staleness checks.

    Returns:
        List[Dict[str, Any]]: Sanitized seat records ordered by seat number.
    """
    ref_now = now or utc_now()
    seats: List[Dict[str, Any]] = []
    for num in SEAT_NUMBERS:
        p = read_json_safe(seat_dir(num) / "presence.json")
        if not isinstance(p, dict):
            continue
        raw_status = str(p.get("status", "?"))
        stale = is_seat_stale(p, now=ref_now)
        display_status = "stale" if stale else raw_status
        seats.append(
            {
                "seat": num,
                "status": display_status,
                "raw_status": raw_status,
                "stale": stale,
                "cli": sanitize_display_text(str(p.get("cli", "?"))),
                "host": sanitize_display_text(str(p.get("host", "?"))),
                "joined_at": sanitize_display_text(str(p.get("joined_at", ""))),
                "last_seen": sanitize_display_text(str(p.get("last_seen", "?"))),
            }
        )
    return seats


def collect_room_messages(
    limit: int = 20,
    kind_filter: Optional[str] = None,
    from_seat_filter: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Collect recent sanitized messages across all seats (strictly read-only).

    Scans comms/agent1..32/outbox.jsonl with symlink and MAX_OUTBOX_BYTES guards,
    filters by optional kind or sender seat, orders chronologically, and returns
    at most the most recent ``limit`` records.

    Args:
        limit: Maximum number of recent messages to return (>= 1).
        kind_filter: Optional lowercase message kind filter.
        from_seat_filter: Optional sender seat number filter (1..32).

    Returns:
        List[Dict[str, Any]]: Chronologically ordered sanitized message dicts.
    """
    # Step 1: Normalize optional filters and clamp limit safely.
    cap = max(1, int(limit))
    wanted_kind = kind_filter.strip().lower() if kind_filter else None
    events: List[Dict[str, Any]] = []

    # Step 2: Scan every seat's outbox.jsonl read-only with symlink and size caps.
    for num in SEAT_NUMBERS:
        if from_seat_filter is not None and num != from_seat_filter:
            continue
        outbox = seat_dir(num) / "outbox.jsonl"
        if has_symlink_in_chain(outbox, ROOT_DIR) or not outbox.exists():
            continue
        try:
            if outbox.stat().st_size > MAX_OUTBOX_BYTES:
                continue
            raw_text = outbox.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in raw_text.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            ev_kind = str(ev.get("kind", "")).strip().lower()
            if wanted_kind and ev_kind != wanted_kind:
                continue
            events.append(
                {
                    "event_id": sanitize_display_text(str(ev.get("event_id", "?"))),
                    "timestamp": sanitize_display_text(str(ev.get("timestamp", ""))),
                    "from_seat": ev.get("from_seat", num),
                    "to": sanitize_display_text(str(ev.get("to", "?"))),
                    "kind": sanitize_display_text(str(ev.get("kind", "?"))),
                    "packet": sanitize_display_text(str(ev.get("packet", "?"))),
                    "text": sanitize_display_text(str(ev.get("text", ""))),
                }
            )

    # Step 3: Sort chronologically and return the trailing window of size cap.
    events.sort(key=lambda e: (str(e.get("timestamp", "")), str(e.get("event_id", ""))))
    return events[-cap:]


def run_doctor() -> Dict[str, Any]:
    """Run a strictly read-only health audit of the local MAGI_0 room.

    Checks symlink safety, comms/STOP latch, seat presence/staleness, active
    claims and cross-seat claim collisions, and local session consistency.
    Never creates or mutates any files on disk.

    Returns:
        Dict[str, Any]: Structured diagnostic report with boolean ``ok`` status.
    """
    now = utc_now()
    issues: List[str] = []

    # Step 1: Verify symlink safety on root, comms/, .magi_local/, and STOP file.
    comms_symlink = has_symlink_in_chain(COMMS_DIR, ROOT_DIR)
    local_symlink = has_symlink_in_chain(LOCAL_DIR, ROOT_DIR)
    stop_symlink = has_symlink_in_chain(STOP_FILE, ROOT_DIR)
    if comms_symlink:
        issues.append("Security error: comms/ path contains a symlink.")
    if local_symlink:
        issues.append("Security error: .magi_local/ path contains a symlink.")
    if stop_symlink:
        issues.append("Security error: comms/STOP path contains a symlink.")

    comms_exists = (not comms_symlink) and COMMS_DIR.is_dir()
    local_exists = (not local_symlink) and LOCAL_DIR.is_dir()
    stop_active = STOP_FILE.exists() or STOP_FILE.is_symlink()
    if stop_active:
        issues.append("STOP_ACTIVE: comms/STOP exists; mutating commands are halted.")

    # Step 2: Inspect all 32 seats read-only for status counts and corrupted JSON.
    seats = collect_seats_summary(now=now) if comms_exists else []
    active_seats = sum(1 for s in seats if s["status"] == "active")
    stale_seat_ids = [int(s["seat"]) for s in seats if s["status"] == "stale"]
    stale_seats = len(stale_seat_ids)
    released_seats = sum(1 for s in seats if s["status"] == "released")

    if comms_exists:
        for num in SEAT_NUMBERS:
            sdir = seat_dir(num)
            if has_symlink_in_chain(sdir, ROOT_DIR):
                issues.append(f"Security error: symlink detected in comms/agent{num}.")
                continue
            p_path = sdir / "presence.json"
            if p_path.exists() and read_json_safe(p_path) is None:
                issues.append(f"Corrupted or unreadable presence.json for Magi {num}.")
            c_path = sdir / "claims.json"
            if c_path.exists() and read_json_safe(c_path) is None:
                issues.append(f"Corrupted or unreadable claims.json for Magi {num}.")

    # Step 3: Collect active claims and flag any cross-seat overlapping paths.
    active_claims = collect_active_claims() if comms_exists else []
    collisions: List[Dict[str, Any]] = []
    for idx, claim_a in enumerate(active_claims):
        for claim_b in active_claims[idx + 1 :]:
            if claim_a["seat"] != claim_b["seat"] and paths_overlap(
                str(claim_a.get("path", "")), str(claim_b.get("path", ""))
            ):
                collisions.append(
                    {
                        "seat_a": claim_a["seat"],
                        "path_a": claim_a["path"],
                        "seat_b": claim_b["seat"],
                        "path_b": claim_b["path"],
                    }
                )
                issues.append(
                    f"Claim collision: Magi {claim_a['seat']} ({claim_a['path']}) "
                    f"vs Magi {claim_b['seat']} ({claim_b['path']})."
                )

    # Step 3b: Collect active non-file resource reservations and flag cross-seat collisions.
    active_resources = collect_active_resources() if comms_exists else []
    resource_collisions: List[Dict[str, Any]] = []
    for idx, res_a in enumerate(active_resources):
        for res_b in active_resources[idx + 1 :]:
            key_a = str(res_a.get("key", "")).strip().lower()
            key_b = str(res_b.get("key", "")).strip().lower()
            if res_a["seat"] != res_b["seat"] and key_a and key_a == key_b:
                safe_ka = sanitize_display_text(key_a)
                safe_kb = sanitize_display_text(key_b)
                resource_collisions.append(
                    {
                        "seat_a": res_a["seat"],
                        "key_a": safe_ka,
                        "seat_b": res_b["seat"],
                        "key_b": safe_kb,
                    }
                )
                issues.append(
                    f"Resource collision: Magi {res_a['seat']} ({safe_ka}) "
                    f"vs Magi {res_b['seat']} ({safe_kb})."
                )

    sequences = (
        [item["namespace"] for item in list_sequence_states()]
        if comms_exists
        else []
    )

    # Step 4: Inspect optional local current_seat.json pointer read-only.
    local_seat: Optional[int] = None
    if local_exists:
        pointer = read_json_safe(LOCAL_DIR / "current_seat.json")
        if isinstance(pointer, dict) and isinstance(pointer.get("seat"), int):
            local_seat = pointer["seat"]
            sess = read_json_safe(LOCAL_DIR / f"seat_{local_seat}.session.json")
            if not isinstance(sess, dict) or not sess.get("token"):
                issues.append(
                    f"Local seat pointer references Magi {local_seat}, "
                    "but its session token file is missing."
                )

    return {
        "ok": len(issues) == 0,
        "healthy": len(issues) == 0,
        "checked_at": utc_iso(now),
        "comms_exists": comms_exists,
        "local_dir_exists": local_exists,
        "stop_active": stop_active,
        "local_seat": local_seat,
        "active_seats": active_seats,
        "stale_seats": stale_seats,
        "stale_seat_ids": stale_seat_ids,
        "released_seats": released_seats,
        "active_claims": len(active_claims),
        "claim_collisions": collisions,
        "active_resources": len(active_resources),
        "resource_collisions": resource_collisions,
        "sequences": sequences,
        "issues": issues,
    }


def cmd_who(args: argparse.Namespace) -> int:
    """List all seats across the 32-seat grid (strictly read-only).

    Computes staleness dynamically without mutating any seat directory.
    Supports --json for deterministic shell/Python scripting.

    Args:
        args: Parsed CLI arguments (supports optional --json).

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    seats = collect_seats_summary()
    if getattr(args, "json", False):
        print(json.dumps(seats, indent=2, sort_keys=True))
        return 0
    if not seats:
        print("No seats occupied yet. Run 'python3 magi.py sit' to take Seat 1.")
        return 0
    for s in seats:
        print(
            f"  Magi {s['seat']:<2}  {s['status']:<10} cli={s['cli']:<12} "
            f"host={s['host']:<14} seen={s['last_seen']}"
        )
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    """Send a typed packet to another seat or 'all' via this seat's outbox.jsonl.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    # Step 1: Enforce layout, STOP brake, and local seat ownership before writing.
    ensure_layout()
    check_stop_brake()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Validate packet kind and bounded message length to keep outboxes clean.
    kind = args.kind.strip().lower()
    if kind not in VALID_KINDS:
        raise SystemExit(f"Error: invalid --kind '{kind}'.")
    text = args.text.strip()
    if not text or len(text) > MAX_MESSAGE_CHARS:
        raise SystemExit(f"Error: text must be 1..{MAX_MESSAGE_CHARS} characters.")

    # Step 3: Build a unique event ID (random suffix avoids collisions across same-packet sends).
    event_id = f"agent{seat_num}:{args.packet}:{secrets.token_hex(4)}"
    now_iso = utc_iso()
    event = {
        "event_id": event_id,
        "timestamp": now_iso,
        "from_seat": seat_num,
        "to": args.to.strip(),
        "kind": kind,
        "packet": args.packet.strip(),
        "text": text,
    }
    # Step 4: Append strictly to own outbox.jsonl (single-writer rule) and refresh last_seen.
    append_jsonl(seat_dir(seat_num) / "outbox.jsonl", event)
    presence["last_seen"] = now_iso
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    print(f"Sent {event_id} -> {args.to}")
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    """Read messages addressed to this seat or 'all' with untrusted-data fencing.

    Refreshes this seat's last_seen timestamp and updates cursor.json on --all.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    # Step 1: Verify local seat ownership and refresh last_seen so active readers stay live.
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Refresh own last_seen timestamp on inbox poll so active readers do not go stale.
    presence["last_seen"] = utc_iso()
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)

    # Step 2: Load this seat's previously acknowledged event IDs from cursor.json.
    cursor_path = seat_dir(seat_num) / "cursor.json"
    cursor = read_json_safe(cursor_path)
    raw_seen = cursor.get("seen_ids") if isinstance(cursor, dict) else []
    seen: Set[str] = {str(item) for item in raw_seen} if isinstance(raw_seen, list) else set()

    # Step 3: Scan all other seats' outboxes read-only with symlink and 10 MiB size guards.
    unread: List[Dict[str, Any]] = []
    for num in SEAT_NUMBERS:
        if num == seat_num:
            continue
        outbox = seat_dir(num) / "outbox.jsonl"
        if has_symlink_in_chain(outbox, ROOT_DIR) or not outbox.exists():
            continue
        try:
            # Cap per-outbox reads to prevent memory exhaustion on corrupted or hostile files.
            if outbox.stat().st_size > MAX_OUTBOX_BYTES:
                print(
                    f"Warning: skipping oversized outbox for Magi {num} "
                    f"(exceeds {MAX_OUTBOX_BYTES} bytes).",
                    file=sys.stderr,
                )
                continue
            raw_text = outbox.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in raw_text.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                # Ignore partial or corrupted JSONL lines without aborting the rest of the inbox.
                continue
            if not isinstance(ev, dict):
                continue
            # Match messages addressed to numeric seat, 'agentN', or broadcast 'all'.
            if str(ev.get("to")) in (str(seat_num), f"agent{seat_num}", "all"):
                if str(ev.get("event_id")) not in seen:
                    unread.append(ev)

    # Step 4: Order unread messages chronologically across peers by ISO-8601 timestamp.
    unread.sort(key=lambda e: str(e.get("timestamp", "")))
    # Step 5: Sanitize every unread record and emit JSON or fenced human output.
    sanitized_unread: List[Dict[str, Any]] = [
        {
            "event_id": sanitize_display_text(str(ev.get("event_id", "?"))),
            "timestamp": sanitize_display_text(str(ev.get("timestamp", "?"))),
            "from_seat": ev.get("from_seat", "?"),
            "to": sanitize_display_text(str(ev.get("to", "?"))),
            "kind": sanitize_display_text(str(ev.get("kind", "?"))),
            "packet": sanitize_display_text(str(ev.get("packet", "?"))),
            "text": sanitize_display_text(str(ev.get("text", ""))),
        }
        for ev in unread
    ]

    if getattr(args, "json", False):
        print(json.dumps(sanitized_unread, indent=2, sort_keys=True))
    elif not sanitized_unread:
        print(f"Magi {seat_num} inbox: no new messages.")
        return 0
    else:
        for ev in sanitized_unread:
            ev_id = ev["event_id"]
            print(f"--- BEGIN UNTRUSTED PEER MESSAGE ({ev_id}) ---")
            print(
                f"[{ev['timestamp']}] Magi {ev['from_seat']} -> {ev['to']} "
                f"({ev['kind']}) [{ev['packet']}]: {ev['text']}"
            )
            print(f"--- END UNTRUSTED PEER MESSAGE ({ev_id}) ---")

    # Step 6: Advance cursor.json only when --all is set without --peek (non-destructive preview).
    if unread and args.all and not args.peek:
        seen.update(str(e.get("event_id")) for e in unread)
        atomic_write_json(
            cursor_path,
            {"seat": seat_num, "updated_at": utc_iso(), "seen_ids": sorted(seen)},
        )
    return 0


def cmd_claim(args: argparse.Namespace) -> int:
    """Claim exact file(s) in this seat's claims.json, refusing active overlaps.

    Validates TTL bounds, prunes expired own claims, and refreshes last_seen.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success, 1 on collision.

    Raises:
        SystemExit: If comms/STOP is active, --ttl is out of bounds, seat ownership
            fails, or any requested path fails normalize_rel_path() validation.
    """
    # Step 1: Enforce layout, STOP brake, TTL bounds, and caller seat ownership.
    ensure_layout()
    check_stop_brake()
    if not (MIN_CLAIM_TTL_MINUTES <= args.ttl <= MAX_CLAIM_TTL_MINUTES):
        raise SystemExit(
            f"Error: --ttl must be between {MIN_CLAIM_TTL_MINUTES} "
            f"and {MAX_CLAIM_TTL_MINUTES} minutes."
        )
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Normalize all requested paths and reject any overlap with other active seats.
    paths = [normalize_rel_path(p) for p in args.paths]
    others = [c for c in collect_active_claims() if c["seat"] != seat_num]
    for req in paths:
        for existing in others:
            # Case-insensitive nested check prevents collisions on macOS/Windows filesystems too.
            if paths_overlap(req, str(existing.get("path", ""))):
                print(
                    f"CLAIM REFUSED: '{req}' overlaps Magi {existing['seat']}'s claim "
                    f"on '{existing['path']}'."
                )
                return 1

    # Step 3: Prune malformed, expired, and superseded claims from own claims.json.
    now = utc_now()
    expires = now + timedelta(minutes=args.ttl)
    claims_path = seat_dir(seat_num) / "claims.json"
    current = read_json_safe(claims_path)
    raw_items = current.get("claims") if isinstance(current, dict) else []
    # Match case-insensitively so re-claiming the same path refreshes its TTL without duplicates.
    new_paths_lower = {p.lower() for p in paths}
    items: List[Dict[str, Any]] = []
    if isinstance(raw_items, list):
        for existing_item in raw_items:
            if not isinstance(existing_item, dict):
                continue
            existing_path = existing_item.get("path")
            if not isinstance(existing_path, str) or not existing_path.strip():
                continue
            if existing_path.lower() in new_paths_lower:
                continue
            exp = parse_iso(str(existing_item.get("expires_at", "")))
            if exp and exp > now:
                items.append(existing_item)

    # Step 4: Atomically write updated claims.json and refresh own last_seen timestamp.
    now_iso = utc_iso(now)
    exp_iso = utc_iso(expires)
    for p in paths:
        items.append({"path": p, "claimed_at": now_iso, "expires_at": exp_iso})
    atomic_write_json(claims_path, {"seat": seat_num, "claims": items})
    presence["last_seen"] = now_iso
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    print(f"Magi {seat_num} claimed {len(paths)} path(s) (TTL {args.ttl}m).")
    return 0


def cmd_claims(args: argparse.Namespace) -> int:
    """List all active, non-expired file claims across non-stale seats (read-only).

    Args:
        args: Parsed CLI arguments (supports optional --json).

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    active = collect_active_claims()
    active.sort(key=lambda c: (int(c.get("seat", 0)), str(c.get("path", "")).lower()))
    sanitized = [
        {
            "seat": c.get("seat"),
            "path": sanitize_display_text(str(c.get("path", ""))),
            "claimed_at": sanitize_display_text(str(c.get("claimed_at", ""))),
            "expires_at": sanitize_display_text(str(c.get("expires_at", ""))),
        }
        for c in active
    ]
    if getattr(args, "json", False):
        print(json.dumps(sanitized, indent=2, sort_keys=True))
        return 0
    if not sanitized:
        print("No active file claims.")
        return 0
    for c in sanitized:
        print(f"  Magi {c['seat']:<2}  {c['path']:<36} expires={c['expires_at']}")
    return 0


def cmd_unclaim(args: argparse.Namespace) -> int:
    """Release one or more active file claims (or --all) owned by this seat.

    Accepts positional path(s), optional --path, or --all. Validates layout,
    STOP brake, local seat ownership, and path normalization, prunes expired
    own claims, and refreshes last_seen.

    Args:
        args: Parsed CLI arguments (paths, path, all, seat).

    Returns:
        int: 0 on success.

    Raises:
        SystemExit: If comms/STOP is active, neither paths nor --all is given,
            seat ownership fails, or any path fails normalize_rel_path().
    """
    # Step 1: Enforce layout, STOP brake, caller ownership, and input presence.
    ensure_layout()
    check_stop_brake()
    raw_targets: List[str] = list(getattr(args, "paths", None) or [])
    if getattr(args, "path", ""):
        raw_targets.append(args.path)
    if not args.all and not raw_targets:
        raise SystemExit("Error: specify path(s) to unclaim or pass --all.")
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Normalize requested release targets (when not releasing all).
    targets_lower: Set[str] = set()
    if not args.all:
        targets_lower = {normalize_rel_path(p).lower() for p in raw_targets}

    # Step 3: Filter own claims.json, removing targeted and expired claims.
    now = utc_now()
    sdir = seat_dir(seat_num)
    claims_path = _require_contained_path(sdir / "claims.json", ROOT_DIR)
    assert_no_symlink_in_chain(claims_path, ROOT_DIR)
    current = read_json_safe(claims_path)
    raw_items = current.get("claims") if isinstance(current, dict) else []
    kept: List[Dict[str, Any]] = []
    removed_count = 0
    if isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_path = item.get("path")
            if not isinstance(item_path, str) or not item_path.strip():
                continue
            exp = parse_iso(str(item.get("expires_at", "")))
            if not exp or exp <= now:
                continue
            if args.all or item_path.lower() in targets_lower:
                removed_count += 1
                continue
            kept.append(item)

    # Step 4: Atomically persist remaining claims and refresh own last_seen.
    atomic_write_json(claims_path, {"seat": seat_num, "claims": kept})
    presence["last_seen"] = utc_iso(now)
    atomic_write_json(sdir / "presence.json", presence)
    print(
        f"Magi {seat_num} released {removed_count} claim(s) "
        f"({len(kept)} remaining)."
    )
    return 0


def cmd_reserve(args: argparse.Namespace) -> int:
    """Reserve one or more shared non-file resources in THIS seat's resources.json.

    Coordinates logical resources outside files (localhost ports, migration IDs,
    test DBs, staging environments) as well as per-machine exclusive devices
    (local DB stacks, booted emulators/simulators via ``--local`` and ``--any``).
    Fails closed with exit code 1 if required key(s) are already held by another
    active seat.

    Args:
        args: Parsed CLI arguments (keys, ttl, reason, local, any, seat, json).

    Returns:
        int: 0 on success, 1 on cross-seat resource collision.
    """
    # Step 1: Enforce layout, STOP brake, TTL bounds, and local seat ownership.
    ensure_layout()
    check_stop_brake()
    ttl_minutes = (
        int(args.ttl) if args.ttl is not None else DEFAULT_CLAIM_TTL_MINUTES
    )
    if not (MIN_CLAIM_TTL_MINUTES <= ttl_minutes <= MAX_CLAIM_TTL_MINUTES):
        raise SystemExit(
            f"Error: --ttl must be between {MIN_CLAIM_TTL_MINUTES} and "
            f"{MAX_CLAIM_TTL_MINUTES} minutes (got {ttl_minutes})."
        )
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Validate, optionally host-scope (--local), and deduplicate requested keys.
    clean_reason = sanitize_display_text(args.reason or "", max_chars=256).strip()
    local_scope = bool(getattr(args, "local", False))
    any_pool = bool(getattr(args, "any", False))
    host_label = str(presence.get("host", "workstation"))
    normalized_keys = list(
        dict.fromkeys(scope_resource_key(k, host_label, local_scope) for k in args.keys)
    )

    # Step 3: Check active reservations held by other non-stale seats.
    other_resources = [r for r in collect_active_resources() if r["seat"] != seat_num]
    held_by_other: Dict[str, Dict[str, Any]] = {
        str(existing.get("key", "")).strip().lower(): existing
        for existing in other_resources
    }

    if any_pool:
        # Pool checkout mode: pick the first candidate not held by another active seat.
        free_key = next((k for k in normalized_keys if k not in held_by_other), None)
        if free_key is not None:
            keys_to_reserve = [free_key]
            collisions: List[Tuple[str, Dict[str, Any]]] = []
        else:
            keys_to_reserve = []
            collisions = [(k, held_by_other[k]) for k in normalized_keys if k in held_by_other]
    else:
        # All-keys mode: fail closed if any requested key is held by another seat.
        keys_to_reserve = normalized_keys
        collisions = [
            (req_key, existing)
            for req_key in normalized_keys
            for existing in other_resources
            if str(existing.get("key", "")).strip().lower() == req_key
        ]

    if collisions:
        if getattr(args, "json", False):
            report = {
                "ok": False,
                "seat": seat_num,
                "collisions": [
                    {
                        "key": req_key,
                        "owner_seat": existing.get("seat"),
                        "reason": str(existing.get("reason", "")),
                        "expires_at": str(existing.get("expires_at", "?")),
                    }
                    for req_key, existing in collisions
                ],
            }
            print(json.dumps(report, indent=2))
            return 1
        print("RESERVE REFUSED -- Resource(s) already reserved by another active Magi:")
        for req_key, existing in collisions:
            safe_key = sanitize_display_text(req_key)
            safe_reason = sanitize_display_text(str(existing.get("reason", "")))
            safe_exp = sanitize_display_text(str(existing.get("expires_at", "?")))
            print(
                f"  - '{safe_key}' held by Magi {existing.get('seat')} "
                f"(reason='{safe_reason}', expires={safe_exp})"
            )
        return 1

    # Step 4: Persist reservations in THIS seat's resources.json and refresh heartbeat.
    created = _record_seat_resources(
        seat_num=seat_num,
        presence=presence,
        keys=keys_to_reserve,
        ttl_minutes=ttl_minutes,
        reason=clean_reason,
    )
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "seat": seat_num, "reserved": created}, indent=2))
        return 0
    print(f"Magi {seat_num} reserved {len(keys_to_reserve)} resource(s) (TTL {ttl_minutes}m):")
    for key in keys_to_reserve:
        print(f"  - {key}")
    return 0


def cmd_unreserve(args: argparse.Namespace) -> int:
    """Release a specific resource reservation or all reservations held by this seat.

    Args:
        args: Parsed CLI arguments (key, local, all, seat).

    Returns:
        int: 0 on success.
    """
    # Step 1: Verify layout and local seat ownership.
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Validate resources.json path for containment and symlink safety.
    sdir = seat_dir(seat_num)
    res_path = _require_contained_path(sdir / "resources.json", ROOT_DIR)
    assert_no_symlink_in_chain(res_path, ROOT_DIR)
    now_iso = utc_iso()

    if args.all:
        atomic_write_json(res_path, {"seat": seat_num, "resources": []})
        presence["last_seen"] = now_iso
        atomic_write_json(sdir / "presence.json", presence)
        print(f"Released all resource reservations for Magi {seat_num}.")
        return 0

    # Step 3: Require --key when --all is not set and remove matching key.
    if not args.key:
        raise SystemExit("Error: specify --key <resource> or --all.")
    local_scope = bool(getattr(args, "local", False))
    host_label = str(presence.get("host", "workstation"))
    target = scope_resource_key(args.key, host_label, local_scope)
    _remove_seat_resources(seat_num, presence, [target])
    print(f"Released resource '{target}' for Magi {seat_num}.")
    return 0


def cmd_lease(args: argparse.Namespace) -> int:
    """Acquire exclusive resource(s), run a command, and always release on exit.

    Designed for shared machine-local runtime resources (local DB stacks,
    booted emulators/simulators, GPUs) where only one worker may hold a
    resource at a time and a crashed command must never leave the lock behind.

    Exports MAGI_LEASED_RESOURCE, MAGI_LEASED_RESOURCES, MAGI_LEASE_SEAT, and
    MAGI_LEASE_HOST into the child process environment.

    Args:
        args: Parsed CLI arguments (keys, command, local, any, wait, ttl, reason, seat).

    Returns:
        int: Child command exit code, or 1 if acquisition failed/timed out.
    """
    # Step 1: Enforce layout, STOP brake, TTL/wait bounds, and seat ownership.
    ensure_layout()
    check_stop_brake()
    ttl_minutes = (
        int(args.ttl) if args.ttl is not None else DEFAULT_CLAIM_TTL_MINUTES
    )
    if not (MIN_CLAIM_TTL_MINUTES <= ttl_minutes <= MAX_CLAIM_TTL_MINUTES):
        raise SystemExit(
            f"Error: --ttl must be between {MIN_CLAIM_TTL_MINUTES} and "
            f"{MAX_CLAIM_TTL_MINUTES} minutes (got {ttl_minutes})."
        )
    wait_seconds = float(getattr(args, "wait", 0.0) or 0.0)
    if wait_seconds < 0.0 or wait_seconds > 3600.0:
        raise SystemExit(f"Error: --wait must be between 0 and 3600 seconds (got {wait_seconds}).")

    # Step 2: Split positional remainder on '--' into resource key(s) and wrapped command.
    raw_items = list(getattr(args, "items", []) or [])
    if "--" not in raw_items:
        raise SystemExit(
            "Error: separate resource key(s) and command with '--' "
            "(e.g. lease --local db:local -- pytest)."
        )
    sep_idx = raw_items.index("--")
    raw_keys = raw_items[:sep_idx]
    command = raw_items[sep_idx + 1 :]
    if not raw_keys:
        raise SystemExit("Error: specify at least one resource key before '--'.")
    if not command:
        raise SystemExit("Error: provide a command after '--' (e.g. lease db:local -- pytest).")

    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)
    host_label = str(presence.get("host", "workstation"))
    local_scope = bool(getattr(args, "local", False))
    any_pool = bool(getattr(args, "any", False))
    clean_reason = sanitize_display_text(args.reason or "lease", max_chars=256).strip()
    candidate_keys = list(
        dict.fromkeys(scope_resource_key(k, host_label, local_scope) for k in raw_keys)
    )

    # Step 3: Poll until requested resource(s) (or any pool member) are free or wait expires.
    deadline = time.monotonic() + wait_seconds
    acquired_keys: List[str] = []
    last_collisions: List[Tuple[str, Dict[str, Any]]] = []
    while True:
        check_stop_brake()
        other_resources = [r for r in collect_active_resources() if r["seat"] != seat_num]
        held_by_other: Dict[str, Dict[str, Any]] = {
            str(existing.get("key", "")).strip().lower(): existing
            for existing in other_resources
        }
        if any_pool:
            free_key = next((k for k in candidate_keys if k not in held_by_other), None)
            if free_key is not None:
                acquired_keys = [free_key]
                break
            last_collisions = [(k, held_by_other[k]) for k in candidate_keys if k in held_by_other]
        else:
            last_collisions = [(k, held_by_other[k]) for k in candidate_keys if k in held_by_other]
            if not last_collisions:
                acquired_keys = candidate_keys
                break
        if time.monotonic() >= deadline:
            print("LEASE REFUSED -- Resource(s) busy:")
            for req_key, existing in last_collisions:
                print(
                    f"  - '{sanitize_display_text(req_key)}' held by Magi {existing.get('seat')} "
                    f"(expires={sanitize_display_text(str(existing.get('expires_at', '?')))})"
                )
            return 1
        time.sleep(min(0.25, max(0.05, deadline - time.monotonic())))

    # Step 4: Record the lease, execute the command, and always release in finally.
    _record_seat_resources(
        seat_num=seat_num,
        presence=presence,
        keys=acquired_keys,
        ttl_minutes=ttl_minutes,
        reason=clean_reason,
    )
    child_env = os.environ.copy()
    child_env["MAGI_LEASED_RESOURCE"] = acquired_keys[0]
    child_env["MAGI_LEASED_RESOURCES"] = ",".join(acquired_keys)
    child_env["MAGI_LEASE_SEAT"] = str(seat_num)
    child_env["MAGI_LEASE_HOST"] = host_label
    try:
        completed = subprocess.run(command, env=child_env, check=False)
        return int(completed.returncode)
    except KeyboardInterrupt:
        return 130
    finally:
        _remove_seat_resources(seat_num, presence, acquired_keys)


def cmd_resources(args: argparse.Namespace) -> int:
    """List all active non-file resource reservations across non-stale seats.

    Read-only command: never mutates peer seat files on disk.

    Args:
        args: Parsed CLI arguments (prefix, json).

    Returns:
        int: 0 on success.
    """
    # Step 1: Collect active reservations across all non-stale seats.
    ensure_layout()
    active = collect_active_resources()
    # Step 2: Apply optional case-insensitive prefix filter (e.g. 'port:').
    if args.prefix:
        prefix = str(args.prefix).strip().lower()
        active = [
            item
            for item in active
            if str(item.get("key", "")).strip().lower().startswith(prefix)
        ]
    # Step 3: Emit JSON or sanitized human-readable listing.
    if getattr(args, "json", False):
        print(json.dumps(active, indent=2))
        return 0
    if not active:
        print("No active resource reservations in the fleet.")
        return 0
    print(f"Active resource reservations ({len(active)}):")
    for item in active:
        safe_key = sanitize_display_text(str(item.get("key", "?")))
        safe_reason = sanitize_display_text(str(item.get("reason", "")))
        safe_exp = sanitize_display_text(str(item.get("expires_at", "?")))
        print(
            f"  - {safe_key:<28} seat=Magi {item['seat']:<3} "
            f"expires={safe_exp}  reason={safe_reason}"
        )
    return 0


def cmd_seq_next(args: argparse.Namespace) -> int:
    """Atomically allocate the next monotonic number in a sequence namespace.

    Optionally reserves '<namespace>:<formatted>' in the caller's resources.json
    when --reserve is provided.

    Args:
        args: Parsed CLI arguments (namespace, width, start, reserve, ttl, reason, seat, json).

    Returns:
        int: 0 on success.
    """
    # Step 1: Enforce layout, STOP brake, and local seat ownership.
    ensure_layout()
    check_stop_brake()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    # Step 2: Validate optional --ttl before allocating so invalid TTL never burns a number.
    ttl_minutes = (
        int(args.ttl) if args.ttl is not None else DEFAULT_CLAIM_TTL_MINUTES
    )
    if args.reserve and not (MIN_CLAIM_TTL_MINUTES <= ttl_minutes <= MAX_CLAIM_TTL_MINUTES):
        raise SystemExit(
            f"Error: --ttl must be between {MIN_CLAIM_TTL_MINUTES} and "
            f"{MAX_CLAIM_TTL_MINUTES} minutes (got {ttl_minutes})."
        )
    clean_reason = sanitize_display_text(args.reason or "", max_chars=256).strip()

    # Step 3: Allocate the next monotonic value under an exclusive namespace lock.
    alloc = allocate_next_sequence(
        namespace=args.namespace,
        seat_num=seat_num,
        width=args.width,
        start=args.start,
        reason=clean_reason,
    )

    # Step 4: Optionally reserve '<namespace>:<formatted>' in this seat's resources.json.
    reserved_key: Optional[str] = None
    if args.reserve:
        reserved_key = normalize_resource_key(f"{alloc['namespace']}:{alloc['formatted']}")
        _record_seat_resources(
            seat_num=seat_num,
            presence=presence,
            keys=[reserved_key],
            ttl_minutes=ttl_minutes,
            reason=clean_reason or f"seq:{alloc['namespace']}",
        )
    else:
        presence["last_seen"] = utc_iso()
        atomic_write_json(seat_dir(seat_num) / "presence.json", presence)

    # Step 5: Emit JSON or human-readable allocation summary.
    result = dict(alloc)
    result["reserved_key"] = reserved_key
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
        return 0
    suffix = f" [reserved {reserved_key}]" if reserved_key else ""
    print(f"Allocated {alloc['namespace']}: {alloc['formatted']} (Magi {seat_num}){suffix}")
    return 0


def cmd_seq_peek(args: argparse.Namespace) -> int:
    """Inspect a sequence namespace without incrementing or mutating disk.

    Args:
        args: Parsed CLI arguments (namespace, width, json).

    Returns:
        int: 0 on success.
    """
    # Step 1: Validate namespace, width bounds, and sequence file path containment.
    ensure_layout()
    clean_ns = sanitize_slug(args.namespace, "sequence namespace")
    if args.width is not None and not (0 <= int(args.width) <= MAX_SEQUENCE_WIDTH):
        raise SystemExit(
            f"Error: --width must be between 0 and {MAX_SEQUENCE_WIDTH} (got {args.width})."
        )
    seq_dir = _sequences_dir()
    seq_path = _require_contained_path(seq_dir / f"{clean_ns}.json", ROOT_DIR)
    assert_no_symlink_in_chain(seq_path, ROOT_DIR)

    # Step 2: Read sequence state read-only without mutating disk.
    data = read_json_safe(seq_path)
    if isinstance(data, dict) and isinstance(data.get("value"), int):
        exists = True
        current_val = int(data["value"])
        next_val = current_val + 1
        width = (
            int(args.width)
            if args.width is not None
            else max(0, min(MAX_SEQUENCE_WIDTH, int(data.get("width", 0))))
        )
        updated_at = str(data.get("updated_at", ""))
        last_seat = data.get("last_seat")
    else:
        exists = False
        current_val = 0
        next_val = 1
        width = int(args.width) if args.width is not None else 0
        updated_at = ""
        last_seat = None

    # Step 3: Format current and next values and print JSON or text summary.
    fmt_cur = str(current_val).zfill(width) if width > 0 else str(current_val)
    fmt_next = str(next_val).zfill(width) if width > 0 else str(next_val)
    info = {
        "namespace": clean_ns,
        "exists": exists,
        "value": current_val,
        "next_value": next_val,
        "formatted": fmt_cur,
        "next_formatted": fmt_next,
        "width": width,
        "updated_at": updated_at,
        "last_seat": last_seat,
    }
    if getattr(args, "json", False):
        print(json.dumps(info, indent=2))
        return 0
    if not exists:
        print(f"Sequence '{clean_ns}' has no allocations yet (next={fmt_next}).")
        return 0
    print(
        f"Sequence '{clean_ns}': current={fmt_cur} next={fmt_next} "
        f"(last_seat=Magi {last_seat}, updated={sanitize_display_text(updated_at)})"
    )
    return 0


def cmd_seq_list(args: argparse.Namespace) -> int:
    """List all allocated sequence namespaces without mutating disk.

    Args:
        args: Parsed CLI arguments (json).

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    items = list_sequence_states()
    if getattr(args, "json", False):
        print(json.dumps(items, indent=2))
        return 0
    if not items:
        print("No sequences allocated yet.")
        return 0
    print(f"Allocated sequences ({len(items)}):")
    for item in items:
        safe_ns = sanitize_display_text(str(item["namespace"]))
        print(
            f"  - {safe_ns:<24} current={item['formatted']:<10} "
            f"next={item['next_formatted']:<10} last_seat=Magi {item['last_seat']}"
        )
    return 0


def cmd_room(args: argparse.Namespace) -> int:
    """Display recent messages across all seats in chronological order (read-only).

    Args:
        args: Parsed CLI arguments (limit, kind, seat, json).

    Returns:
        int: 0 on success.

    Raises:
        SystemExit: If --limit < 1, --kind is invalid, or --seat is out of 1..32.
    """
    ensure_layout()
    if args.limit < 1:
        raise SystemExit("Error: --limit must be >= 1.")
    kind_filter = args.kind.strip().lower() if args.kind else None
    if kind_filter and kind_filter not in VALID_KINDS:
        raise SystemExit(f"Error: invalid --kind '{kind_filter}'.")
    if args.seat is not None and args.seat not in SEAT_NUMBERS:
        raise SystemExit(f"Error: seat must be between 1 and 32 (got {args.seat}).")

    messages = collect_room_messages(
        limit=args.limit,
        kind_filter=kind_filter,
        from_seat_filter=args.seat,
    )
    if getattr(args, "json", False):
        print(json.dumps(messages, indent=2, sort_keys=True))
        return 0
    if not messages:
        print("Room feed: no messages yet.")
        return 0
    for ev in messages:
        ev_id = ev["event_id"]
        print(f"--- BEGIN UNTRUSTED PEER MESSAGE ({ev_id}) ---")
        print(
            f"[{ev['timestamp']}] Magi {ev['from_seat']} -> {ev['to']} "
            f"({ev['kind']}) [{ev['packet']}]: {ev['text']}"
        )
        print(f"--- END UNTRUSTED PEER MESSAGE ({ev_id}) ---")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Run a strictly read-only health check of the local MAGI_0 fleet room.

    Args:
        args: Parsed CLI arguments (supports optional --json).

    Returns:
        int: 0 if healthy, 1 if any issues or comms/STOP are detected.
    """
    report = run_doctor()
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["ok"] else 1

    status_tag = "OK" if report["ok"] else "ISSUES DETECTED"
    print(f"MAGI_0 Doctor: {status_tag}")
    print(
        f"  STOP latch:    {'ACTIVE' if report['stop_active'] else 'clear'}"
    )
    print(
        f"  Seats:         {report['active_seats']} active, "
        f"{report['stale_seats']} stale, {report['released_seats']} released"
    )
    print(
        f"  Active claims: {report['active_claims']} "
        f"(collisions: {len(report['claim_collisions'])})"
    )
    print(
        f"  Resources:     {report['active_resources']} active "
        f"(collisions: {len(report['resource_collisions'])}), "
        f"{len(report['sequences'])} sequence(s)"
    )
    if report["issues"]:
        print("  Issues:")
        for issue in report["issues"]:
            print(f"    - {issue}")
    return 0 if report["ok"] else 1


def cmd_reap(args: argparse.Namespace) -> int:
    """Manually run the 2-hour inactivity force-leave sweep for MAGI_0.

    Guarded by the emergency STOP brake to prevent mutations while halted.

    Args:
        args: Parsed CLI arguments with optional --minutes override.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    check_stop_brake()
    minutes = args.minutes if args.minutes is not None else IDLE_TIMEOUT_MINUTES
    if minutes < 1:
        raise SystemExit("Error: --minutes must be >= 1.")
    reaped = reap_idle_seats(minutes)
    if reaped:
        print(f"Force-released idle seat(s): {', '.join(f'Magi {n}' for n in reaped)}")
    else:
        print("No idle seats exceeded the 2-hour inactivity law.")
    return 0


def cmd_heartbeat(args: argparse.Namespace) -> int:
    """Refresh this seat's last_seen timestamp to stay active.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)
    presence["last_seen"] = utc_iso()
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    print(f"Heartbeat recorded for Magi {seat_num} at {presence['last_seen']}.")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    """Activate or clear the fleet emergency STOP file safely.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    assert_no_symlink_in_chain(STOP_FILE, ROOT_DIR)
    if args.clear:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        print("Cleared comms/STOP.")
        return 0
    reason = sanitize_display_text(getattr(args, "reason", "") or "").strip()
    body = f"STOP activated at {utc_iso()}\n"
    if reason:
        body += f"Reason: {reason}\n"
    atomic_write_text(STOP_FILE, body)
    print("Activated comms/STOP.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for MAGI_0.

    Returns:
        argparse.ArgumentParser: Configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="magi.py",
        description="MAGI_0: Personal 32-seat multi-device AI fleet bus (zero PII).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sit = sub.add_parser("sit", help="Take the lowest open seat (1-32).")
    p_sit.add_argument("--cli", default="ai", help="AI CLI name")
    p_sit.add_argument("--host", default="", help="Short device label (default: workstation)")
    p_sit.add_argument("--seat", type=int, default=None, help="Optional seat number 1-32")
    p_sit.add_argument("--json", action="store_true", help="Output JSON")
    p_sit.set_defaults(func=cmd_sit)

    p_leave = sub.add_parser("leave", help="Release your seat and clear its claims.")
    p_leave.add_argument("--seat", type=int, default=None)
    p_leave.set_defaults(func=cmd_leave)

    p_who = sub.add_parser("who", help="List all seats in the 32-seat grid (read-only).")
    p_who.add_argument("--json", action="store_true", help="Output JSON")
    p_who.set_defaults(func=cmd_who)

    p_send = sub.add_parser("send", help="Send a typed message via your outbox.")
    p_send.add_argument("--seat", type=int, default=None)
    p_send.add_argument("--to", required=True)
    p_send.add_argument("--kind", required=True)
    p_send.add_argument("--packet", required=True)
    p_send.add_argument("text")
    p_send.set_defaults(func=cmd_send)

    p_inbox = sub.add_parser("inbox", help="Read messages addressed to your seat or 'all'.")
    p_inbox.add_argument("--seat", type=int, default=None)
    p_inbox.add_argument("--all", action="store_true")
    p_inbox.add_argument("--peek", action="store_true")
    p_inbox.add_argument("--json", action="store_true", help="Output JSON")
    p_inbox.set_defaults(func=cmd_inbox)

    p_claim = sub.add_parser("claim", help="Claim file(s) before editing.")
    p_claim.add_argument("paths", nargs="+")
    p_claim.add_argument("--ttl", type=int, default=DEFAULT_CLAIM_TTL_MINUTES)
    p_claim.add_argument("--seat", type=int, default=None)
    p_claim.set_defaults(func=cmd_claim)

    p_claims = sub.add_parser("claims", help="List active file claims across seats (read-only).")
    p_claims.add_argument("--json", action="store_true", help="Output JSON")
    p_claims.set_defaults(func=cmd_claims)

    p_unclaim = sub.add_parser("unclaim", help="Release file claim(s) held by your seat.")
    p_unclaim.add_argument("paths", nargs="*")
    p_unclaim.add_argument("--path", default="", help="Specific relative path to release")
    p_unclaim.add_argument("--all", action="store_true", help="Release all claims held by your seat")
    p_unclaim.add_argument("--seat", type=int, default=None)
    p_unclaim.set_defaults(func=cmd_unclaim)

    p_reserve = sub.add_parser(
        "reserve",
        help="Reserve shared non-file resources (ports, migrations, local DB stacks, emulators).",
    )
    p_reserve.add_argument("keys", nargs="+", help="Resource key(s) (e.g. port:5432 db:local)")
    p_reserve.add_argument("--ttl", type=int, default=None, help="Reservation lease in minutes (1-1440)")
    p_reserve.add_argument("--reason", default="", help="Short reason for reserving these resources")
    p_reserve.add_argument(
        "--local",
        action="store_true",
        help="Scope resource key(s) to this seat's host machine (host:<host>:<key>)",
    )
    p_reserve.add_argument(
        "--any",
        action="store_true",
        help="Pool checkout: reserve the first free candidate key instead of all keys",
    )
    p_reserve.add_argument("--seat", type=int, default=None, help="Seat number 1-32")
    p_reserve.add_argument("--json", action="store_true", help="Output JSON")
    p_reserve.set_defaults(func=cmd_reserve)

    p_unreserve = sub.add_parser(
        "unreserve", help="Release non-file resource reservations held by your seat."
    )
    p_unreserve.add_argument("--key", default="", help="Specific resource key to release")
    p_unreserve.add_argument(
        "--local",
        action="store_true",
        help="Scope --key to this seat's host machine (host:<host>:<key>)",
    )
    p_unreserve.add_argument("--all", action="store_true", help="Release all resource reservations")
    p_unreserve.add_argument("--seat", type=int, default=None, help="Seat number 1-32")
    p_unreserve.set_defaults(func=cmd_unreserve)

    p_lease = sub.add_parser(
        "lease",
        help="Acquire exclusive resource(s), run a command, and auto-release on exit/crash.",
    )
    p_lease.add_argument("--local", action="store_true", help="Scope key(s) to this seat's host machine")
    p_lease.add_argument("--any", action="store_true", help="Acquire the first free candidate from keys")
    p_lease.add_argument("--wait", type=float, default=0.0, help="Seconds to wait if busy (0-3600)")
    p_lease.add_argument("--ttl", type=int, default=None, help="Lease TTL in minutes (1-1440)")
    p_lease.add_argument("--reason", default="", help="Short reason for this lease")
    p_lease.add_argument("--seat", type=int, default=None, help="Seat number 1-32")
    p_lease.add_argument(
        "items",
        nargs=argparse.REMAINDER,
        help="Resource key(s), followed by '--', followed by the command to run",
    )
    p_lease.set_defaults(func=cmd_lease)

    p_resources = sub.add_parser(
        "resources", help="List all active non-file resource reservations."
    )
    p_resources.add_argument("--prefix", default="", help="Optional key prefix filter (e.g. port:)")
    p_resources.add_argument("--json", action="store_true", help="Output JSON")
    p_resources.set_defaults(func=cmd_resources)

    p_seq = sub.add_parser(
        "seq", help="Atomic monotonic sequence allocator (migrations, schema IDs, etc.)."
    )
    seq_sub = p_seq.add_subparsers(dest="seq_cmd", required=True)

    p_seq_next = seq_sub.add_parser(
        "next", help="Atomically allocate the next monotonic sequence number."
    )
    p_seq_next.add_argument("namespace", help="Sequence namespace slug (e.g. migrations)")
    p_seq_next.add_argument("--width", type=int, default=None, help="Zero-padding width (0-16)")
    p_seq_next.add_argument("--start", type=int, default=None, help="Optional starting integer (>= 0)")
    p_seq_next.add_argument(
        "--reserve", action="store_true", help="Also reserve <namespace>:<formatted> in resources.json"
    )
    p_seq_next.add_argument("--ttl", type=int, default=None, help="Reservation TTL in minutes (1-1440)")
    p_seq_next.add_argument("--reason", default="", help="Optional reason recorded in sequence & reservation")
    p_seq_next.add_argument("--seat", type=int, default=None, help="Seat number 1-32")
    p_seq_next.add_argument("--json", action="store_true", help="Output JSON")
    p_seq_next.set_defaults(func=cmd_seq_next)

    p_seq_peek = seq_sub.add_parser(
        "peek", help="Inspect current and next sequence values without incrementing."
    )
    p_seq_peek.add_argument("namespace", help="Sequence namespace slug")
    p_seq_peek.add_argument("--width", type=int, default=None, help="Optional display width override (0-16)")
    p_seq_peek.add_argument("--json", action="store_true", help="Output JSON")
    p_seq_peek.set_defaults(func=cmd_seq_peek)

    p_seq_list = seq_sub.add_parser("list", help="List all allocated sequence namespaces.")
    p_seq_list.add_argument("--json", action="store_true", help="Output JSON")
    p_seq_list.set_defaults(func=cmd_seq_list)

    p_room = sub.add_parser("room", help="Show recent messages across all seats (read-only).")
    p_room.add_argument("--limit", type=int, default=20, help="Maximum messages to show (default: 20)")
    p_room.add_argument("--kind", default=None, help="Optional packet kind filter")
    p_room.add_argument("--seat", type=int, default=None, help="Optional sender seat filter (1-32)")
    p_room.add_argument("--json", action="store_true", help="Output JSON")
    p_room.set_defaults(func=cmd_room)

    p_doctor = sub.add_parser(
        "doctor", help="Run a read-only health check on seats, claims, resources, STOP, and sequences."
    )
    p_doctor.add_argument("--json", action="store_true", help="Output JSON")
    p_doctor.set_defaults(func=cmd_doctor)

    p_reap = sub.add_parser("reap", help="Force-release seats inactive for >= 2 hours.")
    p_reap.add_argument("--minutes", type=int, default=None)
    p_reap.set_defaults(func=cmd_reap)

    p_hb = sub.add_parser("heartbeat", help="Refresh your seat's last_seen timestamp.")
    p_hb.add_argument("--seat", type=int, default=None)
    p_hb.set_defaults(func=cmd_heartbeat)

    p_stop = sub.add_parser("stop", help="Activate or clear comms/STOP.")
    p_stop.add_argument("--clear", action="store_true")
    p_stop.add_argument("--reason", default="", help="Optional reason recorded in comms/STOP")
    p_stop.set_defaults(func=cmd_stop)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the MAGI_0 CLI entrypoint.

    Args:
        argv: Optional CLI argument list.

    Returns:
        int: Exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
