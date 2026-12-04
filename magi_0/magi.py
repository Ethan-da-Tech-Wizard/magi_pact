#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - PERSONAL MULTI-DEVICE AI FLEET ENGINE (32 SEATS, ZERO PII)
# ==============================================================================
# PROGRAM:       magi_0/magi.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       PII-scrubbed, zero-dependency, cross-platform CLI for running a
#                personal multi-device AI fleet (seats 1-32, first-come-first-served,
#                no orchestrator). Each seat writes strictly to comms/agentN/
#                so Syncthing or Git never hits write conflicts across your machines.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial scrubbed MAGI_0 public template conforming to Rule 16.
# ==============================================================================

"""MAGI_0: Personal 32-seat multi-device AI fleet CLI (stdlib-only, zero PII)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import sys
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

MAX_MESSAGE_CHARS: int = 2000
SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


# ------------------------------------------------------------------------------
# Utility Helpers (Time, Atomic JSON, Hashing, Path Safety)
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
    """
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    if not slug or not SAFE_SLUG_RE.match(slug):
        raise SystemExit(f"Error: invalid {label} '{raw}'.")
    return slug


def ensure_layout() -> None:
    """Ensure comms/ and .magi_local/ directories exist."""
    COMMS_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)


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


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically via temp file and os.replace(), rejecting symlinks.

    Args:
        path: Target file path.
        payload: JSON-serializable object.
    """
    if path.is_symlink():
        raise SystemExit(f"Security error: refusing to write symlink {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f".{os.getpid()}.{secrets.token_hex(4)}.tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    """Append one JSON record to an outbox.jsonl file with fsync.

    Args:
        path: Outbox file path.
        record: Event dictionary.
    """
    if path.is_symlink():
        raise SystemExit(f"Security error: refusing to append symlink {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_json_safe(path: Path) -> Optional[Any]:
    """Read a JSON file safely, returning None if absent, invalid, or symlinked.

    Args:
        path: JSON file path.

    Returns:
        Optional[Any]: Parsed object or None.
    """
    if not path.exists() or path.is_symlink():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def normalize_rel_path(raw_path: str) -> str:
    """Normalize a relative workspace path and prevent '..' directory traversal.

    Args:
        raw_path: User-supplied relative file path.

    Returns:
        str: Normalized POSIX relative path inside MAGI_0.
    """
    cleaned = raw_path.replace("\\", "/").strip()
    if not cleaned:
        raise SystemExit("Error: path cannot be empty.")
    cand = Path(cleaned)
    if cand.is_absolute() or ".." in cand.parts:
        raise SystemExit(f"Security error: path '{raw_path}' must stay inside MAGI_0.")
    resolved = (ROOT_DIR / cand).resolve()
    try:
        return resolved.relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError as exc:
        raise SystemExit(f"Security error: path '{raw_path}' escapes MAGI_0.") from exc


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Check if two normalized relative paths are identical or nested.

    Args:
        path_a: First relative path.
        path_b: Second relative path.

    Returns:
        bool: True if paths overlap.
    """
    a = path_a.rstrip("/")
    b = path_b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def check_stop_brake() -> None:
    """Fail closed if comms/STOP exists."""
    if STOP_FILE.exists():
        raise SystemExit(
            "STOP ACTIVE: comms/STOP exists. Run 'python3 magi.py stop --clear' to resume."
        )


