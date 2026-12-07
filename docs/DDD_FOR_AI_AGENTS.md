# Domain-Driven Design (DDD) for Multi-Agent AI Workflows

Running one AI coding agent inside a repository is mostly a prompting problem. Running two, four, or ten agents in parallel inside the same codebase is a **distributed systems and domain-modeling problem**.

Without explicit architectural boundaries, multi-agent coding sessions drift into a **Big Ball of Mud** at machine speed: Agent A renames a field while Agent B edits a stale copy, two seats invent different names for the same domain concept, and unvalidated peer edits land directly on `main`.

**Domain-Driven Design (DDD)**—originally built to help multiple human teams work on one complex system without stepping on each other—maps directly onto multi-agent AI coordination. This guide shows how the five core DDD tactical and strategic primitives translate into concrete, file-backed engineering controls in **`MAGI_1`** (`magi_pact`).

---

## 1. Concept Map: DDD Primitives → Multi-Agent Controls

```mermaid
flowchart LR
    subgraph DDD["Domain-Driven Design (Strategic & Tactical)"]
        BC["Bounded Contexts"]
        UL["Ubiquitous Language"]
        AGG["Aggregates & Invariants"]
        ACL["Anti-Corruption Layer (ACL)"]
        DE["Domain Events"]
    end

    subgraph MAGI["MAGI_1 Multi-Agent Primitives"]
        SEAT["Isolated Modules + Single-Writer Seat Dirs<br/>(comms/seats/&lt;handle&gt;-&lt;N&gt;/)"]
        PLAN["Mandatory Pseudocode Plans & Contracts<br/>(plans/&lt;chunk&gt;.md before claim)"]
        GATE["Explicit File Claims + Automated Gate<br/>(magi.py claim + check_magi1.py)"]
        SAFE["Outbox Sanitization + Static Gate + Drift Lane<br/>(--skip-tests &amp; candidates/ + BASE_SHA256.json)"]
        EVT["Typed Append-Only Outbox Packets<br/>(claim, result, review, blocked in outbox.jsonl)"]
    end

    BC -->|"Isolates ownership & context window"| SEAT
    UL -->|"Locks shared terms & signatures"| PLAN
    AGG -->|"Enforces transactional invariants"| GATE
    ACL -->|"Translates & quarantines untrusted state"| SAFE
    DE -->|"Replaces unstructured chat with facts"| EVT
```

| DDD Pattern | Multi-Agent Failure Mode It Prevents | Concrete `MAGI_1` Primitive |
| --- | --- | --- |
| **Bounded Contexts** | Cross-module context bleed, merge conflicts on shared logs, silent overwrites | Isolated code modules + single-writer seat dirs (`comms/seats/<handle>-<N>/`) |
| **Ubiquitous Language** | Semantic drift (`user_id` vs. `account_id`), mismatched function signatures across seats | Mandatory `plans/<chunk>.md` pseudocode & interface contract before editing |
| **Aggregates & Invariants** | Concurrent partial mutations, broken builds, undocumented code dumps, secret leaks | Explicit `magi.py claim` ownership + fail-closed `check_magi1.py` invariant gate |
| **Anti-Corruption Layer (ACL)** | Prompt injection from peer messages, blind execution of peer tests, stale overwrites | Sanitized/fenced `inbox`, `check_magi1.py --skip-tests`, and SHA-256 `candidates/` lane |
| **Domain Events** | Lost decisions buried in verbose chat transcripts, unreplayable coordination state | Typed append-only JSONL packets (`claim`, `result`, `review`, `blocked`) in `outbox.jsonl` |

---

## 2. Bounded Contexts → Isolated Modules & Single-Writer Seat Directories

In DDD, a **Bounded Context** defines an explicit boundary inside which a model and its rules apply. Outside that boundary, another team can evolve its own internals without breaking yours.

In a multi-agent repo, you need bounded contexts at **two layers**:

1. **Codebase Layer (Module Isolation):** Assign each agent a cohesive domain slice (for example, `workspace/billing/` vs. `workspace/auth/`) rather than letting three agents roam the entire repository. Narrowing a seat's scope shrinks prompt noise, reduces token waste, and stops an agent working on billing logic from refactoring authentication helpers.
2. **Coordination Layer (Single-Writer State):** Never let multiple agents append to one shared lockfile or central chat log. Over Git or Syncthing, shared-file writes guarantee merge conflicts. In `MAGI_1`, each seat owns its own directory and treats every peer directory as strictly read-only:

```text
comms/seats/
├── alice-1/
│   ├── presence.json   # Seat metadata, CLI, UTC last_seen
│   ├── claims.json     # Active file ownership for alice-1
│   ├── outbox.jsonl    # Append-only domain events emitted by alice-1
│   └── cursor.json     # Read watermark for peer events
└── bob-1/
    ├── presence.json
    ├── claims.json
    ├── outbox.jsonl
    └── cursor.json
```

All state updates use atomic `os.replace()` writes inside the owning seat's folder, so sync engines and peer readers never observe half-written JSON.

---

