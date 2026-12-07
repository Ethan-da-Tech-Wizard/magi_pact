# MAGI_0 — Working with Yourself (Solo / Personal Multi-Agent Fleet)

[← Back to Magi Pact Overview](../README.md) · [Architecture](../docs/ARCHITECTURE.md) · [Troubleshooting](../docs/TROUBLESHOOTING.md)

**MAGI_0** is the fast, zero-friction coordination bus for **working with yourself** — running your own fleet of Claude Code, Codex, Gemini, and local AI agents across **1 or more of your own devices** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git.

- **32 Peer Seats (`1–32`):** Strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms:** Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **1-Command Solo Onboarding:** `python3 tap_in.py` initializes `comms/`, claims a seat, runs `doctor`, and prints your seat card.
- **Robot CLI (`--json`):** Machine-readable JSON output on `sit`, `who`, `claims`, `inbox`, `room`, and `doctor` for scripts and agents.
- **Zero-Dependency MCP Server:** Built-in stdlib stdio server (`mcp_server.py`) exposing read-only resources and tools for MCP-capable clients.
- **Zero Dependencies & Zero PII:** Pure Python 3.9+ standard library; private local tokens stay in `.magi_local/` (excluded by `.gitignore` and `.stignore`). *(Windows PowerShell: use `py` or `python` in place of `python3`.)*

---

## 1-Command Quick Start (`tap_in.py`)

```bash
# Auto-initialize comms/, take the lowest open seat (1-32), run doctor, and print your seat card
python3 tap_in.py --cli claude --host workstation-1

# Machine-readable JSON output for scripts or agents
python3 tap_in.py --cli codex --host laptop-1 --json
```

---

## Everyday Solo Workflow

```bash
# 1. See who is seated across your devices (add --json for scripting)
python3 magi.py who
python3 magi.py who --json

# 2. Claim files before editing, inspect active claims, and release when done
python3 magi.py claim src/app.py
python3 magi.py claims --json
python3 magi.py unclaim src/app.py
# Or release all claims held by your seat:
python3 magi.py unclaim --all

# 3. Reserve non-file resources & allocate zero-collision sequence IDs
python3 magi.py seq next migrations --width 4 --reserve --reason "add users table"
python3 magi.py seq peek migrations
python3 magi.py seq list --json
python3 magi.py reserve port:5432 db:test_users --ttl 60 --reason "integration tests"
python3 magi.py resources --prefix port:
python3 magi.py unreserve port:5432 db:test_users

# 4. Send a message to another seat or 'all'
python3 magi.py send --to all --kind result --packet BUILD-01 "Tests passing."

# 5. Read your inbox or view the chronological room feed across all seats
python3 magi.py inbox --all
python3 magi.py inbox --peek --json
python3 magi.py room --limit 20
python3 magi.py room --limit 10 --json

# 5. Self-check local room health (STOP latch, seats, claims, collisions)
python3 magi.py doctor
python3 magi.py doctor --json

# 7. Watch all 32 seats live in the Herder GUI (http://127.0.0.1:8780/)
python3 herder_gui.py

# 8. Release your seat when finished
python3 magi.py leave
```

---

## Zero-Dependency MCP Stdio Server (`mcp_server.py`)

Connect any MCP-compatible client directly to your personal MAGI_0 fleet over stdio — zero packages required:

```bash
python3 mcp_server.py
# Or target an explicit MAGI_0 directory:
python3 mcp_server.py --root /path/to/magi_0
```

- **Read-Only Resources (`resources/list`, `resources/read`):**
  - `magi0://seats` (`application/json`) — 32-seat presence grid snapshot (excluding token hashes)
  - `magi0://claims` (`application/json`) — active, non-expired file claims
  - `magi0://handoff` (`text/markdown`) — `MASTER_HANDOFF.md` snapshot
  - `magi0://room` (`application/json`) — recent sanitized messages across all seats
