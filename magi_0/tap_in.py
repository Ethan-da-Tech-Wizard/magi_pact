#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - ONE-COMMAND SOLO ONBOARDING WIZARD (TAP-IN)
# ==============================================================================
# PROGRAM:       magi_0/tap_in.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Lightweight, zero-dependency 1-command onboarding for MAGI_0
#                (Working with Yourself / Personal Multi-Agent Fleet). Auto-
#                initializes comms/ and .magi_local/, enforces comms/STOP
#                fail-closed, claims the lowest open seat (1-32) via magi.py,
#                runs the local doctor health check, and prints a concise solo
#                seat card and next commands (or machine-readable --json).
#
# CHANGE HISTORY:
#   2026-12-07  Magi 2  Initial lightweight MAGI_0 solo tap-in script with
#                       auto-init, doctor check, ASCII-safe card, and --json.
# ==============================================================================

"""One-command solo onboarding wizard for MAGI_0 personal AI fleets (stdlib-only)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure sibling magi.py is importable regardless of the caller's working directory.
SCRIPT_ROOT: Path = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

import magi  # noqa: E402

# Minimum supported Python version for MAGI_0 tooling.
MIN_PYTHON_VERSION: Tuple[int, int] = (3, 9)

# Default AI CLI slug when the caller omits --cli.
DEFAULT_CLI_NAME: str = "ai"


# ------------------------------------------------------------------------------
# ASCII-Safe Formatting & Preflight Helpers
# ------------------------------------------------------------------------------
def to_ascii_safe(text: str) -> str:
    """Convert text to strictly ASCII-safe output for cross-platform terminals.

    Replaces common typographic punctuation with readable ASCII equivalents so
    Windows consoles (cp1252) never raise UnicodeEncodeError.

    Args:
        text: Arbitrary UTF-8 string to sanitize for terminal printing.

    Returns:
        str: Strictly ASCII-encoded string.
    """
    # Normalize common dashes and smart quotes before ASCII encoding.
    normalized = (
        text.replace("\u2014", "--")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    return normalized.encode("ascii", errors="replace").decode("ascii")


def check_python_version() -> bool:
    """Verify the active Python interpreter meets the >= 3.9 requirement.

    Returns:
        bool: True if Python >= 3.9, False otherwise.
    """
    return sys.version_info >= MIN_PYTHON_VERSION


def _build_next_commands(seat_num: int) -> List[str]:
    """Build the ordered list of concise solo next-step commands for a seat.

    Args:
        seat_num: Assigned seat number in range 1..32.

    Returns:
        List[str]: Ready-to-run CLI commands for solo fleet coordination.
    """
    return [
        "python3 magi.py who",
        "python3 magi.py claims",
        f"python3 magi.py claim <path> --seat {seat_num}",
        f"python3 magi.py inbox --seat {seat_num} --all",
        "python3 magi.py room --limit 20",
        "python3 magi.py doctor --json",
        f"python3 magi.py leave --seat {seat_num}",
    ]


def _emit_error(message: str, as_json: bool, extra: Optional[Dict[str, Any]] = None) -> int:
    """Emit a structured JSON or ASCII-safe error message and return exit code 1.

    Args:
        message: Human-readable error summary.
        as_json: When True, emit a JSON object to stdout.
        extra: Optional additional metadata fields for JSON output.

    Returns:
        int: Non-zero exit code (1).
    """
    if as_json:
        payload: Dict[str, Any] = {"ok": False, "error": message}
        if extra:
            payload.update(extra)
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(to_ascii_safe(f"[ERROR] {message}"))
    return 1


def _render_seat_card(payload: Dict[str, Any]) -> str:
    """Render the concise ASCII-safe MAGI_0 Solo Seat Card.

    Args:
        payload: Structured tap-in result dictionary.

    Returns:
        str: Multi-line ASCII-safe orientation card ready for terminal output.
    """
    seat = payload["seat"]
    cli_name = payload["cli"]
    host_label = payload["host"]
    doctor = payload["doctor"]
    health_label = "HEALTHY" if doctor.get("ok") else "ISSUES DETECTED"
    lines: List[str] = [
        "============================================================",
        f"  MAGI_0 SOLO SEAT CARD  |  Magi {seat} ({cli_name} @ {host_label})",
        "============================================================",
        f"  Mode:          Working with Yourself (Personal 32-Seat Fleet)",
        f"  Doctor:        {health_label} (STOP: {'ACTIVE' if doctor.get('stop_active') else 'clear'})",
        f"  Active Seats:  {doctor.get('active_seats', 0)} active / {doctor.get('stale_seats', 0)} stale",
        f"  Active Claims: {doctor.get('active_claims', 0)} (collisions: {len(doctor.get('claim_collisions', []))})",
        "------------------------------------------------------------",
        "  Next Commands:",
    ]
    for cmd in payload["next_commands"]:
        lines.append(f"    {cmd}")
    lines.extend(
        [
            "------------------------------------------------------------",
            "  Extras: python3 herder_gui.py  |  python3 mcp_server.py",
            "============================================================",
        ]
    )
    return to_ascii_safe("\n".join(lines))


# ------------------------------------------------------------------------------
# Main Tap-In Workflow
# ------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for MAGI_0 tap_in.py.

    Returns:
        argparse.ArgumentParser: Configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="tap_in.py",
        description="MAGI_0 1-command solo onboarding (auto-init, sit, doctor, seat card).",
    )
    parser.add_argument(
        "--cli",
        default=DEFAULT_CLI_NAME,
        help="AI CLI label (e.g. claude, codex, gemini; default: ai).",
    )
    parser.add_argument(
        "--host",
        default="",
        help="Optional short device label (default: workstation).",
    )
    parser.add_argument(
        "--seat",
        type=int,
        default=None,
        help="Optional explicit seat number 1..32.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON seat card and doctor summary.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the 1-command MAGI_0 solo tap-in workflow.

    Steps:
        1. Verify Python >= 3.9.
        2. Auto-initialize comms/ and .magi_local/ via magi.ensure_layout().
        3. Fail closed if comms/STOP is active.
        4. Sit in the lowest open seat (or --seat) via magi.cmd_sit(--json).
        5. Run magi.run_doctor() to verify local room health.
        6. Emit either the --json payload or the concise Solo Seat Card.

    Args:
        argv: Optional CLI argument list.

    Returns:
        int: 0 on healthy tap-in, 1 on preflight/STOP/sit/doctor failure.
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    # Step 1: Verify Python runtime version meets >= 3.9 requirement.
    if not check_python_version():
        found = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        return _emit_error(
            f"Python {MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}+ is required (found {found}).",
            as_json=args.json,
        )

    # Step 2: Auto-initialize comms/ and .magi_local/ safely (with symlink guards).
    try:
        magi.ensure_layout()
    except SystemExit as exc:
        return _emit_error(str(exc), as_json=args.json)

    # Step 3: Fail closed immediately if the emergency STOP brake is active.
    if magi.STOP_FILE.exists() or magi.STOP_FILE.is_symlink():
        doctor = magi.run_doctor()
        return _emit_error(
            "STOP_ACTIVE: comms/STOP exists. Run 'python3 magi.py stop --clear' to resume.",
            as_json=args.json,
            extra={"stop_active": True, "doctor": doctor},
        )

    # Step 4: Take a seat via magi.cmd_sit() in JSON mode and parse the result.
    sit_ns = argparse.Namespace(
        cli=args.cli,
        host=args.host,
        seat=args.seat,
        json=True,
    )
    sit_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(sit_buf):
            sit_rc = magi.cmd_sit(sit_ns)
    except SystemExit as exc:
        return _emit_error(str(exc), as_json=args.json)
    if sit_rc != 0:
        return _emit_error("Failed to claim a MAGI_0 seat.", as_json=args.json)

    try:
        seat_info = json.loads(sit_buf.getvalue())
    except ValueError:
        return _emit_error("Unexpected non-JSON output from magi.cmd_sit().", as_json=args.json)

    seat_num = int(seat_info["seat"])

    # Step 5: Run the read-only local health check (equivalent to magi.py doctor --json).
    doctor = magi.run_doctor()
    payload: Dict[str, Any] = {
        "ok": bool(doctor.get("ok", False)),
        "seat": seat_num,
        "cli": str(seat_info.get("cli", args.cli)),
        "host": str(seat_info.get("host", "workstation")),
        "joined_at": str(seat_info.get("joined_at", "")),
        "doctor": doctor,
        "next_commands": _build_next_commands(seat_num),
    }

    # Step 6: Emit machine-readable JSON or the concise ASCII-safe Solo Seat Card.
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(_render_seat_card(payload))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
