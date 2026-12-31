# MAGI_0 — Working with Yourself (Solo / Personal Multi-Agent Fleet)

[← Back to Magi Pact Overview](../README.md) · [Architecture](../docs/ARCHITECTURE.md) · [OSS Integrations](../docs/OSS_ECOSYSTEM_INTEGRATIONS.md) · [Troubleshooting](../docs/TROUBLESHOOTING.md)

**MAGI_0** is the fast, zero-friction coordination bus for **working with yourself** — running up to **32 parallel AI agents** (Claude Code, Codex, Gemini CLI, local models) across **1 or more of your own devices** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git.

- **32 Peer Seats (`1–32`):** Strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms:** Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **1-Command Solo Onboarding:** `python3 tap_in.py` initializes `comms/`, claims a seat, runs `doctor`, and prints your seat card.
- **Robot CLI (`--json`):** Machine-readable JSON output on `sit`, `who`, `claims`, `inbox`, `room`, and `doctor` for scripts and agents.
- **Coordination MCP (`mcp_server.py`):** Built-in stdlib stdio server exposing read-only fleet resources and tools.
- **Filesystem MCP (`fsmcp_server.py`):** Claim-gated, DDD-enforced, root-jailed Filesystem MCP stdio server implementing the `@modelcontextprotocol/server-filesystem` tool contract with `comms/STOP` latch, secret-glob blocking, ripgrep (`rg`) search + stdlib fallback, and atomic `fsync` + `os.replace()` writes.
- **DDD & Sandboxed Scripting (`ddd_engine.py`, `script_runner.py`, `mise.toml`):** Declarative bounded-context AST import audits (`magi_ddd.json`) and argv-only (`shell=False`) `bwrap`-sandboxable recipes (`magi_scripts.json`) with structured JSON receipts.
- **Zero Dependencies & Zero PII:** Pure Python 3.9+ standard library; private local tokens stay in `.magi_local/` (excluded by `.gitignore` and `.stignore`). *(Windows PowerShell: use `py` or `python` in place of `python3`.)*

---

## Route Comparison: MAGI_0 vs. MAGI_1

| Dimension | `MAGI_0` (Solo / Self Multi-Agent) | `MAGI_1` (Multiplayer / Team + Solo) |
| --- | --- | --- |
| **Primary Audience** | **One owner** running multiple AIs across personal devices | **Teams & collaborators** (multiple humans + their AIs), also supports solo mode |
| **Seat Capacity** | 32 fixed peer seats (`agent1`..`agent32`) | Unlimited named seats (`comms/seats/<handle>-<N>/`) |
| **Trust Model** | Trusted personal fleet (PII-scrubbed, local `.magi_local/` tokens) | Untrusted-peer safety, host moderation, blocklists, candidate lanes |
| **MCP & FSMCP** | `mcp_server.py` (fleet) + `fsmcp_server.py` (claim-gated, DDD-enforced FS) | `mcp_server.py` + compatible with `fsmcp_server.py` & `pact/fsmcp.py` |
| **DDD & Scripting** | `ddd_engine.py` + `script_runner.py` + `mise.toml` | Full pseudocode-first plans, room policies, resource/sequence locks, and multi-human handoffs |
| **Best Choice When** | You want the fastest, leanest setup for your own multi-agent fleet | You want to collaborate with other humans or need team governance |

---

## Try two seats without touching a live room

From the **repository root**, run this check with Python 3.9 or newer.

```sh
python3 tests/test_solo_onboarding.py
```

An `OK` result means two demo seats joined a temporary room, the second
seat was refused a file already claimed by the first, and the second
could claim it after the first left. The temporary room is removed on exit.
This checks sequential claims on one machine. Simultaneous writes or
delayed sync between devices still require coordination.

To start your own room in a fresh checkout, run these commands from the repository root.

```sh
cd magi_0
python3 magi.py sit --cli editor
python3 magi.py who
```

Keep the printed seat number. When multiple agents share a checkout,
pass `--seat N` on every claim, inbox and leave command. The most recent
login changes the default seat. Use generic labels and keep session files,
room data and real work plans out of public commits.

Before coding, document the objective, inputs, full pseudocode, failure
cases and acceptance tests. Claim each exact file, then reread it.
If refused, wait or prepare a separate patch. Explain assumptions and
failure handling in comments. Compare the original bytes before replacing
a file and test the result before releasing it. A CLI claim by itself
cannot stop an editor writing directly.

## Guard a Python edit locally

From `magi_0/`, use your own seat number throughout. This example assumes
seat 1 in a fresh room. Claim the target before drafting the replacement.

