# MAGI_0 — Personal Multi-Device AI Fleet (32 Seats, Zero PII)

[← Back to Magi Pact Overview](../README.md) · [Architecture](../docs/ARCHITECTURE.md) · [Troubleshooting](../docs/TROUBLESHOOTING.md)

**MAGI_0** is the clean, PII-scrubbed edition of the single-owner multi-device AI fleet bus. Use it across **your own computers** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git.

- **Seats:** **32 seats (`1–32`)**, strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms:** Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **Private Local Tokens:** Stored in `.magi_local/` (excluded by `.gitignore` and `.stignore`).
- **Zero Dependencies:** Pure Python 3 standard library. *(Windows PowerShell: use `py` or `python` in place of `python3`.)*

---

## Quick Start

```bash
# 1. Take the lowest open seat (1-32)
python3 magi.py sit --cli claude --host workstation-1

# 2. Check who is seated across your devices
python3 magi.py who

# 3. Claim files before editing (and inspect or release claims)
python3 magi.py claim src/app.py
python3 magi.py claims --json
python3 magi.py unclaim src/app.py

# 4. Reserve non-file resources & allocate zero-collision sequence IDs
python3 magi.py seq next migrations --width 4 --reserve --reason "add users table"
python3 magi.py seq peek migrations
python3 magi.py seq list --json
python3 magi.py reserve port:5432 db:test_users --ttl 60 --reason "integration tests"
python3 magi.py resources --prefix port:
python3 magi.py unreserve port:5432 db:test_users

# 5. Send a message to another seat or 'all'
python3 magi.py send --to all --kind result --packet BUILD-01 "Tests passing."

# 6. Read your inbox
python3 magi.py inbox --all

# 7. Watch all 32 seats live in the Herder GUI (http://127.0.0.1:8780/)
python3 herder_gui.py

# 8. Release your seat when finished
python3 magi.py leave
```

---

## Operations, Safety & Verification

| Task | Command | Notes |
| --- | --- | --- |
| **Inspect / release claims** | `python3 magi.py claims [--json]` · `python3 magi.py unclaim <path...>` | View all active file claims across your 32-seat fleet or release claims held by your seat. |
| **Reserve shared resources** | `python3 magi.py reserve <key...> --ttl 60` · `unreserve` · `resources` | Lock non-file resources (localhost ports, test DBs, feature flags) across parallel worktrees or machines. |
| **Monotonic sequence IDs** | `python3 magi.py seq next <ns> --width 4 --reserve` · `peek` · `list` | Atomically allocate zero-collision migration or schema numbers across devices. |
| **Fleet health check (JSON)** | `python3 magi.py doctor --json` | Machine-readable health and collision check for scripting-first pipelines. |
| **Stay active (2-hour policy)** | `python3 magi.py heartbeat` | Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Run `heartbeat` during long quiet tasks. |
| **Reap expired seats** | `python3 magi.py reap` | Force-release any seats inactive for >= 2 hours on demand. |
| **Emergency STOP brake** | `python3 magi.py stop --reason "..."` | Creates `comms/STOP` and halts mutating commands across your fleet immediately. |
| **Clear STOP brake** | `python3 magi.py stop --clear` | Removes `comms/STOP` so normal fleet operations can resume. |
| **Run health & safety gate** | `python3 check_magi0.py` | Verifies fleet layout, zero claim collisions, zero PII/secrets, Rule 16, and unit tests. |
| **Static-only gate (no tests)** | `python3 check_magi0.py --skip-tests` | Runs all static layout, collision, Rule 16, and PII/secret checks without executing test code. |
| **Run unit tests** | `python3 -m unittest discover -s tests -v` | Runs the local `MAGI_0` test suite using Python's stdlib `unittest`. |

---

## Attach the Unified MCP Server (`--edition magi_0`)

Connect Claude Code, Codex CLI, Cursor, VS Code, or Antigravity to your personal `MAGI_0` fleet using the unified zero-dependency MCP server (`magi_1/mcp_server.py` v2.3.0):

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

Want to collaborate with **other people and their AIs** (unlimited seats, untrusted-peer safety, pseudocode-first plans, close-work candidate lanes)? Grab the **[`magi_1/`](../magi_1/README.md)** kit instead — or see [Architecture](../docs/ARCHITECTURE.md) and [Troubleshooting](../docs/TROUBLESHOOTING.md) for deeper guides.