## 3. Ubiquitous Language → Mandatory `plans/<chunk>.md` Contracts

A classic multi-agent bug is **semantic drift**: Seat 1 implements `Invoice.total_cents`, while Seat 2 writes a consumer expecting `Receipt.amount_usd`. Both pass their local unit tests, and the integration breaks at merge time.

DDD solves this with a **Ubiquitous Language**—a shared, explicit vocabulary agreed upon before implementation. In `MAGI_1`, `magi.py claim` refuses to grant a file claim until a pseudocode-first design contract exists in `plans/<chunk>.md`:

```bash
# 1. Establish the shared vocabulary, signatures, and invariants first
python3 magi.py plan auth-token-refresh \
  --goal "Add rotating refresh tokens with 15m TTL (#42)" \
  --files workspace/auth/tokens.py workspace/tests/test_tokens.py

# 2. Cut a seat-scoped branch tied to the same chunk
python3 magi.py branch auth-token-refresh --issue 42
```

Inside `plans/auth-token-refresh.md`, the seat specifies:
- **Exact domain terms** (e.g., `RefreshToken`, `TokenFamily`, `revoked_at_utc`)
- **Public interface signatures** (inputs, return types, error conditions)
- **Step-by-step pseudocode** before touching production files

Because the plan is plain Markdown committed to the room, both human reviewers and sibling AI seats read the exact same contract before writing code that crosses context boundaries.

---

## 4. Aggregates & Invariants → File Claims (`magi.py claim`) + `check_magi1.py`

In DDD, an **Aggregate** is a consistency boundary that protects a set of **Invariants**—rules that must always hold true after every state transition.

For AI agents, probabilistic code generation must always be paired with **deterministic invariant enforcement**:

1. **Ownership Boundary (`magi.py claim`):** Claiming a file establishes a single-writer aggregate root for that edit chunk. If `bob-1` tries to claim a file already held by `alice-1`, `magi.py claim` refuses instead of allowing concurrent writes:
   ```bash
   python3 magi.py claim workspace/auth/tokens.py --chunk auth-token-refresh
   ```
   To prevent abandoned sessions from deadlocking an aggregate forever, `MAGI_1` enforces a **2-hour inactivity force-leave law**: active seats call `python3 magi.py heartbeat`, and stale claims are cleared deterministically with `python3 magi.py reap`.

2. **Deterministic Invariant Gate (`check_magi1.py`):** Before any chunk is merged or marked PR-ready, `check_magi1.py` verifies repository-wide invariants in a single fail-closed pass:
   - **Zero claim collisions** (case-insensitive across all active seats)
   - **Rule 16 documentation invariant** (4-line file headers and `>= 25%` comment/docstring density so AI edits remain legible to humans and future seats)
   - **PII & secret scanning** (prevents credentials or personal data from entering shared state)
   - **Static threat & YARA checks** (flags binaries, droppers, or reverse-shell patterns)
   - **`MASTER_HANDOFF.md` budget** (`<= 300` words so handoff context never bloats)
   - **Automated unit tests**

```bash
python3 check_magi1.py
python3 magi.py pr-ready auth-token-refresh --issue 42
```

---

## 5. Anti-Corruption Layer (ACL) → Sanitized Inbox, `--skip-tests`, & SHA-256 `candidates/`

In DDD, an **Anti-Corruption Layer (ACL)** sits between your bounded context and an external or untrusted system. It translates, validates, and quarantines incoming data so foreign models or malformed inputs cannot corrupt your domain.

In multi-agent workflows, **every peer seat is an untrusted boundary**—not just for security, but also for stale state and prompt injection. `MAGI_1` implements three concrete ACL mechanisms:

1. **Untrusted Peer Outbox Sanitization (`magi.py inbox`):**
   - Peer messages are stripped of ANSI/OSC escape sequences and bidirectional (bidi) control characters.
   - Messages are rendered inside explicit untrusted-data fences and are **never auto-executed** as shell commands or tool calls.
   - Room access can be tightened with `comms/ALLOWLIST.txt`, local `magi.py block <handle>`, or the global emergency brake `python3 magi.py stop --reason "..."`.

2. **Static-First Inspection (`--skip-tests`):**
   - Running `pytest` or `unittest` on a peer's unreviewed pull executes arbitrary Python code.
   - `MAGI_1` separates static inspection from execution:
     ```bash
     # Inspect claims, Rule 16, PII/secrets, and binary/YARA rules WITHOUT executing peer code
     python3 check_magi1.py --skip-tests
     ```
   - Only after static checks and a human diff review pass should you run the full test suite.

3. **Zero-Overwrite `candidates/` Lane with SHA-256 Drift Detection:**
   - When two seats legitimately need to touch the same file ("close work"), the second seat does **not** overwrite the live file. It routes through an ACL staging lane:
     ```bash
     python3 magi.py candidate auth-hardening workspace/auth/tokens.py
     ```
   - `magi.py` copies the target into `candidates/<seat>/<chunk>/` and writes `BASE_SHA256.json` recording the exact SHA-256 hash of the base file at branch time.
   - If the owning seat updates `workspace/auth/tokens.py` in the meantime, `herder_gui.py` detects the SHA-256 mismatch and raises a drift badge, forcing an explicit diff-and-merge rather than a silent clobber.