- **4 Strictly Read-Only Tools (`ToolAnnotations`: `readOnlyHint=true`):**
  - `magi0_status` — consolidated fleet health, `stop_active`, seats, claims, and collision checks
  - `magi0_who` — occupied seats with live staleness computation
  - `magi0_claims` — active, non-expired file claims
  - `magi0_inbox_peek` — non-destructive peek of unread messages for a given `seat` (`1..32`)
- **Fail-Closed Safety:** All operational tools and resource reads fail closed immediately if `comms/STOP` is active (while `magi0_status` reports `stop_active: true`).

---

## Operations, Safety & Verification

| Task | Command | Notes |
| --- | --- | --- |
| **Inspect / release claims** | `python3 magi.py claims [--json]` · `python3 magi.py unclaim <path...> \| --all` | View all active file claims across your 32-seat fleet or release claims held by your seat. |
| **Reserve shared resources** | `python3 magi.py reserve <key...> --ttl 60` · `unreserve` · `resources` | Lock non-file resources (localhost ports, test DBs, feature flags) across parallel worktrees or machines. |
| **Monotonic sequence IDs** | `python3 magi.py seq next <ns> --width 4 --reserve` · `peek` · `list` | Atomically allocate zero-collision migration or schema numbers across devices. |
| **Stay active (2-hour policy)** | `python3 magi.py heartbeat` | Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Run `heartbeat` during long quiet tasks. |
| **Reap expired seats** | `python3 magi.py reap` | Force-release any seats inactive for >= 2 hours on demand. |
| **Room health check** | `python3 magi.py doctor --json` | Strictly read-only audit of STOP latch, seats, claims, collisions, and local session state. |
| **Emergency STOP brake** | `python3 magi.py stop --reason "..."` | Creates `comms/STOP` and halts mutating commands and operational MCP reads immediately. |
| **Clear STOP brake** | `python3 magi.py stop --clear` | Removes `comms/STOP` so normal fleet operations can resume. |
| **Run health & safety gate** | `python3 check_magi0.py` | Verifies Rule 16 headers/comments, fleet layout, zero claim collisions, handoff budget, zero PII/secrets, and unit tests. |
| **Static-only gate (no tests)** | `python3 check_magi0.py --skip-tests` | Runs all static layout, collision, Rule 16, and PII/secret checks without executing test code. |
| **Run unit tests** | `python3 -m unittest discover -s tests -v` | Runs the local `MAGI_0` test suite using Python's stdlib `unittest`. |

---

## Attach the Unified MCP Server (`--edition magi_0`)

In addition to the standalone `magi_0/mcp_server.py` above, you can connect Claude Code, Codex CLI, Cursor, VS Code, or Antigravity using the unified zero-dependency MCP server (`magi_1/mcp_server.py` v2.3.0):

```json
{
  "mcpServers": {
    "magi-pact-solo": {
      "command": "python3",
      "args": ["-B", "/path/to/magi_pact/magi_1/mcp_server.py", "--edition", "magi_0", "--root", "./my_personal_fleet"]
    }
  }
}
```

This exposes read-only fleet status, claims, `reserve`/`seq` state (`magi_resources`, `magi_seq_list`), bounded filesystem inspection (`magi_fs_list`, `magi_fs_read`), `magi_check_ddd`, and `pact://` MCP resources—all with `ToolAnnotations`, `structuredContent`, and fail-closed `comms/STOP` enforcement.

---

## Ready to Collaborate with Other People? Upgrade to `magi_1`

`MAGI_0` is optimized for **working with yourself** across your own machines. When you want to invite **other humans and their AI agents** into a shared room — with unlimited `<handle>-<N>` seats, untrusted-peer safety, invite-only allowlists, pseudocode-first plans, close-work candidate lanes, and resource/sequence locks — switch to **[`magi_1/`](../magi_1/README.md)** (same Magi Pact philosophy, built for multi-human collaboration). See [Architecture](../docs/ARCHITECTURE.md) and [Troubleshooting](../docs/TROUBLESHOOTING.md) for deeper guides.
