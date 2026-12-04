#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - LIVE HERDER GUI (PERSONAL 32-SEAT FLEET MONITOR)
# ==============================================================================
# PROGRAM:       magi_0/herder_gui.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Zero-dependency, loopback-only (127.0.0.1) live web dashboard
#                for your personal 32-seat MAGI_0 fleet. Serves
#                herder_dashboard.html, computes 2-hour inactivity staleness
#                read-only on polls, and guards Reap & Emergency STOP POSTs
#                with loopback Origin/Host checks, body caps, and symlink safety.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_0 live Herder GUI conforming to Rule 16.
#   2026-12-04  Magi 2  Made /api/state strictly read-only with sanitized fields,
#                       added loopback CSRF + 64 KiB POST guards, and hardened
#                       /api/stop with atomic symlink-safe writes.
# ==============================================================================

"""Live loopback Herder GUI for MAGI_0 personal 32-seat fleet."""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

# Ensure local magi.py is importable regardless of current working directory.
ROOT_DIR: Path = Path(__file__).resolve().parent
DASHBOARD_FILE: Path = ROOT_DIR / "herder_dashboard.html"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import magi  # noqa: E402

# Hard request body cap for local POST actions (64 KiB) to prevent memory abuse.
MAX_POST_BYTES: int = 65536

# Loopback hostnames permitted in Host and Origin headers on mutating POST calls.
ALLOWED_LOOPBACK_HOSTS: Set[str] = {"127.0.0.1", "localhost"}


# ------------------------------------------------------------------------------
# Loopback Host & Origin Validation Helpers (CSRF Defense)
# ------------------------------------------------------------------------------
def is_loopback_host_header(host_header: Optional[str]) -> bool:
    """Validate that an HTTP Host header targets 127.0.0.1 or localhost only.

    Args:
        host_header: Raw value of the HTTP Host header.

    Returns:
        bool: True if the Host header strictly names a loopback host.
    """
    if not host_header or not host_header.strip():
        return False
    try:
        parsed = urlsplit(f"http://{host_header.strip()}")
        # Touch parsed.port so malformed non-numeric ports fail closed.
        _ = parsed.port
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    return (parsed.hostname or "").lower() in ALLOWED_LOOPBACK_HOSTS


def is_loopback_origin_header(origin_header: Optional[str]) -> bool:
    """Validate an optional HTTP Origin header against loopback origins.

    Allows omitted Origin headers (e.g., local CLI requests) while rejecting
    empty, opaque ('null'), or non-loopback browser origins.

    Args:
        origin_header: Raw value of the HTTP Origin header, or None if absent.

    Returns:
        bool: True if Origin is absent or strictly a loopback HTTP(S) origin.
    """
    if origin_header is None:
        return True
    cleaned = origin_header.strip()
    if not cleaned or cleaned.lower() == "null":
        return False
    try:
        parsed = urlsplit(cleaned)
        # Touch parsed.port so malformed non-numeric ports fail closed.
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    return (parsed.hostname or "").lower() in ALLOWED_LOOPBACK_HOSTS


