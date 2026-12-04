#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - LIVE HERDER SERVER & MULTI-HOMIE TAP-IN END-TO-END TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_tap_in_e2e.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Deterministic stdlib unittest + urllib.request end-to-end suite
#                exercising a live loopback Herder HTTP server alongside real
#                multi-homie MAGI_1 CLI workflows: invite-only mode toggling,
#                loopback Origin CSRF rejection, allowlist gating, pseudocode
#                plans, claim collision refusal, close-work candidate isolation,
#                host kick + block enforcement, invite card generation, and the
#                tap_in.py onboarding wizard.
#
# CHANGE HISTORY:
#   2026-12-04  Magi 2  Initial live-server and tap-in E2E test suite (Rule 16).
# ==============================================================================

"""Live loopback Herder GUI and multi-homie tap-in end-to-end tests."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure the magi_1 package root is on sys.path for deterministic test discovery.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import herder_gui  # noqa: E402
import magi  # noqa: E402


class TestTapInAndLiveHerderE2E(unittest.TestCase):
    """End-to-end tests against a live loopback Herder server and tap_in CLI."""

    def setUp(self) -> None:
        """Isolate all magi path globals in a temp dir and launch Herder server.

        Binds ThreadingHTTPServer to 127.0.0.1 on an ephemeral port (0) in a
        daemon thread so every test runs cleanly without port collisions.
        """
        # Step 1: Allocate a fresh temporary workspace directory for this test.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        # Step 2: Snapshot all 12 module-level magi path globals for restoration.
        self._orig_paths = (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.ALLOWLIST_FILE,
            magi.CONFIG_FILE,
        )

        # Step 3: Redirect every magi directory and control file to self.root.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.SEATS_DIR = magi.COMMS_DIR / "seats"
        magi.PLANS_DIR = self.root / "plans"
        magi.CANDIDATES_DIR = self.root / "candidates"
        magi.SHARED_DIR = self.root / "shared"
        magi.WORKSPACE_DIR = self.root / "workspace"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        magi.BLOCKED_FILE = magi.COMMS_DIR / "BLOCKED.txt"
        magi.ALLOWLIST_FILE = magi.COMMS_DIR / "ALLOWLIST.txt"
        magi.CONFIG_FILE = self.root / "magi_config.json"
        magi.ensure_layout()

        # Step 4: Start the live loopback Herder HTTP server on an ephemeral port.
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), herder_gui.HerderHandler)
        self.port = int(self.server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.server_thread.start()

    def tearDown(self) -> None:
        """Stop the loopback HTTP server, restore all magi paths, and clean up.

        Guarantees zero leaked sockets, threads, or mutated globals between tests.
        """
        # Step 1: Gracefully stop and close the background HTTP server.
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=3)

        # Step 2: Restore every rebound magi.* path global including ALLOWLIST_FILE.
        (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.ALLOWLIST_FILE,
            magi.CONFIG_FILE,
        ) = self._orig_paths

        # Step 3: Remove the temporary room directory from disk.
        self.tmp.cleanup()

    def _http_raw(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, str, str]:
        """Issue an HTTP request via urllib.request and return raw status/body.

        Args:
            method: HTTP verb such as 'GET' or 'POST'.
            path: Absolute request path (e.g., '/' or '/api/state').
            payload: Optional JSON-serializable body dictionary for POST calls.
            headers: Optional extra HTTP request headers (e.g., Origin).

        Returns:
            Tuple[int, str, str]: (status_code, content_type, decoded_body_text).
        """
        # Build request headers and encode JSON payload when supplied.
        req_headers: Dict[str, str] = {}
        body_bytes: Optional[bytes] = None
        if payload is not None:
            body_bytes = json.dumps(payload).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        # Dispatch request against the ephemeral loopback Herder server.
        req = urllib.request.Request(
            url=f"{self.base_url}{path}",
            data=body_bytes,
            headers=req_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                status = int(resp.status)
                ctype = str(resp.headers.get("Content-Type", ""))
                text = resp.read().decode("utf-8", errors="replace")
                return status, ctype, text
        except urllib.error.HTTPError as err:
            # Capture non-2xx HTTP responses cleanly and close the error stream.
            try:
                status = int(err.code)
                ctype = str(err.headers.get("Content-Type", "")) if err.headers else ""
                text = err.read().decode("utf-8", errors="replace")
                return status, ctype, text
            finally:
                err.close()

    def _http_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """Issue an HTTP request via urllib.request and decode a JSON object.

        Args:
            method: HTTP verb ('GET' or 'POST').
            path: API endpoint path (e.g., '/api/allow').
            payload: Optional JSON-serializable dictionary.
            headers: Optional extra HTTP headers.

        Returns:
            Tuple[int, Dict[str, Any]]: (status_code, parsed_json_dict).
        """
        status, _, text = self._http_raw(method, path, payload=payload, headers=headers)
        data = json.loads(text) if text.strip() else {}
        return status, data

    def _run_magi(self, argv: List[str]) -> Tuple[int, str]:
        """Run magi.main(argv) while capturing stdout for clean assertions.

        Args:
            argv: CLI argument list passed directly to magi.main().

        Returns:
            Tuple[int, str]: (exit_code, captured_stdout).
        """
        # Redirect stdout into an in-memory buffer so test output stays clean.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def test_live_herder_invite_mode_allow_kick_and_plans_candidates(self) -> None:
        """Verify full live-server room lifecycle across multiple homies.

        Exercises dashboard HTML, /api/state schema, invite-only mode + CSRF
        Origin rejection, allowlist admission, pseudocode plan + far-work claim,
        cross-seat collision refusal, close-work candidate isolation, host kick
        with block enforcement, and GitHub invite card generation.
        """
        valid_origin = {"Origin": self.base_url}
        evil_origin = {"Origin": "https://evil.example"}

        # Step 1: GET / returns 200 HTML and GET /api/state returns required keys.
        # Verify the Herder dashboard serves valid HTML before any mutations occur.
        html_status, html_ctype, html_body = self._http_raw("GET", "/")
        self.assertEqual(html_status, 200)
        self.assertIn("text/html", html_ctype.lower())
        self.assertIn("<html", html_body.lower())

        # Fetch the initial read-only JSON state snapshot and check top-level keys.
        state_status, init_state = self._http_json("GET", "/api/state")
        self.assertEqual(state_status, 200)
        for required_key in ("invite_only", "allowlist", "plans", "candidates"):
            self.assertIn(required_key, init_state)

        # Step 2: Enable invite-only mode with valid Origin; reject evil Origin 403.
        # Cross-origin POST requests must fail closed with HTTP 403 Forbidden.
        evil_status, _ = self._http_json(
            "POST",
            "/api/invite_mode",
            payload={"invite_only": True},
            headers=evil_origin,
        )
        self.assertEqual(evil_status, 403)

        # Same-origin loopback POST enables invite-only room admission mode.
        mode_status, mode_resp = self._http_json(
            "POST",
            "/api/invite_mode",
            payload={"invite_only": True},
            headers=valid_origin,
        )
        self.assertEqual(mode_status, 200)
        self.assertTrue(mode_resp.get("invite_only", True))

        # Step 3: Allow alice via POST /api/allow; stranger fails closed on sit.
        # Add alice to comms/ALLOWLIST.txt through the live Herder API.
        allow_alice_status, allow_alice_resp = self._http_json(
            "POST",
            "/api/allow",
            payload={"handle": "alice"},
            headers=valid_origin,
        )
        self.assertEqual(allow_alice_status, 200)
        self.assertIn("alice", allow_alice_resp.get("allowlist", ["alice"]))

        # Uninvited handle must fail closed while invite_only is enabled.
        with self.assertRaises(SystemExit):
            self._run_magi(["sit", "--user", "stranger", "--cli", "claude"])

        # Approved handle alice sits cleanly and receives seat alice-1.
        rc_alice, _ = self._run_magi(["sit", "--user", "alice", "--cli", "claude"])
        self.assertEqual(rc_alice, 0)
        self.assertTrue((magi.SEATS_DIR / "alice-1" / "presence.json").exists())

        # Step 4: Seed workspace/ui.py; alice-1 plans feat-ui and claims ui.py.
        # Write live workspace files so both claims and candidates have real targets.
        ui_file = magi.WORKSPACE_DIR / "ui.py"
        ui_file.write_text("# Live UI module\nTITLE = 'MAGI_1'\n", encoding="utf-8")
        bob_only_file = magi.WORKSPACE_DIR / "bob_only.py"
        bob_only_file.write_text("# Bob private slice\nVALUE = 1\n", encoding="utf-8")

        # Alice creates a mandatory pseudocode plan before claiming workspace/ui.py.
        rc_plan_a, _ = self._run_magi(
            [
                "plan",
                "feat-ui",
                "--goal",
                "Build shared UI controls",
                "--files",
                "workspace/ui.py",
                "--seat",
                "alice-1",
            ]
        )
        self.assertEqual(rc_plan_a, 0)
        self.assertTrue((magi.PLANS_DIR / "feat-ui.md").exists())

        # Alice claims workspace/ui.py under her active feat-ui plan.
        rc_claim_a, _ = self._run_magi(
            ["claim", "workspace/ui.py", "--chunk", "feat-ui", "--seat", "alice-1"]
        )
        self.assertEqual(rc_claim_a, 0)

        # Step 5: Allow bob, seat bob-1, confirm claim refusal, and build candidate.
        # Approve bob via the live Herder allowlist endpoint before he sits down.
        allow_bob_status, _ = self._http_json(
            "POST",
            "/api/allow",
            payload={"handle": "bob"},
            headers=valid_origin,
        )
        self.assertEqual(allow_bob_status, 200)

        # Seat bob-1 using the codex CLI profile.
        rc_bob, _ = self._run_magi(["sit", "--user", "bob", "--cli", "codex"])
        self.assertEqual(rc_bob, 0)

        # Bob scaffolds a plan so the claim reaches the collision gate cleanly.
        rc_plan_b, _ = self._run_magi(
            [
                "plan",
                "feat-ui-alt",
                "--goal",
                "Propose alternate UI layout",
                "--files",
                "workspace/ui.py,workspace/bob_only.py",
                "--seat",
                "bob-1",
            ]
        )
        self.assertEqual(rc_plan_b, 0)

        # Bob is refused on claimed workspace/ui.py (exit code 1).
        rc_refused, _ = self._run_magi(
            ["claim", "workspace/ui.py", "--chunk", "feat-ui-alt", "--seat", "bob-1"]
        )
        self.assertEqual(rc_refused, 1)

        # Bob also claims an uncontested file so kick claim-clearing is verified.
        rc_claim_b, _ = self._run_magi(
            ["claim", "workspace/bob_only.py", "--chunk", "feat-ui-alt", "--seat", "bob-1"]
        )
        self.assertEqual(rc_claim_b, 0)

        # Bob creates a close-work candidate copy inside candidates/bob-1/feat-ui-alt/.
        rc_cand, _ = self._run_magi(
            ["candidate", "feat-ui-alt", "workspace/ui.py", "--seat", "bob-1"]
        )
        self.assertEqual(rc_cand, 0)
        # Confirm both the isolated candidate file and SHA-256 baseline manifest exist.
        cand_dir = magi.CANDIDATES_DIR / "bob-1" / "feat-ui-alt"
        self.assertTrue((cand_dir / "workspace" / "ui.py").exists())
        self.assertTrue((cand_dir / "BASE_SHA256.json").exists())

        # Step 6: GET /api/state exposes both feat-ui plan and bob-1/feat-ui-alt candidate.
        # Poll the live server to confirm plans, candidates, and allowlist stay in sync.
        live_status, live_state = self._http_json("GET", "/api/state")
        self.assertEqual(live_status, 200)
        self.assertTrue(live_state["invite_only"])
        self.assertIn("alice", live_state["allowlist"])
        self.assertIn("bob", live_state["allowlist"])

        # Validate that plans and candidates lists include the active room artifacts.
        plans_list = live_state["plans"]
        candidates_list = live_state["candidates"]
        self.assertIsInstance(plans_list, list)
        self.assertIsInstance(candidates_list, list)
        self.assertTrue(
            any("feat-ui" in json.dumps(item) for item in plans_list),
            f"Expected feat-ui plan in /api/state plans: {plans_list}",
        )
        self.assertTrue(
            any(
                "bob-1" in json.dumps(item) and "feat-ui-alt" in json.dumps(item)
                for item in candidates_list
            ),
            f"Expected bob-1/feat-ui-alt in /api/state candidates: {candidates_list}",
        )

        # Step 7: POST /api/kick force-releases bob-1, clears claims, and blocks bob.
        # Execute host kick with block=True through the live loopback endpoint.
        kick_status, _ = self._http_json(
            "POST",
            "/api/kick",
            payload={"handle": "bob", "block": True},
            headers=valid_origin,
        )
        self.assertEqual(kick_status, 200)

        # Read bob-1 presence and claims directly from disk to verify enforcement.
        bob_presence = json.loads(
            (magi.SEATS_DIR / "bob-1" / "presence.json").read_text(encoding="utf-8")
        )
        bob_claims = json.loads(
            (magi.SEATS_DIR / "bob-1" / "claims.json").read_text(encoding="utf-8")
        )
        self.assertEqual(bob_presence["status"], "released")
        self.assertEqual(bob_claims["claims"], [])
        self.assertIn("bob", magi.load_blocked_handles())

        # Step 8: POST /api/invite returns 200 with a ready-to-paste GitHub invite card.
        # Request a personalized GitHub invite card for a new guest named charlie.
        inv_status, inv_data = self._http_json(
            "POST",
            "/api/invite",
            payload={
                "transport": "github",
                "target": "https://github.com/org/room.git",
                "guest": "charlie",
            },
            headers=valid_origin,
        )
        self.assertEqual(inv_status, 200)
        # Confirm the generated card includes the repository URL, guest handle, and rules.
        card = inv_data.get("invite_card", "")
        self.assertIn("https://github.com/org/room.git", card)
        self.assertIn("charlie", card)
        self.assertIn("AGENTS.md", card)

    def test_tap_in_wizard_end_to_end(self) -> None:
        """Verify tap_in.main() seats a homie cleanly and prints orientation output.

        Imports tap_in lazily so the test suite can be discovered before tap_in.py
        is loaded and exercises the full non-interactive flag-driven tap-in flow.
        """
        # Step 1: Import tap_in lazily inside the test method.
        # Lazy import ensures discovery succeeds even before tap_in.py is loaded.
        import tap_in  # noqa: E402

        # Step 2: Run the tap-in wizard with explicit handle, CLI, and host flags.
        # Capture stdout so we can assert clean orientation output without console noise.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = tap_in.main(["--user", "alice", "--cli", "claude", "--host", "node-1"])
        output = buf.getvalue()

        # Step 3: Verify exit code 0 and persisted presence.json for alice-1.
        # Confirm every seat identity field matches the CLI flags passed to tap_in.
        self.assertEqual(rc, 0)
        presence_path = magi.SEATS_DIR / "alice-1" / "presence.json"
        self.assertTrue(presence_path.exists())
        presence = json.loads(presence_path.read_text(encoding="utf-8"))
        self.assertEqual(presence["seat_id"], "alice-1")
        self.assertEqual(presence["handle"], "alice")
        self.assertEqual(presence["cli"], "claude")
        self.assertEqual(presence["host"], "node-1")
        self.assertEqual(presence["status"], "active")

        # Step 4: Verify clean orientation summary was printed to stdout.
        # Ensure the rendered onboarding banner names the newly assigned seat.
        self.assertTrue(output.strip())
        self.assertIn("alice-1", output)

    def test_https_tls_security_headers_and_csrf_token(self) -> None:
        """Verify live HTTPS/TLS 1.2+, strict security headers, and X-Herder-Token.

        Spins up a real TLS-wrapped loopback Herder server, confirms HSTS/CSP/
        nosniff/DENY headers, confirms POST without X-Herder-Token returns 403,
        and confirms POST with the valid session token returns 200.
        """
        import shutil
        import ssl

        if shutil.which("openssl") is None:
            self.skipTest("openssl not installed on this host")

        # Step 1: Boot a live HTTPS Herder server on an ephemeral loopback port.
        tls_server = herder_gui.create_herder_server(port=0, use_https=True, require_token=True)
        tls_port = tls_server.server_address[1]
        token = getattr(tls_server, "csrf_token", "")
        self.assertTrue(len(token) >= 32)
        tls_thread = threading.Thread(target=tls_server.serve_forever, daemon=True)
        tls_thread.start()

        # Trust only the freshly generated local self-signed cert in this test.
        cert_file = magi.LOCAL_DIR / "tls" / "herder.crt"
        client_ctx = ssl.create_default_context(cafile=str(cert_file))
        base = f"https://127.0.0.1:{tls_port}"
        try:
            # Step 2: GET / over HTTPS and verify all security headers + injected token.
            with urllib.request.urlopen(f"{base}/", context=client_ctx, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                self.assertIn("strict-transport-security", hdrs)
                self.assertIn("content-security-policy", hdrs)
                self.assertEqual(hdrs.get("x-frame-options"), "DENY")
                self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
                self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")
                html = resp.read().decode("utf-8")
                self.assertIn(token, html)

            # Step 3: POST without X-Herder-Token must fail closed with 403.
            bad_req = urllib.request.Request(
                f"{base}/api/collab_mode",
                data=json.dumps({"mode": "pair"}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                urllib.request.urlopen(bad_req, context=client_ctx, timeout=5)
            self.assertEqual(ctx_err.exception.code, 403)

            # Step 4: POST with valid X-Herder-Token succeeds with 200.
            good_req = urllib.request.Request(
                f"{base}/api/collab_mode",
                data=json.dumps({"mode": "pair"}).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Origin": base,
                    "X-Herder-Token": token,
                },
            )
            with urllib.request.urlopen(good_req, context=client_ctx, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["collaboration_mode"], "pair")
                self.assertEqual(body["max_humans"], 2)
        finally:
            tls_server.shutdown()
            tls_server.server_close()


if __name__ == "__main__":
    unittest.main()
