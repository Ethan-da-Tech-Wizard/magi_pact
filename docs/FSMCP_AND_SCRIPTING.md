# FSMCP, Executable DDD & Scripting (Code Mode) in MAGI Pact

MAGI Pact implements three cutting-edge 2025–2026 multi-agent engineering patterns using **zero third-party runtime dependencies** (Python 3.9+ stdlib) while interoperating cleanly with best-in-class MIT/Apache-2.0 open-source tools:

1. **FSMCP (Filesystem-Backed Progressive-Disclosure MCP)** — avoids 40–50 tool schema bloat.
2. **Executable DDD + Open-Source Boundary Interop** — enforces bounded contexts before merge.
3. **Scripting / Code Mode + Non-File Resource Locks** — replaces noisy tool-call ping-pong with deterministic batched scripts and atomic sequence/port reservations.

---

## 1. FSMCP: Progressive Disclosure Instead of 47 Flat Tools

Flat MCP servers with 40–50 tools consume 55K–134K tokens upfront and reduce tool selection accuracy. Following **Anthropic's Code Execution with MCP** pattern, **MCP Progressive Disclosure (SEP #1888 / ProDisco)**, and the **MCP `2026-07-28` specification** (`server/discover`, deterministic cacheable `tools/list`, `resources/list`, `resources/read`, `structuredContent`):

- **Only 4 deterministic tools** (`magi_discover`, `magi_preflight`, `magi_read_uri`, `magi_verify`) — alphabetically ordered for prompt-cache stability.
- **6 browsable `magi://` MCP Resources** (`magi://manifest`, `magi://seats`, `magi://claims`, `magi://resources`, `magi://contexts`, `magi://scripts`).
- **3 progressive detail tiers** via `magi_discover(query, detail="name_only" | "summary" | "full_schema")`.
- **Filesystem Export (`--export-fs`)** so agents with native file/bash tools can browse the entire capability index in <1,000 tokens without even running an MCP client.

```bash
# Run the progressive-disclosure FSMCP stdio server (works for both magi_0 & magi_1)
python3 -m pact.fsmcp --root .

# Or export a lightweight progressive-disclosure filesystem tree
python3 -m pact.fsmcp --root . --export-fs .magi_fs
```

---

## 2. Executable DDD & Open-Source Interop (Don't Reinvent)

Instead of leaving Domain-Driven Design as prose in a Markdown doc, `pact.ddd` enforces bounded contexts deterministically and automatically interoperates with MIT open-source tools when present in your repo:

| Tool / Standard | License | How `pact.ddd` Uses It |
| :--- | :--- | :--- |
| **`tach`** (`tach-org/tach`) | MIT | Auto-detected when `tach.toml` + `tach` CLI exist; runs `tach check` cleanly (`shell=False`) |
| **`dependency-cruiser`** (`sverweij/dependency-cruiser`) | MIT | Auto-detected when `.dependency-cruiser.*` + `depcruise` exist |
| **`beads`** (`gastownhall/beads`) | MIT | Reads `.beads/issues.jsonl` directly (zero subprocesses) to surface unblocked tasks in `preflight` |
| **Built-in Python AST fallback** | MIT / Apache-2.0 | Zero-dependency `ast` import scanner enforcing `depends_on` & `public_api` boundaries in `magi_contexts.json` |

```bash
# Initialize a starter bounded-context map
python3 -m pact.ddd init --root .

# Run compact (~120 token) session preflight for target files
python3 -m pact.ddd preflight --root . --paths src/billing/invoice.py --json

# Verify bounded-context imports + external MIT enforcers
python3 -m pact.ddd check --root . --json
```

---

## 3. Scripting (Code Mode) & Non-File Resource Locks

Inspired by **Cloudflare Code Mode**, **Anthropic Programmatic Tool Calling (PTC)**, and Robot `--json` CLIs (`am robot`, `bd ready --json`), `pact.sdk.MagiRoom` lets an agent batch preflight, sequence allocation, port reservation, DDD verification, and cross-worktree conflict checks in one 10-line Python script:

```python
import json
from pact.sdk import MagiRoom

with MagiRoom(root=".", holder="seat-02", auto_release=True) as room:
    pre = room.preflight(paths=["src/billing/invoice.py"])
    mig = room.next_seq("migration", width=4, seed_dir="migrations", intent="add_invoices")
    port = room.reserve("port:auto", port_range=(3100, 3199), intent="dev server")
    conflicts = room.check_conflicts(base="origin/main", migration_dir="migrations")
    print(json.dumps({"migration": mig["value"], "port": port["name"], "ok": conflicts["ok"]}))
```

- **Shared across all `git worktree` checkouts automatically** via `<git-common-dir>/magi_resources.json` with `fcntl.flock` + atomic `os.replace`.
- **Auto-releases temporary leases** (`port`, `db`, `schema`, `env`, `lockfile`) when the `with` block exits, while **never reusing** monotonic sequence numbers (`migration`, `adr`).
- **Pre-push & CI safety net:** `python3 -m pact.resources check-conflicts --base origin/main --migration-dir migrations`.
