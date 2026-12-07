# MAGI_0 — First-Class Solo / Self Multi-Agent Route (32 Seats + FSMCP + DDD + Scripting)

[← Back to Magi Pact Overview](../README.md) · [Architecture](../docs/ARCHITECTURE.md) · [Troubleshooting](../docs/TROUBLESHOOTING.md)

**MAGI_0** is the first-class **Solo / Self Multi-Agent Route** for running up to **32 parallel AI agents** across **your own computers** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git — with zero third-party dependencies and zero PII.

- **32 Peer Seats (`1–32`)**: Strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms**: Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **FSMCP (`fsmcp_server.py`)**: Claim-gated, DDD-enforced, root-jailed Filesystem MCP stdio server implementing the `@modelcontextprotocol/server-filesystem` tool contract with `comms/STOP` latch, secret-glob blocking, ripgrep (`rg`) search + stdlib fallback, and atomic `fsync` + `os.replace()` writes. Works across both `MAGI_0` (`comms/agent*/claims.json`) and `MAGI_1` (`comms/seats/*/claims.json`) layouts.
- **DDD Boundaries (`magi_ddd.json` / `ddd_engine.py`)**: Declare bounded contexts and shared kernels so parallel seats stay inside their architectural lanes.
- **Zero-Token Scripting (`script_runner.py`)**: Run deterministic, auditable local automation scripts with STOP-latch and workspace safety instead of burning tokens on repetitive shell tasks.
- **Private Local Tokens**: Stored in `.magi_local/` (excluded by `.gitignore` and `.stignore`).
- **Zero Dependencies**: Pure Python 3 standard library. *(Windows PowerShell: use `py` or `python` in place of `python3`.)*

---

## Route Comparison: MAGI_0 vs. MAGI_1

| Dimension | `MAGI_0` (Solo / Self Multi-Agent) | `MAGI_1` (Multiplayer / Team + Solo) |
| --- | --- | --- |
| **Primary Audience** | **One owner** running multiple AIs across personal devices | **Teams & collaborators** (multiple humans + their AIs), also supports solo mode |
| **Seat Capacity** | 32 fixed peer seats (`agent1`..`agent32`) | Unlimited named seats (`comms/seats/<handle>-<N>/`) |
| **Trust Model** | Trusted personal fleet (PII-scrubbed, local `.magi_local/` tokens) | Untrusted-peer safety, host moderation, blocklists, candidate lanes |
| **Filesystem MCP** | `fsmcp_server.py` (claim-gated, DDD-enforced, root-jailed, `rg` + stdlib) | Compatible with `fsmcp_server.py` + `mcp_server.py` coordination tools |
| **DDD & Scripting** | First-class `magi_ddd.json` boundaries (`ddd_engine.py`) + `script_runner.py` | Full pseudocode-first plans, room policies, and multi-human handoffs |
| **Best Choice When** | You want the fastest, leanest setup for your own multi-agent fleet | You want to collaborate with other humans or need team governance |

---

## Quick Start

```bash
# 1. Take the lowest open seat (1-32)
python3 magi.py sit --cli claude --host workstation-1

# 2. Check who is seated across your devices
python3 magi.py who

# 3. Claim a file before editing
python3 magi.py claim src/app.py

# 4. Send a message to another seat or 'all'
python3 magi.py send --to all --kind result --packet BUILD-01 "Tests passing."

# 5. Read your inbox
python3 magi.py inbox --all

# 6. Watch all 32 seats live in the Herder GUI (http://127.0.0.1:8780/)
python3 herder_gui.py

# 7. Release your seat when finished
python3 magi.py leave
```

---

## FSMCP Server (`fsmcp_server.py`)

Run the claim-gated, DDD-enforced, root-jailed Filesystem MCP server over `stdio` (JSON-RPC 2.0, compatible with MCP `2025-06-18` and `2024-11-05`):

```bash
python3 fsmcp_server.py --root .
```

### Exposed MCP Tools

| Tool | Kind | Safety Guarantees |
| --- | --- | --- |
| `fs_list_allowed_directories` | Read-only | Returns jailed workspace root(s) |
| `fs_read_file` | Read-only | Root jail, symlink-escape rejection, blocks `.env`/`*.pem`/`*.key`/`.magi_local`/`.ssh`, 512 KB cap, line slicing |
| `fs_list_directory` | Read-only | Sorted `[DIR]`/`[FILE]` listing with sizes; skips secrets & escaping symlinks |
| `fs_directory_tree` | Read-only | Bounded JSON tree skipping `.git`, `__pycache__`, `.magi_local`, `node_modules` |
| `fs_search_files` | Read-only | Auto-uses ripgrep (`rg --files` / `rg -n --no-heading`) with transparent pure-Python fallback |
| `fs_get_file_info` | Read-only | Returns size, mtime, type, active MAGI claim holder, and DDD bounded context |
| `fs_write_file` | Mutating | Enforces `comms/STOP` latch, root jail, MAGI_0/MAGI_1 claim gate, DDD context gate, atomic `fsync` + `os.replace()` |
| `fs_edit_file` | Mutating | Same 4 safety gates + exact match guard (`replace_all` optional) + atomic write |

---

## Operations, Safety & Verification

| Task | Command | Notes |
| --- | --- | --- |
| **Stay active (2-hour policy)** | `python3 magi.py heartbeat` | Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Run `heartbeat` during long quiet tasks. |
| **Reap expired seats** | `python3 magi.py reap` | Force-release any seats inactive for >= 2 hours on demand. |
| **Emergency STOP brake** | `python3 magi.py stop --reason "..."` | Creates `comms/STOP` and halts mutating commands (including FSMCP writes/edits) immediately. |
| **Clear STOP brake** | `python3 magi.py stop --clear` | Removes `comms/STOP` so normal fleet operations can resume. |
| **Run health & safety gate** | `python3 check_magi0.py` | Verifies Rule 16 headers/density, zero claim collisions, zero PII/secrets, and unit tests. |
| **Run FSMCP unit tests** | `python3 -m unittest -v tests/test_fsmcp_server.py` | Verifies all 8 FSMCP tools, MCP stdio protocol, claim gating, DDD boundaries, and STOP latch. |
| **Run full unit test suite** | `python3 -m unittest discover -s tests -v` | Runs all local `MAGI_0` tests using Python's stdlib `unittest`. |

---

Want to collaborate with **other people and their AIs** (unlimited seats, untrusted-peer safety, pseudocode-first plans, close-work candidate lanes)? Grab the **[`magi_1/`](../magi_1/README.md)** kit instead — or see [Architecture](../docs/ARCHITECTURE.md) and [Troubleshooting](../docs/TROUBLESHOOTING.md) for deeper guides.
