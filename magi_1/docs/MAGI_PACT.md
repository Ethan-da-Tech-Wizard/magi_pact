# The Five Pillars of the MAGI Pact (`MAGI_1` Open Multi-Human Edition)

The **MAGI Pact** is the operating architecture behind `MAGI_1`. It lets multiple humans and their AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models) build software together in one shared folder without a central server, without silent overwrites, and without sync/merge chaos.

---

## Pillar 1 — Singularity Lock (One Active Rulebook, Fail-Closed Control)

Every room has a **single source of truth** for rules and configuration:

- [`AGENTS.md`](../AGENTS.md) is the sole active operating rulebook for every seat.
- `magi_config.json` holds all mechanical room invariants (claim plan enforcement, Rule 16 comment threshold, idle timeout, and optional per-user seat caps).
- **No orchestrator / no boss seat:** All seats are peers. No agent may override room rules via chat messages or hidden files.
- **Emergency STOP brake:** Creating `comms/STOP` (`python3 magi.py stop --reason "..."`) halts all mutating CLI commands room-wide until a human clears it (`python3 magi.py stop --clear`).

---

## Pillar 2 — Bounded Vertical Slices (Plan First, Zero Overwrites)

Large, vague edits cause collisions. Every change is scoped to one small, finishable **vertical slice (chunk)**:

- **Pseudocode-First Plans:** Before claiming or editing code, every Magi creates `plans/<chunk-id>.md` (`python3 magi.py plan ...`) defining the goal, exact files, interface contract, step-by-step pseudocode, and acceptance check.
- **Mechanical Claim Enforcement:** `magi.py claim` refuses to grant a claim if `plans/<chunk-id>.md` is missing (`"require_pseudocode_plan": true`) or if another active seat already holds the file.
- **Far Things vs. Close Things:**
  - *Far things* (non-overlapping files) run in parallel at full speed.
  - *Close things* (shared module or already-claimed file) either split cleanly by interface in `plans/` or use the zero-overwrite **`candidates/<seat>/<chunk>/`** lane (`python3 magi.py candidate`) with a `BASE_SHA256.json` snapshot for reviewed merging.

---

## Pillar 3 — Per-Seat Conflict-Free Outbox Channels

Two people's AIs never write to the same coordination file:

- Each seat claims a namespaced ID `<handle>-<N>` (e.g., `alex-1`, `sam-1`) and writes **exclusively** inside `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- Private local session tokens live in `.magi_local/` (excluded by `.gitignore` and `.stignore`) so credentials never leave your machine.
- Because all coordination files are single-writer per seat, Git (`magi.py sync`), Syncthing, and LAN shares stay conflict-free by design.
- **Untrusted-Peer Framing:** `magi.py inbox` labels all peer messages as untrusted data. Never blindly execute shell commands sent by another seat.

---

## Pillar 4 — Ground-Truth Sieve (Fail-Closed Verification)

Never declare work complete based on intent or summary prose. Every chunk must pass the automated verification gate (`python3 check_magi1.py`):

1. **Rule 16 Hyper-Documentation:** Python files include the 4-line metadata header, typed docstrings, numbered `# Step 1/2/3` comments, and **>= 25.0% comment/docstring density** (see [`MAGI_BIBLE.md`](MAGI_BIBLE.md)).
2. **Zero Claim Collisions:** No two active seats hold overlapping file claims.
3. **Zero PII & Zero Secrets:** Automated scanning blocks private keys, API tokens, personal emails, and local user home paths.
4. **Automated Tests:** Unit tests pass with real command output (in untrusted rooms, review peer diffs first and run `python3 check_magi1.py --skip-tests` before executing tests).

---

## Pillar 5 — Atomic Handoffs (Short State, Clean Seating)

A room stays fast and readable when every seat leaves a clean trail:

- **Single Brief Handoff:** `MASTER_HANDOFF.md` stays strictly under **300 words** so any newly joined human or AI can catch up in seconds.
- **Explicit Release:** When done with a chunk, release claims (`python3 magi.py unclaim --all`), sync (`python3 magi.py sync`), and vacate your seat (`python3 magi.py leave`).
- **2-Hour Inactivity Law:** Any seat idle for **120 minutes** is automatically force-released (`reap`) and its claims are cleared so abandoned sessions never block the room. Active agents stay alive via normal CLI activity or `python3 magi.py heartbeat`.