# ------------------------------------------------------------------------------
# Local Session & Claim Helpers
# ------------------------------------------------------------------------------
def save_local_session(seat_num: int, token: str) -> None:
    """Store the private local connection token in .magi_local/.

    Args:
        seat_num: Seat number 1..32.
        token: Private 32-hex session token.
    """
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        LOCAL_DIR / f"seat_{seat_num}.session.json",
        {"seat": seat_num, "token": token, "saved_at": utc_iso()},
    )
    atomic_write_json(LOCAL_DIR / "current_seat.json", {"seat": seat_num})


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

    Args:
        seat_num: Seat number 1..32.
        token: Local private token.

    Returns:
        Dict[str, Any]: The seat's presence.json dictionary.
    """
    presence = read_json_safe(seat_dir(seat_num) / "presence.json")
    if not isinstance(presence, dict) or presence.get("status") != "active":
        raise SystemExit(f"Error: seat {seat_num} is not active. Run 'python3 magi.py sit'.")
    actual_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if presence.get("token_sha256") != actual_hash:
        raise SystemExit(f"Error: token mismatch for seat {seat_num}.")
    return presence


def collect_active_claims() -> List[Dict[str, Any]]:
    """Aggregate all active, non-expired claims across seats 1..32.

    Returns:
        List[Dict[str, Any]]: Active claims across the personal fleet.
    """
    now = utc_now()
    active: List[Dict[str, Any]] = []
    for num in SEAT_NUMBERS:
        sdir = seat_dir(num)
        presence = read_json_safe(sdir / "presence.json")
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        claims = read_json_safe(sdir / "claims.json")
        if not isinstance(claims, dict):
            continue
        for item in claims.get("claims", []):
            exp = parse_iso(str(item.get("expires_at", "")))
            if exp and exp > now:
                enriched = dict(item)
                enriched["seat"] = num
                active.append(enriched)
    return active


def reap_idle_seats(timeout_minutes: int = IDLE_TIMEOUT_MINUTES) -> List[int]:
    """Force-release any MAGI_0 seat inactive for >= 2 hours (120 minutes).

    Clears stale file claims on force-released seats so personal multi-device
    seating stays clean and organized.

    Args:
        timeout_minutes: Idle threshold in minutes (law default: 120).

    Returns:
        List[int]: Seat numbers that were force-released.
    """
    # Step 1: Compute the UTC inactivity cutoff timestamp.
    cutoff = utc_now() - timedelta(minutes=max(1, int(timeout_minutes)))
    reaped: List[int] = []
    # Step 2: Check all 32 seats and force-release any active seat past the cutoff.
    for num in SEAT_NUMBERS:
        sdir = seat_dir(num)
        presence = read_json_safe(sdir / "presence.json")
        if not isinstance(presence, dict) or presence.get("status") != "active":
            continue
        last_seen = parse_iso(str(presence.get("last_seen") or presence.get("joined_at") or ""))
        if last_seen is None or last_seen <= cutoff:
            presence["status"] = "released"
            presence["released_at"] = utc_iso()
            presence["release_reason"] = f"idle_timeout_{timeout_minutes}m"
            atomic_write_json(sdir / "presence.json", presence)
            atomic_write_json(sdir / "claims.json", {"seat": num, "claims": []})
            reaped.append(num)
    return reaped


# ------------------------------------------------------------------------------
# Subcommands
# ------------------------------------------------------------------------------
def cmd_sit(args: argparse.Namespace) -> int:
    """Take the lowest open seat (1-32) for this personal device.

    Args:
        args: Parsed CLI arguments (cli, host, seat, json).

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    check_stop_brake()
    reap_idle_seats()
    cli_name = sanitize_slug(args.cli, "cli name")
    raw_host = args.host or platform.node().split(".")[0] or "node"
    host_label = sanitize_slug(raw_host, "host label")

    # Step 1: Choose requested seat or lowest open seat in 1..32.
    chosen: Optional[int] = None
    candidates = [args.seat] if args.seat else list(SEAT_NUMBERS)
    for num in candidates:
        p = read_json_safe(seat_dir(num) / "presence.json")
        if not isinstance(p, dict) or p.get("status") != "active":
            chosen = num
            break
    if chosen is None:
        raise SystemExit("Error: all 32 seats are currently active (or requested seat is occupied).")

    # Step 2: Generate private token and write seat presence + empty claims.
    token = secrets.token_hex(16)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    sdir = seat_dir(chosen)
    sdir.mkdir(parents=True, exist_ok=True)
    payload = {
        "seat": chosen,
        "cli": cli_name,
        "host": host_label,
        "status": "active",
        "joined_at": utc_iso(),
        "last_seen": utc_iso(),
        "token_sha256": token_hash,
    }
    atomic_write_json(sdir / "presence.json", payload)
    if not (sdir / "claims.json").exists():
        atomic_write_json(sdir / "claims.json", {"seat": chosen, "claims": []})
    save_local_session(chosen, token)

    if args.json:
        print(json.dumps({k: v for k, v in payload.items() if k != "token_sha256"}, indent=2))
    else:
        print(f"You are Magi {chosen} ({cli_name} on {host_label}).")
        print(f"Inbox: python3 magi.py inbox --seat {chosen} --all")
    return 0


