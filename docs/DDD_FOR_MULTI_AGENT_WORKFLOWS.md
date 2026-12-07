# Domain-Driven Design (DDD) for Multi-Agent AI Workflows

> **Executive Summary:** Large Language Models operate probabilistically; production repositories require deterministic invariants. Running multiple AI coding agents in one shared repo without architectural boundaries produces a distributed *Big Ball of Mud*—silent file overwrites, semantic drift across models, merge conflicts on shared logs, and unverified peer code entering `main`.
>
> **MAGI Pact (`MAGI_1`)** solves this by mapping classic **Domain-Driven Design (DDD)** strategic and tactical patterns directly onto plain, zero-dependency Git and filesystem primitives.

---

## Quick-Reference Mapping: DDD to `MAGI_1`

| DDD Building Block | Multi-Agent Failure Mode Without It | Concrete `magi_pact` Primitive |
| :--- | :--- | :--- |
| **Bounded Context** | Agents cross-contaminate state, overwrite peer files, and collide on shared logs | Single-writer seat dirs (`comms/seats/<handle>-<N>/`), isolated Git branches (`magi/<seat>/<chunk>`), and scoped chunks (`plans/<chunk>.md`) |
| **Ubiquitous Language** | Claude, Codex, Gemini, Cursor, and local LLMs invent incompatible APIs, field names, and edge-case semantics | Mandatory pseudocode-first specs (`plans/<chunk>.md`), explicit interface contracts, and automated `Rule 16` self-documenting code headers |
| **Aggregates & Invariants** | Agents mutate contested files concurrently or bypass safety rules via prompt drift | Explicit file ownership locks (`claims.json`), zero-overwrite `candidates/<seat>/<chunk>/` lane with `BASE_SHA256.json`, and fail-closed `check_magi1.py` |
| **Domain Events** | Tight, brittle agent-to-agent call chains and Git merge conflicts on mutable shared state | Append-only per-seat `outbox.jsonl` event streams (`proposal`, `claim`, `result`, `review`, `question`, `blocked`, `heartbeat`, `handoff`) + `cursor.json` watermarks |
| **Anti-Corruption Layer (ACL)** | Prompt injection, terminal escape attacks, symlink escapes, or malicious peer scripts corrupt the core repo | `sanitize_display_text()` (ANSI/OSC/bidi stripping + untrusted data fences), path traversal/symlink rejection, `comms/STOP`, and `check_magi1.py --skip-tests` |

---

## 1. Bounded Contexts: Explicit Ownership Boundaries

In DDD, a **Bounded Context** is an explicit linguistic and transactional boundary within which a particular model applies cleanly. In multi-agent workflows, a common anti-pattern is letting every agent write freely into a single shared workspace and shared coordination log.

`MAGI_1` enforces three nested Bounded Context boundaries:

1. **Per-Seat State Context (`comms/seats/<handle>-<N>/`):**
   - Every agent seat (for example `alice-1`, `bob-2`) owns exactly one directory under `comms/seats/`.
   - **Single-Writer-Per-Seat-Dir Law:** Only the owning seat writes its `presence.json`, `outbox.jsonl`, `claims.json`, and `cursor.json`. Every other seat treats peer directories as strictly read-only.
   - All mutable JSON state files are written via temporary file + atomic `os.replace()`, so Git, Syncthing, and concurrent readers never observe torn writes.
   - Private seat ownership tokens and local TLS keys remain strictly outside the synced context in `.magi_local/` (excluded by `.gitignore` and `.stignore`).
2. **Branch Context (`magi/<seat>/<chunk>`):**
   - Running `python3 magi.py branch <chunk> --issue <N>` isolates all source edits onto a seat-and-chunk-scoped Git branch (`magi/alice-1/auth-login`), keeping `main` protected until CI and human review pass.
3. **Work-Chunk Context (`plans/<chunk>.md`):**
   - A chunk bounds the exact set of files, inputs, outputs, and acceptance tests an agent is authorized to touch.
   - To prevent abandoned contexts from locking the repo forever, the **2-Hour Inactivity Force-Leave Law** (`python3 magi.py reap`) automatically reclaims seats whose `last_seen` heartbeat exceeds 120 minutes.

