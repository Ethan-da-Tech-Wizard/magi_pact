#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - LIVE HERDER GUI (PERSONAL 32-SEAT FLEET MONITOR)
# ==============================================================================
# PROGRAM:       magi_0/herder_gui.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       Zero-dependency, loopback-only (127.0.0.1) live web dashboard
#                for your personal 32-seat MAGI_0 fleet. Serves
#                herder_dashboard.html, enforces the 2-hour inactivity
#                force-leave law, and provides Reap & Emergency STOP controls.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_0 live Herder GUI conforming to Rule 16.
# ==============================================================================

"""Live loopback Herder GUI for MAGI_0 personal 32-seat fleet."""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

# Ensure local magi.py is importable regardless of current working directory.
ROOT_DIR: Path = Path(__file__).resolve().parent
DASHBOARD_FILE: Path = ROOT_DIR / "herder_dashboard.html"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import magi  # noqa: E402


# ------------------------------------------------------------------------------
# State Snapshot Builder (Auto-Enforces 2-Hour Idle Law)
# ------------------------------------------------------------------------------
def build_state_snapshot() -> Dict[str, Any]:
    """Build a live JSON snapshot of all 32 seats in MAGI_0.

    Runs reap_idle_seats(120) on every refresh so inactive seats auto-release.

    Returns:
        Dict[str, Any]: Live 32-seat grid snapshot.
    """
    # Step 1: Ensure layout exists and enforce the 2-hour idle force-leave law.
    magi.ensure_layout()
    magi.reap_idle_seats(magi.IDLE_TIMEOUT_MINUTES)
    now = magi.utc_now()
    seats_out: List[Dict[str, Any]] = []

    # Step 2: Collect state for every seat 1..32 in deterministic order.
    for num in magi.SEAT_NUMBERS:
        p = magi.read_json_safe(magi.seat_dir(num) / "presence.json")
        if isinstance(p, dict):
            status = str(p.get("status", "open"))
            last_seen = magi.parse_iso(str(p.get("last_seen") or p.get("joined_at") or ""))
            idle_min = int((now - last_seen).total_seconds() // 60) if last_seen else 0
            remaining = max(0, magi.IDLE_TIMEOUT_MINUTES - idle_min)
            seats_out.append(
                {
                    "seat": num,
                    "status": status,
                    "cli": p.get("cli", ""),
                    "host": p.get("host", ""),
                    "release_reason": p.get("release_reason", ""),
                    "minutes_remaining": remaining,
                }
            )
        else:
            seats_out.append(
                {
                    "seat": num,
                    "status": "open",
                    "cli": "",
                    "host": "",
                    "release_reason": "",
                    "minutes_remaining": magi.IDLE_TIMEOUT_MINUTES,
                }
            )

    return {
        "stop_active": magi.STOP_FILE.exists(),
        "idle_timeout_minutes": magi.IDLE_TIMEOUT_MINUTES,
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

    def do_GET(self) -> None:
        """Serve '/' HTML dashboard and '/api/state' JSON."""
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
            self._send_json(build_state_snapshot())
            return
        self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        """Handle local '/api/reap' and '/api/stop' actions."""
        if self.path == "/api/reap":
            self._send_json({"reaped": magi.reap_idle_seats()})
            return
        if self.path == "/api/stop":
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                body = {}
            if body.get("clear"):
                if magi.STOP_FILE.exists():
                    magi.STOP_FILE.unlink()
            else:
                magi.STOP_FILE.write_text(
                    f"STOP activated via Herder GUI at {magi.utc_iso()}\n",
                    encoding="utf-8",
                )
            self._send_json({"stop_active": magi.STOP_FILE.exists()})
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