def cmd_leave(args: argparse.Namespace) -> int:
    """Release an active seat and clear its claims.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)
    presence["status"] = "released"
    presence["released_at"] = utc_iso()
    presence["last_seen"] = utc_iso()
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    atomic_write_json(seat_dir(seat_num) / "claims.json", {"seat": seat_num, "claims": []})
    print(f"Released Magi {seat_num} and cleared its claims.")
    return 0


def cmd_who(args: argparse.Namespace) -> int:
    """List all active and released seats across the 32-seat grid.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    reap_idle_seats()
    found = False
    for num in SEAT_NUMBERS:
        p = read_json_safe(seat_dir(num) / "presence.json")
        if isinstance(p, dict):
            found = True
            print(
                f"  Magi {num:<2}  {p.get('status', '?'):<10} cli={p.get('cli', '?'):<12} "
                f"host={p.get('host', '?'):<14} seen={p.get('last_seen', '?')}"
            )
    if not found:
        print("No seats occupied yet. Run 'python3 magi.py sit' to take Seat 1.")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    """Send a typed packet to another seat or 'all' via this seat's outbox.jsonl.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    check_stop_brake()
    seat_num, token = resolve_local_seat(args.seat)
    presence = verify_ownership(seat_num, token)

    kind = args.kind.strip().lower()
    if kind not in VALID_KINDS:
        raise SystemExit(f"Error: invalid --kind '{kind}'.")
    text = args.text.strip()
    if not text or len(text) > MAX_MESSAGE_CHARS:
        raise SystemExit(f"Error: text must be 1..{MAX_MESSAGE_CHARS} characters.")

    event_id = f"agent{seat_num}:{args.packet}:{secrets.token_hex(4)}"
    event = {
        "event_id": event_id,
        "timestamp": utc_iso(),
        "from_seat": seat_num,
        "to": args.to.strip(),
        "kind": kind,
        "packet": args.packet.strip(),
        "text": text,
    }
    append_jsonl(seat_dir(seat_num) / "outbox.jsonl", event)
    presence["last_seen"] = utc_iso()
    atomic_write_json(seat_dir(seat_num) / "presence.json", presence)
    print(f"Sent {event_id} -> {args.to}")
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    """Read messages addressed to this seat or 'all' and update cursor on --all.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    seat_num, token = resolve_local_seat(args.seat)
    verify_ownership(seat_num, token)

    cursor_path = seat_dir(seat_num) / "cursor.json"
    cursor = read_json_safe(cursor_path)
    seen: Set[str] = set(cursor.get("seen_ids", [])) if isinstance(cursor, dict) else set()

    # Collect unread messages across all seats' outboxes.
    unread: List[Dict[str, Any]] = []
    for num in SEAT_NUMBERS:
        if num == seat_num:
            continue
        outbox = seat_dir(num) / "outbox.jsonl"
        if not outbox.exists() or outbox.is_symlink():
            continue
        for line in outbox.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if str(ev.get("to")) in (str(seat_num), f"agent{seat_num}", "all"):
                if str(ev.get("event_id")) not in seen:
                    unread.append(ev)

    unread.sort(key=lambda e: str(e.get("timestamp", "")))
    if not unread:
        print(f"Magi {seat_num} inbox: no new messages.")
        return 0

    for ev in unread:
        print(
            f"[{ev.get('timestamp')}] Magi {ev.get('from_seat')} -> {ev.get('to')} "
            f"({ev.get('kind')}) [{ev.get('packet')}]: {ev.get('text')}"
        )

    if args.all and not args.peek:
        seen.update(str(e.get("event_id")) for e in unread)
        atomic_write_json(
            cursor_path, {"seat": seat_num, "updated_at": utc_iso(), "seen_ids": sorted(seen)}
        )
    return 0