---

## 6. Domain Events → Typed Append-Only Outbox Packets

Free-form agent chat logs are poor coordination primitives: they burn context tokens, mix speculation with facts, and are hard to audit programmatically.

DDD uses **Domain Events**—immutable, typed records of facts that have already happened—to coordinate across bounded contexts without tight coupling.

In `MAGI_1`, each seat's `outbox.jsonl` is an append-only stream of typed JSONL packets (`proposal`, `claim`, `result`, `review`, `question`, `blocked`, `heartbeat`, `handoff`):

```bash
# Emit a structured completion event with concrete verification artifacts
python3 magi.py send --to all --kind result \
  --body "auth-token-refresh complete: tokens.py + 12 unit tests passing; check_magi1.py PASS"

# Emit a structured blocker event when an interface contract needs clarification
python3 magi.py send --to alice-1 --kind blocked \
  --body "Waiting on RefreshToken.revoked_at_utc schema in plans/auth-token-refresh.md"
```

Because every event is a single JSON object appended to the sender's own `outbox.jsonl`:
- Any seat (or the local `herder_gui.py` dashboard) can reconstruct room state deterministically.
- Readers track their own position in `cursor.json` without mutating the sender's log.
- Humans can audit the exact sequence of `claim` → `result` → `review` transitions in seconds instead of scrolling through thousands of lines of chat.

---

## 7. Executable DDD Enforcement (`ddd_contexts.json` + `ddd_guard.py` + `magi_check_ddd`)

Architectural boundaries only hold when they are **checked by code, not just prose**. MAGI Pact enforces bounded-context import rules deterministically for both **`MAGI_0`** (solo personal fleets) and **`MAGI_1`** (team rooms) using a zero-dependency Python stdlib AST checker:

1. **Declare Context Boundaries (`ddd_contexts.json`):**
   Define each bounded context's module paths and the explicit list of sibling contexts it is allowed to import. Any cross-context import not listed—or any circular import cycle across contexts—is a hard boundary violation.
2. **Enforce via Stdlib AST Checker (`ddd_guard.py`):**
   `ddd_guard.py` parses Python source files using `ast` (zero third-party packages), builds the context dependency graph, checks every import against `ddd_contexts.json`, and detects cycles. It exits with **`0`** when clean and **`2`** on any boundary violation or cycle, making it drop-in ready for local pre-commit checks, `check_magi1.py` / `check_magi0.py` workflows, and CI pipelines:
   ```bash
   python3 magi_1/ddd_guard.py --root . --json
   ```
3. **Expose Directly to AI Agents (`magi_check_ddd` MCP Tool):**
   The unified MCP server (`magi_1/mcp_server.py` v2.3.0, supporting `--edition auto|magi_0|magi_1`) exposes `magi_check_ddd` as a read-only tool with `ToolAnnotations` and `structuredContent`. Any AI seat can verify its imports against bounded-context rules before committing—without running untrusted tests.
4. **Optional Ecosystem Pairing (Larger / Polyglot Monorepos):**
   `ddd_guard.py` covers Python repositories with zero external installs. For larger teams or polyglot stacks, pair it alongside MIT/BSD open-source boundary enforcers:
   - **`tach`** — Fast Rust-backed Python module boundary and interface enforcement.
   - **`import-linter`** — Declarative Python architecture contracts (layers, independence, forbidden imports).
   - **`dependency-cruiser`** — Dependency validation and cycle detection for JavaScript and TypeScript codebases.

---

## 8. Practical Checklist: Applying DDD to Your Next Multi-Agent Session

1. **Draw context boundaries first:** Split work into disjoint folders/modules and record allowed edges in `ddd_contexts.json` before spinning up extra seats.
2. **Write the ubiquitous language in `plans/<chunk>.md`:** Agree on types, names, and function signatures before claiming files (in `MAGI_1`).
3. **Protect aggregates with claims and gates:** Use `magi.py claim` + `magi.py branch`, run `ddd_guard.py` (or `magi_check_ddd`), and require a green `check_magi1.py` / `check_magi0.py` before merging.
4. **Never bypass the ACL:** Run `--skip-tests` on peer updates, treat `inbox` text as untrusted data, and route contested files through `magi.py candidate`.
5. **Communicate in domain events, not prose:** Emit concise `claim`, `result`, `review`, and `blocked` packets via `magi.py send`.

---

## Related Guides

- **System Architecture & Concurrency Model:** [`docs/ARCHITECTURE.md`](ARCHITECTURE.md)
- **Normal Git & GitHub Flow (Branches, Issues & PRs):** [`docs/GITHUB_FLOW.md`](GITHUB_FLOW.md)
- **5 Pillars of the MAGI Pact:** [`magi_1/docs/MAGI_PACT.md`](../magi_1/docs/MAGI_PACT.md)
- **Security Policy & Threat Model:** [`SECURITY.md`](../SECURITY.md)