# ------------------------------------------------------------------------------
# State Snapshot Builder (Strictly Read-Only; Dynamic Staleness Calculation)
# ------------------------------------------------------------------------------
def build_state_snapshot() -> Dict[str, Any]:
    """Build a read-only live JSON snapshot of all 32 seats in MAGI_0.

    Computes 2-hour idle staleness dynamically via magi.is_seat_stale() without
    mutating any seat files on disk, and sanitizes all peer display fields.

    Returns:
        Dict[str, Any]: Live 32-seat grid snapshot.
    """
    # Step 1: Ensure canonical layout exists without mutating seat files.
    magi.ensure_layout()
    now = magi.utc_now()
    idle_limit = magi.IDLE_TIMEOUT_MINUTES
    seats_out: List[Dict[str, Any]] = []

    # Step 2: Collect read-only state for every seat 1..32 in deterministic order.
    for num in magi.SEAT_NUMBERS:
        p = magi.read_json_safe(magi.seat_dir(num) / "presence.json")
        if isinstance(p, dict):
            # Dynamically evaluate staleness instead of writing releases during polls.
            stale = magi.is_seat_stale(p, now=now, timeout_minutes=idle_limit)
            raw_status = magi.sanitize_display_text(str(p.get("status") or "open"))
            status = "stale" if stale else raw_status
            cli_val = magi.sanitize_display_text(str(p.get("cli") or ""))
            host_val = magi.sanitize_display_text(str(p.get("host") or ""))
            reason_val = magi.sanitize_display_text(str(p.get("release_reason") or ""))
            if stale and not reason_val:
                reason_val = f"idle_timeout_{idle_limit}m"
            last_seen = magi.parse_iso(str(p.get("last_seen") or p.get("joined_at") or ""))
            idle_min = max(0, int((now - last_seen).total_seconds() // 60)) if last_seen else 0
            remaining = 0 if stale else max(0, idle_limit - idle_min)
            seats_out.append(
                {
                    "seat": num,
                    "status": status,
                    "stale": stale,
                    "cli": cli_val,
                    "host": host_val,
                    "release_reason": reason_val,
                    "minutes_remaining": remaining,
                }
            )
        else:
            seats_out.append(
                {
                    "seat": num,
                    "status": "open",
                    "stale": False,
                    "cli": "",
                    "host": "",
                    "release_reason": "",
                    "minutes_remaining": idle_limit,
                }
            )

    return {
        "stop_active": magi.STOP_FILE.exists() or magi.STOP_FILE.is_symlink(),
        "idle_timeout_minutes": idle_limit,
        "seats": seats_out,
    }


# ------------------------------------------------------------------------------
# Loopback HTTP Request Handler
# ------------------------------------------------------------------------------
class HerderHandler(BaseHTTPRequestHandler):
    """Serve the MAGI_0 32-seat Herder GUI strictly on 127.0.0.1."""

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress noisy per-poll HTTP access logs."""
        return

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        """Write a JSON response with no-store cache headers.

        Args:
            payload: JSON-serializable object.
            status: HTTP status code.
        """
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _validate_post_request(self) -> Optional[int]:
        """Enforce loopback Host/Origin CSRF checks and 64 KiB Content-Length cap.

        Returns:
            Optional[int]: Validated Content-Length in bytes, or None if rejected.
        """
        # Step 1: Reject foreign Host or Origin headers to block cross-site POSTs.
        if not is_loopback_host_header(self.headers.get("Host")):
            self._send_json({"error": "forbidden host"}, status=HTTPStatus.FORBIDDEN)
            return None
        if not is_loopback_origin_header(self.headers.get("Origin")):
            self._send_json({"error": "forbidden origin"}, status=HTTPStatus.FORBIDDEN)
            return None

        # Step 2: Parse and cap Content-Length to prevent oversized request bodies.
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or not raw_len.strip():
            return 0
        try:
            length = int(raw_len.strip())
        except ValueError:
            self._send_json(
                {"error": "invalid Content-Length"}, status=HTTPStatus.BAD_REQUEST
            )
            return None
        if length < 0:
            self._send_json(
                {"error": "invalid Content-Length"}, status=HTTPStatus.BAD_REQUEST
            )
            return None
        if length > MAX_POST_BYTES:
            self._send_json(
                {"error": f"request body exceeds {MAX_POST_BYTES} bytes"},
                status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
            return None
        return length

    def do_GET(self) -> None:
        """Serve '/' HTML dashboard and read-only '/api/state' JSON."""
        if self.path in ("/", "/index.html"):
            if not DASHBOARD_FILE.exists():
                self._send_json({"error": "herder_dashboard.html missing"}, HTTPStatus.NOT_FOUND)
                return
            body = DASHBOARD_FILE.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/state":
            try:
                self._send_json(build_state_snapshot())
            except SystemExit as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
            return
        self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        """Handle local '/api/reap' and symlink-safe '/api/stop' actions."""
        # Guard every mutating POST endpoint against foreign Origin/Host and large bodies.
        length = self._validate_post_request()
        if length is None:
            return

        if self.path == "/api/reap":
            try:
                magi.ensure_layout()
                self._send_json({"reaped": magi.reap_idle_seats()})
            except SystemExit as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
            return

        if self.path == "/api/stop":
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed_body = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                parsed_body = {}
            body = parsed_body if isinstance(parsed_body, dict) else {}
            try:
                # Fail closed on any symlink in the STOP file chain before mutating disk.
                magi.ensure_layout()
                magi.assert_no_symlink_in_chain(magi.STOP_FILE, magi.ROOT_DIR)
                if body.get("clear"):
                    if magi.STOP_FILE.exists():
                        magi.STOP_FILE.unlink()
                else:
                    magi.atomic_write_text(
                        magi.STOP_FILE,
                        f"STOP activated via Herder GUI at {magi.utc_iso()}\n",
                    )
            except SystemExit as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
                return
            self._send_json(
                {"stop_active": magi.STOP_FILE.exists() or magi.STOP_FILE.is_symlink()}
            )
            return

        self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)


def main() -> int:
    """Start the loopback-only MAGI_0 Herder GUI server.

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(description="MAGI_0 Live Herder GUI (127.0.0.1 only).")
    parser.add_argument("--port", type=int, default=8780, help="Loopback port (default: 8780)")
    args = parser.parse_args()
    # Bind strictly to 127.0.0.1 so local controls are never exposed on LAN/WAN.
    server = ThreadingHTTPServer(("127.0.0.1", args.port), HerderHandler)
    print(f"MAGI_0 Herder GUI running at http://127.0.0.1:{args.port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MAGI_0 Herder GUI.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