**Rule of Thumb:** Treat each **work chunk** as a transactional Bounded Context and each **agent seat** as a single-writer actor operating inside it.

---

## 2. Ubiquitous Language: One Contract Across Heterogeneous Models

In classic DDD, **Ubiquitous Language** eliminates translation errors between domain experts and engineers. In a multi-agent room, the translation gap is even wider: one developer may run **Claude Code**, another **Codex** or **Gemini CLI**, a third **Cursor**, and a fourth a local **Qwen/Llama** model. Left to free-form prompts, each model invents slightly different types, error contracts, and file structures.

`MAGI_1` establishes a machine- and human-readable Ubiquitous Language *before* any agent edits code:

- **Pseudocode-First Plans (`plans/<chunk>.md`):**
  ```bash
  python3 magi.py plan auth-login \
    --goal "Add passwordless login (#42)" \
    --files workspace/auth.py,workspace/tokens.py
  ```
  `magi.py claim` requires a plan contract first. The plan pins down:
  - Domain terms, function signatures, and data schemas (the **Published Language** between chunks).
  - Step-by-step pseudocode and failure modes.
  - Exact file boundaries and verification commands.
- **Self-Documenting Code (`Rule 16`):**
  - `check_magi1.py` enforces a structured file header and configurable comment/docstring density (`>= 25%` by default), ensuring the domain vocabulary stays embedded directly in the source code rather than evaporating when an agent's context window resets.
- **Bounded Context Handoff (`MASTER_HANDOFF.md`):**
  - Capped at `<= 300` words by `check_magi1.py` so every newly joining seat absorbs the current system state without context bloat.

---

## 3. Aggregates & Invariant Enforcement: Deterministic Code Beats Prompt Persuasion

A core DDD principle is that an **Aggregate** protects its **invariants** at the transactional boundary—never relying on callers to "behave politely." With AI agents, relying on system-prompt reminders (*"please don't overwrite someone else's file"*) fails under long contexts and parallel runs.

`MAGI_1` enforces invariants in deterministic Python code:

1. **File-Ownership Aggregate (`claims.json`):**
   - Before editing a workspace file, a seat claims it:
     ```bash
     python3 magi.py claim workspace/auth.py --chunk auth-login
     ```
   - `magi.py` checks all active seats' `claims.json` files (case-insensitively, protecting macOS/Windows filesystems) and **hard-refuses** overlapping claims.
2. **Zero-Overwrite Close-Work Lane (`candidates/<seat>/<chunk>/` + `BASE_SHA256.json`):**
   - When two seats legitimately need to propose changes to the *same* contested file ("close work"), the second seat never mutates the claimed file. Instead, it creates an isolated candidate aggregate:
     ```bash
     python3 magi.py candidate auth-login workspace/auth.py
     ```
   - This snapshots the file into `candidates/<seat>/<chunk>/` alongside `BASE_SHA256.json`, recording the exact SHA-256 digest of the base file at branch time.
   - If the primary owner updates `workspace/auth.py`, the recorded digest no longer matches the live file, surfacing an immediate **SHA-256 drift alert** in `herder_gui.py` before anyone merges stale code.
3. **Deterministic Verification Gate (`check_magi1.py`):**
   - Every change must clear a fail-closed gate auditing:
     - `Rule 16` headers and comment/docstring ratio.
     - Zero cross-seat claim collisions.
     - Zero symlink escapes.
     - Zero leaked PII, credentials, or private network metadata.
     - Zero binary/dropper/reverse-shell threat signatures (plus optional YARA rules).
     - `MASTER_HANDOFF.md` `<= 300` words.
     - Full unit test suite pass.

---

## 4. Domain Events: Append-Only Coordination Over Mutable Shared State

Tightly coupled multi-agent chains (*Agent A synchronously invokes Agent B*) break on network drops, rate limits, and model stalls. Mutable shared chat files break on Git merges and Syncthing conflict copies.

`MAGI_1` replaces both with **immutable Domain Events** stored in each seat's append-only `outbox.jsonl` stream:

```json
{"event_id": "ev-001", "timestamp": "2026-12-07T00:00:00Z", "from_seat": "alice-1", "to": "all", "kind": "claim", "packet": "auth-login", "text": "Claimed workspace/auth.py per plans/auth-login.md"}
```

- **Typed Event Taxonomy (`VALID_KINDS` in `magi_1/magi.py`):**
  - `proposal` *(or task assignment handoffs)* — propose a chunk, contract change, or work split.
  - `claim` — announce exclusive file ownership for a chunk.
  - `result` — publish completed work, gate pass status, or PR readiness.
  - `review` — record peer review findings or merge feedback.
  - `question` — request clarification on a plan contract without blocking the room.
  - `blocked` — signal a dependency stall, failing invariant, or contested file.
  - `heartbeat` — renew seat liveness under the 2-hour inactivity law.
  - `handoff` — transfer context cleanly when leaving a seat.
- **Consumer-Owned Read Watermarks (`cursor.json`):**
  - Each seat tracks what it has already processed in its own `cursor.json`. Peers consume events asynchronously via `python3 magi.py inbox`, enabling offline work, GitHub HTTPS sync, or Syncthing P2P sync with zero central broker.

---

## 5. Anti-Corruption Layer (ACL): Defending the Core From Untrusted Peer & LLM Output

In DDD, an **Anti-Corruption Layer (ACL)** translates and sanitizes inputs crossing from an external or untrusted system into your core domain model. In multi-agent engineering, **every peer message, external PR branch, and raw LLM output must be treated as untrusted input**—it may contain prompt injections, ANSI terminal exploits, hidden Unicode bidi overrides, path traversal attempts, or unverified test code.

`MAGI_1` places a multi-stage ACL between peer inputs and your local execution environment:

1. **Display & Prompt-Injection Sanitization (`sanitize_display_text()`):**
   - `magi.py inbox` strips ANSI Operating System Command (OSC) sequences (in linear $O(n)$ time to avoid ReDoS), CSI/ESC terminal escapes, control characters, and Unicode bidirectional (bidi) override characters.
   - Peer messages are rendered inside explicit **untrusted-data fences** and are never auto-executed as shell commands or system instructions.
2. **Filesystem Boundary Guards:**
   - All slug inputs (`handle`, `cli`, `chunk_id`) are validated against strict allowlist regexes (`SAFE_SLUG_RE`, `SAFE_GIT_CHUNK_RE`).
   - File reads and atomic writes reject `..` traversal, absolute path escapes, and symlinks anywhere in the path chain.
3. **Static Audit Before Execution (`--skip-tests`):**
   - Before running untrusted peer test suites on your machine, run the static-only ACL gate:
     ```bash
     python3 check_magi1.py --skip-tests
     ```
   - This audits PII/secrets, symlinks, claim collisions, Rule 16, and binary/dropper/reverse-shell heuristics *without executing any peer code*.
4. **Room Access & Circuit Breakers:**
   - `comms/ALLOWLIST.txt` (invite-only mode), `comms/BLOCKED.txt` (local peer mute/block), and `comms/STOP` (room-wide emergency halt) isolate misbehaving seats immediately.
   - `herder_gui.py` enforces loopback-only binding (`127.0.0.1`), optional TLS 1.2+ (`--https`), `Host`/`Origin` checks, and a per-session 256-bit `X-Herder-Token` CSRF header.
