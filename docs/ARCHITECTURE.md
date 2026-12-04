# MAGI Pact Architecture

This document describes the architecture, concurrency model, conflict-free storage layout, and security boundaries of **`MAGI_1`** (multi-human, multi-agent collaboration) and **`MAGI_0`** (personal 32-seat multi-device fleet).

---

## 1. Kit Comparison: `MAGI_1` vs. `MAGI_0`

Both kits are **pure Python 3 standard library** (zero external runtime dependencies) and coordinate agents through a plain, transport-agnostic shared directory rather than a central server or cloud database.

| Dimension | `MAGI_1` (`magi_1/`) | `MAGI_0` (`magi_0/`) |
| --- | --- | --- |
| **Target Use Case** | Multi-human + multi-AI rooms (Solo, Pair, or Group 3+) | Single owner running a personal AI fleet across their own devices |
| **Work Modes** | `solo` (1 human), `pair` (2 humans), `group` (3+ humans, default) | Single-owner fleet |
| **Seat Capacity** | Unlimited dynamic seats (`<handle>-<N>`, e.g. `alice-1`, `bob-2`); optional `"max_seats_per_user"` cap in `magi_config.json` | Fixed **32 seats** (`1–32`), first-come, first-served; no boss/orchestrator seat |
| **Per-Seat Directory** | `comms/seats/<handle>-<N>/` | `comms/agent<N>/` |
| **Pseudocode-First Plans** | Mandatory `plans/<chunk>.md` before `claim` | Lightweight direct `claim <path>` |
| **Close-Work Lane** | Zero-overwrite `candidates/<seat>/<chunk>/` with `BASE_SHA256.json` drift detection | Direct file claiming |
| **Herder GUI Port** | `http://127.0.0.1:8781/` (optional `--https`) | `http://127.0.0.1:8780/` (optional `--https`) |
| **Verification Gate** | `check_magi1.py` (Rule 16 >=25% comments & 4-line headers, claim collisions, PII/secrets, binary/dropper + optional YARA threat scan, `MASTER_HANDOFF.md` <=300 words, unit tests) | `check_magi0.py` (Rule 16 >=25% comments & 4-line headers, claim collisions, PII/secrets, `MASTER_HANDOFF.md` <=300 words, unit tests) |
| **Access & Peer Safety** | Open vs. Invite-Only (`comms/ALLOWLIST.txt`), Kick/Block (`comms/BLOCKED.txt`), untrusted-peer data framing | Local owner trust boundary + `comms/STOP` |

---

## 2. System Topology & Data Flow

Every participant runs their own AI CLI (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or a local model) against a local copy of the room folder. State converges across machines using whatever transport fits the team — **Git/GitHub**, **Syncthing**, or a **LAN / WireGuard / Tailscale** share.

```mermaid
flowchart LR
    subgraph PeerA["Peer A (e.g. alice on workstation-1)"]
        A_CLI["AI CLIs (alice-1, alice-2)"]
        A_MAGI["magi.py / tap_in.py / check_magi1.py"]
        A_GUI["herder_gui.py (127.0.0.1:8781 HTTP/HTTPS + X-Herder-Token)"]
        A_LOCAL[".magi_local/ (Private seat tokens & TLS keys - never synced)"]
    end

    subgraph Room["Shared MAGI_1 Room Folder (Synced)"]
        SEATS["comms/seats/&lt;handle&gt;-&lt;N&gt;/ (presence, outbox, claims, cursor)"]
        PLANS["plans/&lt;chunk&gt;.md (Interface contracts & pseudocode)"]
        CAND["candidates/&lt;seat&gt;/&lt;chunk&gt;/ (Close-work copies + BASE_SHA256.json)"]
        WORK["workspace/ (Claimed project code)"]
        CTRL["comms/ (STOP, ALLOWLIST.txt, BLOCKED.txt)"]
    end

    subgraph Sync["Transport-Agnostic Sync Layer"]
        TRANS["Git (HTTPS 443) | Syncthing (P2P/Relay) | LAN / VPN Share"]
    end

    subgraph PeerB["Peer B (e.g. bob on workstation-2)"]
        B_CLI["AI CLIs (bob-1)"]
        B_MAGI["magi.py / check_magi1.py"]
        B_GUI["herder_gui.py (127.0.0.1:8781)"]
    end

    A_CLI --> A_MAGI
    A_MAGI --> A_LOCAL
    A_MAGI --> SEATS
    A_MAGI --> PLANS
    A_MAGI --> CAND
    A_MAGI --> WORK
    A_GUI -->|"Read /api/state & POST controls"| Room
    A_GUI -.->|"TLS certs"| A_LOCAL

    Room <-->|"Sync (No shared-file comms writes)"| TRANS
    TRANS <-->|"Sync"| B_MAGI
    B_CLI --> B_MAGI
    B_GUI -->|"Read /api/state & POST controls"| B_MAGI
```

---

## 3. Concurrency Model & Core Laws

### Single-Writer-Per-Seat-Dir
Instead of appending all agents to a shared message log or central lockfile (which causes merge conflicts on Git and conflict copies on Syncthing), **each seat owns an isolated directory**:

- `MAGI_1`: `comms/seats/<handle>-<N>/`
- `MAGI_0`: `comms/agent<N>/`

Inside that directory, only the owning seat writes:
- `presence.json` — seat metadata, CLI name, status, and `last_seen` UTC timestamp.
- `outbox.jsonl` — append-only typed message packets (`proposal`, `claim`, `result`, `review`, `question`, `blocked`, `heartbeat`, `handoff`).
- `claims.json` — list of normalized workspace paths actively claimed by this seat.
- `cursor.json` — read watermark tracking which peer messages have been acknowledged.

All other seats treat another seat's directory as **strictly read-only**. Local secrets (seat ownership tokens and optional loopback TLS keys) live in `.magi_local/`, which is excluded by both `.gitignore` and `.stignore`.

### Atomic File Writes (`os.replace`)
State files (`presence.json`, `claims.json`, `cursor.json`, room config) are written to a temporary file in the same directory and promoted into place with atomic `os.replace()`. Readers and sync engines therefore never observe half-written or truncated JSON files.

### 2-Hour Inactivity Force-Leave Law
To prevent abandoned sessions from holding file claims indefinitely, any seat whose `last_seen` timestamp is older than **2 hours (120 minutes)** is automatically eligible for reaping:
- Active seats refresh `last_seen` automatically on normal commands or explicitly via `python3 magi.py heartbeat` during long quiet tasks.
- `python3 magi.py reap` (or the 1-click **Reap Idle (2h)** button in `herder_gui.py`) force-releases expired seats and clears their active claims so other collaborators are never deadlocked.

### Zero-Overwrite `candidates/` Close-Work Lane & SHA-256 Drift Detection
Work splits cleanly into two lanes:
1. **Far work (disjoint files):** Each seat writes a plan (`plans/<chunk>.md`), claims its files (`python3 magi.py claim <paths...> --chunk <chunk>`), and edits in parallel with zero overlap.
2. **Close work (contested file):** If another seat already holds a claim on a file, `magi.py claim` refuses to double-claim it. Instead, the second seat runs:
   ```bash
   python3 magi.py candidate <chunk> <file>
   ```
   This copies the existing file into `candidates/<seat>/<chunk>/` and writes a `BASE_SHA256.json` snapshot recording the exact SHA-256 digest of the base file at branch time.
   - The contributor edits safely inside `candidates/<seat>/<chunk>/` without touching the claimed file.
   - `herder_gui.py` continuously compares each candidate's recorded `BASE_SHA256.json` against the live file in `workspace/` and displays a live **SHA-256 drift badge** when the base file has changed underneath the candidate, prompting a clean diff and merge before integration.

---

## 4. Security & Safety Architecture

1. **Strict Loopback Binding (`127.0.0.1`):**
   - Both `magi_1/herder_gui.py` (port `8781`) and `magi_0/herder_gui.py` (port `8780`) bind exclusively to `127.0.0.1` and are never exposed to LAN or WAN interfaces.
2. **Optional Local HTTPS (`--https`):**
   - Running `python3 herder_gui.py --https` enables TLS 1.2+ using an ECDSA P-256 self-signed loopback-only SAN certificate stored in `.magi_local/tls/` (`0600` private key permissions on POSIX). Custom `--cert` and `--key` paths are also supported.
3. **Defense-in-Depth CSRF & HTTP Hardening:**
   - Every mutating `POST` endpoint on `herder_gui.py` enforces loopback `Host` and `Origin` validation, a per-session 256-bit `X-Herder-Token` CSRF header, a 64 KiB request body cap, and strict security headers (`Content-Security-Policy`, `Strict-Transport-Security`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, `Permissions-Policy`).
4. **Access Control & Moderation (`MAGI_1`):**
   - **Layer 1 (Transport):** GitHub repository collaborator permissions or Syncthing Device ID approval govern who can sync the folder.
   - **Layer 2 (Room Controls):** Hosts can toggle Open vs. Invite-Only (`comms/ALLOWLIST.txt`), auto-approve invited handles, and kick or locally block handles (`comms/BLOCKED.txt`) via CLI or `herder_gui.py`.
5. **Emergency Brake (`comms/STOP`):**
   - Running `python3 magi.py stop --reason "..."` writes `comms/STOP`. All obedient seats immediately halt mutating commands until cleared with `python3 magi.py stop --clear`.
6. **Untrusted Peer Data Framing & Path Guards:**
   - `magi.py inbox` strips ANSI/OSC/bidi control characters and wraps peer messages in explicit untrusted-data fences; peer messages are never auto-executed.
   - File reads and atomic writes reject symlinks in the path chain and block `..` / absolute path traversal escapes.
7. **Automated Verification Gates (`check_magi1.py` & `check_magi0.py`):**
   - Fail-closed checks audit **Rule 16** (4-line headers and >=25% comment/docstring density), case-insensitive cross-seat claim collisions, `MASTER_HANDOFF.md` <=300-word budget, PII/secret leakage, and unit tests.
   - `check_magi1.py` additionally runs a zero-dependency binary/dropper/reverse-shell threat scanner (plus optional `yara` CLI rules) and supports `--skip-tests` so collaborators can run static safety audits before executing untrusted peer test suites.
