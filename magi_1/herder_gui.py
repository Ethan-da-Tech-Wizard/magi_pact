#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - LIVE HERDER GUI (LOOPBACK PLUG-IN / PLUG-OUT SEAT MONITOR)
# ==============================================================================
# PROGRAM:       magi_1/herder_gui.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-03
# PURPOSE:       Zero-dependency, loopback-only (127.0.0.1) live web dashboard
#                for MAGI_1 rooms. Serves herder_dashboard.html, displays
#                homies and their Magi plugging in and out in real time,
#                enforces the 2-hour inactivity force-leave law automatically,
#                and provides one-click Reap and Emergency STOP controls.
#
# CHANGE HISTORY:
#   2026-12-03  Magi 2  Initial MAGI_1 live Herder GUI conforming to Rule 16.
# ==============================================================================

"""Live loopback Herder GUI for MAGI_1 rooms (stdlib-only)."""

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
    """Build a JSON-serializable live snapshot of seats, claims, and messages.

    Automatically runs the 2-hour inactivity force-leave sweep on every call
    so abandoned seats visibly plug out in real time.

    Returns:
        Dict[str, Any]: Live room state for the Herder GUI.
    """
    # Step 1: Ensure layout exists and enforce the 2-hour idle force-leave law.
    magi.ensure_layout()
    config = magi.load_config()
    idle_limit = int(config.get("idle_timeout_minutes", magi.DEFAULT_IDLE_TIMEOUT_MINUTES))
    magi.reap_idle_seats(idle_limit)

    # Step 2: Gather active file claims grouped by seat_id.
    claims = magi.collect_active_claims()
    claims_by_seat: Dict[str, List[Dict[str, Any]]] = {}
    for item in claims:
        claims_by_seat.setdefault(str(item["seat_id"]), []).append(item)

    # Step 3: Build public seat cards (never exposing private token hashes).
    now = magi.utc_now()
    seats_out: List[Dict[str, Any]] = []
    active_count = 0
    released_count = 0
    for seat_id, p in magi.iter_all_seats():
        status = str(p.get("status", "unknown"))
        if status == "active":
            active_count += 1
        else:
            released_count += 1
        last_seen = magi.parse_iso(str(p.get("last_seen") or p.get("joined_at") or ""))
        idle_min = int((now - last_seen).total_seconds() // 60) if last_seen else 0
        remaining = max(0, idle_limit - idle_min)
        seats_out.append(
            {
                "seat_id": seat_id,
                "handle": p.get("handle", ""),
                "cli": p.get("cli", "?"),
                "host": p.get("host", "?"),
                "status": status,
                "last_seen": p.get("last_seen", ""),
                "released_at": p.get("released_at", ""),
                "release_reason": p.get("release_reason", ""),
                "idle_minutes": idle_min,
                "minutes_remaining": remaining,
                "claims": claims_by_seat.get(seat_id, []),
            }
        )

    # Step 4: Sort active seats first so plugged-in homies stay at the top.
    seats_out.sort(key=lambda s: (0 if s["status"] == "active" else 1, s["seat_id"]))
    recent_events = magi.collect_room_events()[-20:]

    return {
        "room": config.get("room_name", "MAGI_1"),
        "stop_active": magi.STOP_FILE.exists(),
        "idle_timeout_minutes": idle_limit,
        "active_count": active_count,
        "released_count": released_count,
        "seats": seats_out,
        "claims": claims,
        "recent_events": recent_events,
    }


# ------------------------------------------------------------------------------
# Loopback HTTP Request Handler
# ------------------------------------------------------------------------------
class HerderHandler(BaseHTTPRequestHandler):
    """Serve the Herder GUI HTML and JSON state API strictly on 127.0.0.1."""

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress noisy per-poll HTTP request logs in the terminal."""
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
        """Serve '/' (dashboard HTML) and '/api/state' (live JSON snapshot)."""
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
        """Handle local Herder actions: '/api/reap' and '/api/stop'."""
        if self.path == "/api/reap":
            reaped = magi.reap_idle_seats()
            self._send_json({"reaped": reaped})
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
    """Start the loopback-only MAGI_1 Herder GUI server.

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(description="MAGI_1 Live Herder GUI (127.0.0.1 only).")
    parser.add_argument("--port", type=int, default=8781, help="Loopback port (default: 8781)")
    args = parser.parse_args()

    # Bind strictly to 127.0.0.1 so local controls are never exposed on LAN/WAN.
    server = ThreadingHTTPServer(("127.0.0.1", args.port), HerderHandler)
    print(f"MAGI_1 Herder GUI running at http://127.0.0.1:{args.port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MAGI_1 Herder GUI.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