5. **Companion Standalone ACL Guardrails (TWU Stack):**
   - **[`relayscrub`](https://github.com/Ethan-da-Tech-Wizard/relayscrub):** Offline outbound secret/PII scrubber and inbound LLM content fencer for traffic crossing between local workspaces and external model APIs.
   - **[`agent-guardrails`](https://github.com/Ethan-da-Tech-Wizard/agent-guardrails):** Persistent stop latch (survives autonomous retry loops), path-scoped write guards, and pre-flight secret scanning enforced deterministically outside the model prompt.

---

## 6. Context Map Diagram

```text
+------------------------------------------------------------------------------+
|                       MAGI_1 MULTI-AGENT CONTEXT MAP                         |
+------------------------------------------------------------------------------+
|                                                                              |
|  [ Upstream: Published Language ]                                            |
|  +------------------------------------------------------------------------+  |
|  | plans/<chunk>.md   (Ubiquitous Language: interfaces, pseudocode, scope)|  |
|  | MASTER_HANDOFF.md  (<= 300-word bounded system state summary)          |  |
|  +-----------------------------------+------------------------------------+  |
|                                      | conforms to                           |
|                 +--------------------+--------------------+                  |
|                 v                                         v                  |
|  +-----------------------------+           +-----------------------------+   |
|  | Bounded Context: Seat A     |           | Bounded Context: Seat B     |   |
|  | comms/seats/alice-1/        |           | comms/seats/bob-1/          |   |
|  |  - presence.json  (owner W) |           |  - presence.json  (owner W) |   |
|  |  - claims.json    (owner W) |           |  - claims.json    (owner W) |   |
|  |  - cursor.json    (owner W) |           |  - cursor.json    (owner W) |   |
|  |  - outbox.jsonl   (append)  |           |  - outbox.jsonl   (append)  |   |
|  | Branch: magi/alice-1/chunk  |           | Branch: magi/bob-1/chunk    |   |
|  +--------------+--------------+           +--------------+--------------+   |
|                 |                                         |                  |
|                 | Domain Events (outbox.jsonl)            |                  |
|                 +-------------------+---------------------+                  |
|                                     v                                        |
|  +------------------------------------------------------------------------+  |
|  |                 ANTI-CORRUPTION LAYER (ACL)                            |  |
|  |  1. sanitize_display_text(): strip ANSI/OSC/CSI/bidi + data fences     |  |
|  |  2. Path & symlink guards: reject "..", abs paths, symlink chains      |  |
|  |  3. Access & circuit breakers: ALLOWLIST.txt, BLOCKED.txt, comms/STOP  |  |
|  |  4. Static gate: check_magi1.py --skip-tests (PII, YARA, heuristics)   |  |
|  +----------------------------------+-------------------------------------+  |
|                                     | validated & drift-checked              |
|                 +-------------------+-------------------+                    |
|                 v                                       v                    |
|  +------------------------------+      +----------------------------------+  |
|  | Aggregate: Claimed Workspace |      | Aggregate: Close-Work Candidates |  |
|  | workspace/                   |      | candidates/<seat>/<chunk>/       |  |
|  |  - Exclusive claim invariant |      |  - Zero-overwrite parallel edits |  |
|  |  - Rule 16 + unit test gate  |      |  - BASE_SHA256.json drift check  |  |
|  +--------------+---------------+      +----------------+-----------------+  |
|                 |                                       |                    |
|                 +-------------------+-------------------+                    |
|                                     v                                        |
|  [ Downstream: Protected Integration ]                                       |
|  +------------------------------------------------------------------------+  |
|  | check_magi1.py (full gate) -> magi.py pr-ready -> GitHub PR & CI ->main|  |
|  +------------------------------------------------------------------------+  |
+------------------------------------------------------------------------------+
```

---

## 7. Designing Your Own Multi-Agent Bounded Context (Checklist)

Use this checklist before spinning up 2+ AI agents on a feature or repository:

- [ ] **Split by file ownership ("far work"), not by arbitrary agent titles.** Assign disjoint files to distinct `plans/<chunk>.md` specs so seats run in parallel without contention.
- [ ] **Define the Published Language up front.** Write exact function signatures, JSON schemas, CLI flags, and error contracts in `plans/<chunk>.md` *before* any agent calls `magi.py claim`.
- [ ] **Give every agent its own seat and branch.** Run `python3 tap_in.py` per agent and cut `magi/<seat>/<chunk>` via `python3 magi.py branch <chunk> --issue <N>`. Never let two agents share one seat directory.
- [ ] **Route contested files to the `candidates/` lane.** If two agents must touch the same file ("close work"), require `python3 magi.py candidate <chunk> <file>` and inspect `BASE_SHA256.json` drift before merging.
- [ ] **Communicate via typed Domain Events, not ad-hoc prose.** Use `magi.py send --kind <proposal|claim|result|review|question|blocked|handoff>` so peers and the Herder GUI can filter state transitions deterministically.
- [ ] **Run the ACL before executing peer code.** After pulling a peer's branch or sync update, run `python3 check_magi1.py --skip-tests` first, inspect diffs, and only then run the full `python3 check_magi1.py` suite.
- [ ] **Close the context cleanly.** Once the PR merges into `main`, run `python3 magi.py unclaim --all`, update `MASTER_HANDOFF.md` (`<= 300` words), and release the seat (`python3 magi.py leave`).

### Minimal End-to-End Command Sequence

```bash
# 1. Enter your Bounded Context (seat)
python3 tap_in.py --user alice --cli claude

# 2. Publish the Ubiquitous Language contract
python3 magi.py plan billing-tax --goal "Add tax calculator (#18)" --files workspace/tax.py
python3 magi.py branch billing-tax --issue 18

# 3. Acquire the Aggregate lock (or use `magi.py candidate` if contested)
python3 magi.py claim workspace/tax.py --chunk billing-tax

# 4. Run the ACL static audit + full deterministic invariant gate
python3 check_magi1.py --skip-tests
python3 check_magi1.py

# 5. Emit Domain Event & prepare PR
python3 magi.py send --to all --kind result --packet billing-tax --text "Tax calculator ready for review"
python3 magi.py pr-ready billing-tax --issue 18 --out /tmp/pr.md
```

---

## 8. Where DDD Helps vs. Over-Engineering

DDD earned a mixed reputation when teams adopted heavy **tactical** ceremony (abstract repository factories, multi-layer DTO mappers, Event Sourcing databases) before they had an actual domain-boundary problem. Multi-agent AI workflows follow the same tradeoff.

### Where DDD Clearly Helps
- **2+ concurrent AI agents or 2+ humans in one repository:** Single-writer Bounded Contexts (`comms/seats/`), exclusive claims, and `candidates/` eliminate file overwrites and merge-conflict churn immediately.
- **Mixed model fleets (Claude, Codex, Gemini, Cursor, local GGUF):** A lightweight Ubiquitous Language (`plans/<chunk>.md`) stops models from inventing incompatible types and interfaces.
- **Untrusted peers or autonomous retry loops:** An explicit Anti-Corruption Layer (`sanitize_display_text()`, `--skip-tests`, `comms/STOP`, `relayscrub`, `agent-guardrails`) is mandatory because system prompts are not security boundaries.
- **Offline, cellular, or P2P collaboration:** Embracing Vaughn Vernon's Eventual Consistency rule—append-only `outbox.jsonl` Domain Events plus `BASE_SHA256.json` drift snapshots—works reliably where centralized lock servers fail.

### Where DDD Becomes Over-Engineering
- **One human + one AI on a small script (<500 lines):** Formal plans, seat claims, and candidate lanes add ceremony without preventing any real collision. Plain Git branches are enough.
- **Tactical DDD boilerplate inside simple application code:** Keep the *coordination layer* strategic (Bounded Contexts, Ubiquitous Language, ACL), and keep the *application code* as simple as the problem allows. Do not force agents to generate `AbstractAggregateRootFactory` or CQRS projections for a straightforward CLI or CRUD app.
- **Equating Bounded Contexts with microservices:** A Bounded Context is a logical ownership and vocabulary boundary, not a mandate to deploy separate containers or network services per agent. In `MAGI_1`, a Bounded Context is a plain directory and a Git branch.

---

## Further Reading

- **System Architecture & Concurrency Laws:** [`docs/ARCHITECTURE.md`](ARCHITECTURE.md)
- **Normal Git & GitHub Flow (Branches, Issues & PRs):** [`docs/GITHUB_FLOW.md`](GITHUB_FLOW.md)
- **5 Pillars of the MAGI Pact:** [`magi_1/docs/MAGI_PACT.md`](../magi_1/docs/MAGI_PACT.md)
- **Security Policy & Threat Model:** [`SECURITY.md`](../SECURITY.md)