def cmd_claim(args: argparse.Namespace) -> int:
    """Claim exact file(s) in this seat's claims.json, refusing active overlaps.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success, 1 on collision.
    """
    ensure_layout()
    check_stop_brake()
    seat_num, token = resolve_local_seat(args.seat)
    verify_ownership(seat_num, token)

    paths = [normalize_rel_path(p) for p in args.paths]
    others = [c for c in collect_active_claims() if c["seat"] != seat_num]
    for req in paths:
        for existing in others:
            if paths_overlap(req, str(existing.get("path", ""))):
                print(
                    f"CLAIM REFUSED: '{req}' overlaps Magi {existing['seat']}'s claim "
                    f"on '{existing['path']}'."
                )
                return 1

    now = utc_now()
    expires = now + timedelta(minutes=args.ttl)
    claims_path = seat_dir(seat_num) / "claims.json"
    current = read_json_safe(claims_path)
    items = [
        c
        for c in (current.get("claims", []) if isinstance(current, dict) else [])
        if c.get("path") not in paths
    ]
    for p in paths:
        items.append({"path": p, "claimed_at": utc_iso(now), "expires_at": utc_iso(expires)})
    atomic_write_json(claims_path, {"seat": seat_num, "claims": items})
    print(f"Magi {seat_num} claimed {len(paths)} path(s) (TTL {args.ttl}m).")
    return 0


def cmd_reap(args: argparse.Namespace) -> int:
    """Manually run the 2-hour inactivity force-leave sweep for MAGI_0.

    Args:
        args: Parsed CLI arguments with optional --minutes override.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    reaped = reap_idle_seats(args.minutes or IDLE_TIMEOUT_MINUTES)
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
    """Activate or clear the fleet emergency STOP file.

    Args:
        args: Parsed CLI arguments.

    Returns:
        int: 0 on success.
    """
    ensure_layout()
    if args.clear:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        print("Cleared comms/STOP.")
        return 0
    STOP_FILE.write_text(f"STOP activated at {utc_iso()}\n", encoding="utf-8")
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
    p_sit.add_argument("--host", default="", help="Short device label")
    p_sit.add_argument("--seat", type=int, default=None, help="Optional seat number 1-32")
    p_sit.add_argument("--json", action="store_true", help="Output JSON")
    p_sit.set_defaults(func=cmd_sit)

    p_leave = sub.add_parser("leave", help="Release your seat and clear its claims.")
    p_leave.add_argument("--seat", type=int, default=None)
    p_leave.set_defaults(func=cmd_leave)

    p_who = sub.add_parser("who", help="List all seats in the 32-seat grid.")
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
    p_inbox.set_defaults(func=cmd_inbox)

    p_claim = sub.add_parser("claim", help="Claim file(s) before editing.")
    p_claim.add_argument("paths", nargs="+")
    p_claim.add_argument("--ttl", type=int, default=60)
    p_claim.add_argument("--seat", type=int, default=None)
    p_claim.set_defaults(func=cmd_claim)

    p_reap = sub.add_parser("reap", help="Force-release seats inactive for >= 2 hours.")
    p_reap.add_argument("--minutes", type=int, default=None)
    p_reap.set_defaults(func=cmd_reap)

    p_hb = sub.add_parser("heartbeat", help="Refresh your seat's last_seen timestamp.")
    p_hb.add_argument("--seat", type=int, default=None)
    p_hb.set_defaults(func=cmd_heartbeat)

    p_stop = sub.add_parser("stop", help="Activate or clear comms/STOP.")
    p_stop.add_argument("--clear", action="store_true")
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