```sh
python3 magi.py claim --seat 1 example.py
```

Create `.magi_local/plan-1.md` with the following Markdown headings in order.
Fill each section with at least five words describing your actual change.

```markdown
## Objective
Return the available capacity after reserving one slot.
## Inputs
Read the configured nonnegative integer slot count.
## Pseudocode
Subtract one slot and clamp the result at zero.
## Failures
Reject negative counts before computing remaining capacity.
## Verification
Test zero, one, multiple and negative slot counts.
```

Record the plan and original file **before writing code**.

```sh
python3 planned_edit.py begin --seat 1 example.py
```

Prepare the complete UTF-8 replacement separately in
`.magi_local/candidate.py`. At least 25% of added nonblank lines must be
distinct full-line comments of four or more words. Explain the reasoning
behind assumptions and failure handling. Apply it from a POSIX shell.

```sh
python3 planned_edit.py apply --seat 1 example.py < .magi_local/candidate.py
```

Test your change before releasing the claim. If the plan, claim or file
changed, compare both versions and reconcile them before running `begin`
again. Each successful apply consumes its receipt. Running `begin` replaces
the previous baseline. Keep `.magi_local/` private.

This optional command serializes local participants using it. Direct
editor writes, independent clones and delayed sync can still race. A
crash can leave `.magi_local/planned-edit.lock`. Verify no writer remains
before removing that empty directory. Review the plan and code yourself,
since structural checks cannot determine whether explanations are correct.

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

## Zero-Dependency MCP Servers (`mcp_server.py` & `fsmcp_server.py`)

### 1. Fleet Coordination MCP (`mcp_server.py`)

```bash
python3 mcp_server.py
# Or target an explicit MAGI_0 directory:
python3 mcp_server.py --root /path/to/magi_0
```

- **Read-Only Resources:** `magi0://seats`, `magi0://claims`, `magi0://handoff`, `magi0://room`
- **4 Strictly Read-Only Tools (`readOnlyHint=true`):** `magi0_status`, `magi0_who`, `magi0_claims`, `magi0_inbox_peek`
- **Fail-Closed Safety:** All operational tools and resource reads fail closed immediately if `comms/STOP` is active.

### 2. Claim-Gated, DDD-Enforced Filesystem MCP (`fsmcp_server.py`)

```bash
python3 fsmcp_server.py --root .
```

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
| **Inspect / release claims** | `python3 magi.py claims [--json]` · `python3 magi.py unclaim <path...> \| --all` | View all active file claims across your 32-seat fleet or release claims held by your seat. |
| **Reserve shared resources** | `python3 magi.py reserve <key...> --ttl 60` · `unreserve` · `resources` | Lock non-file resources (localhost ports, test DBs, feature flags) across parallel worktrees or machines. |
| **Monotonic sequence IDs** | `python3 magi.py seq next <ns> --width 4 --reserve` · `peek` · `list` | Atomically allocate zero-collision migration or schema numbers across devices. |
| **Stay active (2-hour policy)** | `python3 magi.py heartbeat` | Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Run `heartbeat` during long quiet tasks. |
| **Reap expired seats** | `python3 magi.py reap` | Force-release any seats inactive for >= 2 hours on demand. |
| **Room health check** | `python3 magi.py doctor --json` | Strictly read-only audit of STOP latch, seats, claims, collisions, and local session state. |
| **DDD boundary audit** | `python3 ddd_engine.py check --json` | Audits Python AST and JS/TS imports against `magi_ddd.json` bounded contexts and ACL entrypoints. |
| **Sandboxed script recipes** | `python3 script_runner.py list` | Runs allowlisted `magi_scripts.json` recipes (`shell=False`) with optional external `bwrap` sandbox and JSON receipts. |
| **Emergency STOP brake** | `python3 magi.py stop --reason "..."` | Creates `comms/STOP` and halts mutating commands (including FSMCP writes/edits) and operational MCP reads immediately. |
| **Clear STOP brake** | `python3 magi.py stop --clear` | Removes `comms/STOP` so normal fleet operations can resume. |
| **Run health & safety gate** | `python3 check_magi0.py` | Verifies Rule 16 headers/comments, fleet layout, zero claim/resource collisions, handoff budget, zero PII/secrets, and unit tests. |
| **Static-only gate (no tests)** | `python3 check_magi0.py --skip-tests` | Runs all static layout, collision, Rule 16, and PII/secret checks without executing test code. |
| **Run unit tests** | `python3 -m unittest discover -s tests -v` | Runs the full local `MAGI_0` test suite using Python's stdlib `unittest`. |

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
