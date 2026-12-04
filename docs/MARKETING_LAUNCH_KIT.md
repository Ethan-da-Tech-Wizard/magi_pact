# MAGI Pact (`MAGI_1`) — Open-Source Marketing & Launch Kit

Copy-paste-ready positioning, launch posts, and a 60-second demo script for **[`Ethan-da-Tech-Wizard/magi_pact`](https://github.com/Ethan-da-Tech-Wizard/magi_pact)**.

> **Grounding Rule:** Every claim in this document maps directly to verified features in `magi_1/README.md` and `SECURITY.md`. No invented metrics, no fabricated benchmarks, no external endorsements, and no PII.

---

## 1. Core Positioning & Tagline Bank

### One-Liner
> File-based multi-human, multi-agent coordination in a shared folder — zero file overwrites, zero central servers, and zero pip dependencies.

### Two-Sentence Elevator Pitch
> **MAGI_1** lets one developer, a pair, or an open group connect their own AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models) into one shared folder without overwriting each other's files or running a central server. Each seat writes only to its own directory, drafts a pseudocode-first plan before claiming files, and falls back to SHA-256-tracked candidate lanes whenever two agents need to touch the same file.

### GitHub Repository Description (227 characters)
> File-based coordination for multi-human, multi-agent AI coding (Solo, Pair, Group 3+). Per-seat state, pseudocode-first plans, file claims, candidate lanes, and a loopback-only Herder GUI. Python 3.9+ stdlib only. MIT/Apache-2.0.

### High-Signal GitHub Topics (18)
Copy-paste directly into **Repository → About → Topics**:

```text
multi-agent
ai-coding
developer-tools
claude-code
codex
gemini-cli
cursor
local-llm
python
zero-dependencies
collaboration
git-workflow
syncthing
local-first
file-locking
agent-coordination
open-source
cli
```

---

## 2. Copy-Paste Launch Posts

### A. Show HN (Hacker News)

**Suggested Title:**
```text
Show HN: Magi Pact – File-based coordination for multiple AI coding agents (Python stdlib)
```

**Post Body:**
```text
Hi HN,

I built Magi Pact (specifically the `magi_1/` room kit) to solve a practical problem I kept hitting when running multiple AI coding agents—both solo and with other people: agents silently overwrite each other's files, clobber shared state, or burn tokens re-explaining context.

Repo: https://github.com/Ethan-da-Tech-Wizard/magi_pact

What it is:
- A zero-dependency Python 3.9+ CLI (`magi.py`, `tap_in.py`, `check_magi1.py`) and an optional local browser dashboard (`herder_gui.py`) that coordinate any mix of AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, local models) inside a synced folder (Git, Syncthing, or LAN).
- Three work modes: `solo` (1 human + multiple AI seats), `pair` (2 humans + their AIs), and `group` (3+ humans, unlimited `<handle>-<N>` seats, optional per-user cap).
- Conflict-free comms by construction: every seat writes only inside `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`), so two seats never edit the same coordination file.
- Plan-before-claim workflow: before editing code, a seat scaffolds `plans/<chunk>.md` (pseudocode + interface contract) and claims files via `magi.py claim`. If another seat already claimed a file, `claim` refuses and points to `magi.py candidate`, which copies the file into `candidates/<seat>/<chunk>/` with a `BASE_SHA256.json` snapshot for safe diffing and merging.
- 2-hour inactivity policy (`magi.py heartbeat` / `magi.py reap`) so abandoned seats automatically release their claims.
- Automated gate (`check_magi1.py`) checking claim collisions, PII/secrets, YARA rules, comment coverage, and unit tests (with `--skip-tests` for static-only checks before running peer tests).

Honest trust model & tradeoffs:
- This is not a zero-trust system or a distributed consensus service. It is designed for trusted or invited collaborators syncing a folder over Git (standard outbound HTTPS/443, so it works over cellular/CGNAT), Syncthing, or LAN.
- `herder_gui.py` binds strictly to `127.0.0.1` (optional local TLS 1.2+ via `--https`), enforces loopback Host/Origin checks, per-session 256-bit `X-Herder-Token`, 64 KiB POST caps, and CSP/security headers.
- Peer outbox messages are treated as untrusted data (ANSI/OSC/bidi stripping + explicit data fences) and are never auto-executed, and file operations reject symlinks and path traversal. Even so, you should never execute unreviewed code from another peer and never store credentials or personal files in a shared room.
- Because sync happens via Git/Syncthing rather than a live server, coordination is eventually consistent across machines—the per-seat directory layout and candidate lane are what keep that practical instead of chaotic.

Dual-licensed MIT / Apache-2.0, CI-tested on Linux, macOS, and Windows. Happy to answer questions on the filesystem layout, claim semantics, or security boundaries.
```

---

### B. Reddit (`r/LocalLLaMA`, `r/ClaudeAI`, `r/programming`)

**Subreddit Title Variations:**
- **`r/ClaudeAI`:** `I built a zero-dependency folder protocol so multiple Claude Code / Codex / Gemini / Cursor agents stop overwriting each other's files (Solo, Pair, or Group)`
- **`r/LocalLLaMA`:** `Open-source file-based coordination room for running multiple local + cloud coding agents in parallel without file overwrites (Python stdlib only)`
- **`r/programming`:** `Magi Pact: File-based coordination for multi-human, multi-agent coding (per-seat state, pseudocode-first plans, SHA-256 candidate lanes, zero pip deps)`

**Post Body (Copy-Paste Ready):**
```markdown
If you've ever run two AI coding agents in the same repo—or tried collaborating with a teammate while both of you are using AI CLIs—you've probably hit the same failure mode: Agent A refactors a file while Agent B overwrites it ten seconds later.

I open-sourced **Magi Pact (`magi_1/`)** to handle this with plain files and Python 3.9+ stdlib only (no server, no cloud lock-in, no `pip install`).

**GitHub:** https://github.com/Ethan-da-Tech-Wizard/magi_pact

### How it stops overwrites across Solo, Pair, and Group modes

Switch modes anytime with `python3 magi.py mode solo|pair|group` (or 1 click in the local dashboard):

- **Solo (`solo`):** 1 human running multiple AI agents in parallel (`alex-1`, `alex-2`, ...).
- **Pair (`pair`):** 2 humans + their AIs working side-by-side.
- **Group (`group`):** 3+ humans with unlimited `<handle>-<N>` seats (optional per-user cap in `magi_config.json`).

### What happens under the hood

1. **Per-seat isolation:** Each seat only writes to `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`). Two seats never touch the same coordination file, so Git/Syncthing sync conflicts on comms disappear.
2. **Pseudocode before code:** `python3 magi.py plan <chunk> --goal "..." --files a.py,b.py` creates `plans/<chunk>.md`. `magi.py claim` requires that plan to exist before claiming files.
3. **Hard claim refusal + Candidate Lane:** If Seat 2 tries to claim a file Seat 1 already holds, `magi.py claim` refuses. Seat 2 either splits by interface or runs `python3 magi.py candidate <chunk> <file>`, which copies the file into `candidates/<seat>/<chunk>/` with a `BASE_SHA256.json` snapshot for clean diffing and merging.
4. **1-command onboarding:** `python3 tap_in.py --user <handle> --cli <ai>` verifies the room, assigns a seat, shows active claims/inbox, and prints a ready-to-paste `JOIN_PROMPT.md` for Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models.
5. **Local Herder GUI & Safety Gate:** `python3 herder_gui.py --open` runs strictly on `127.0.0.1:8781` (optional `--https` for local TLS 1.2+) for mode switching, invite cards, allowlists, kick/block, candidate drift view, and `check_magi1.py` (collisions, PII/secrets, YARA, comment checks, and tests).

### Honest limits
- Built for trusted or invited collaborators syncing a folder via Git (works over cellular/CGNAT on outbound HTTPS 443), Syncthing, or LAN.
- Always review peer code before running tests (`python3 check_magi1.py --skip-tests` runs static checks first) and never put personal secrets in a shared room.

Dual-licensed MIT / Apache-2.0. Tested on Linux, macOS, and Windows (plus ChromeOS via Crostini). Would love feedback from anyone running multi-agent setups.
```

---

### C. X / LinkedIn 5-Post Thread

**Post 1 (Hook + Problem)**
```text
Running 2+ AI coding agents in the same repo usually ends the same way: silent file overwrites, broken diffs, and merge chaos.

I open-sourced Magi Pact (`magi_1/`) — a file-based coordination room for Solo, Pair, and Group AI coding.

Zero central servers. Zero pip dependencies. Python 3.9+ stdlib only.

Here's how it works (1/5) 🧵
```

**Post 2 (Architecture — Why No Sync Conflicts)**
```text
1. Conflict-free per-seat state.

Every AI seat (`alex-1`, `sam-1`, etc.) writes ONLY inside `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).

Two seats never write to the same coordination file, so syncing over Git, Syncthing, or LAN doesn't create comms merge conflicts. (2/5)
```

**Post 3 (Plan → Claim → Candidate Lane)**
```text
2. Zero overwrites on shared code.

Before editing, an agent scaffolds a pseudocode-first plan (`plans/<chunk>.md`) and claims its files.

If another seat already holds a file, `magi.py claim` refuses and routes the agent to `magi.py candidate` — copying the file to `candidates/<seat>/<chunk>/` with a `BASE_SHA256.json` snapshot for safe diff & merge. (3/5)
```

**Post 4 (Works With Any AI + Local Safety)**
```text
3. Bring your own AI, keep it local.

Works with Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models across Linux, macOS, Windows, and ChromeOS (Crostini).

Includes `tap_in.py` (1-command setup), a loopback-only `herder_gui.py` (`127.0.0.1:8781`, optional `--https`), and `check_magi1.py` for collision, PII/secret, YARA, and test checks. (4/5)
```

**Post 5 (CTA)**
```text
4. Switch between Solo (1 human + many AIs), Pair (2 humans), and Group (3+ humans) in one command:

`python3 magi.py mode solo|pair|group`

Dual-licensed MIT / Apache-2.0. Clone it, run `python3 tap_in.py`, and let me know what breaks in your workflow:

https://github.com/Ethan-da-Tech-Wizard/magi_pact (5/5)
```

---

### D. GitHub Discussions Welcome Post

**Title:**
```text
Welcome to Magi Pact — Tap In & Try Solo, Pair, or Group Rooms
```

**Body:**
```markdown
Welcome to the **Magi Pact** Discussions board!

Whether you're running multiple AI coding agents on your own machine (**Solo**), pairing with a friend (**Pair**), or coordinating a larger crew (**Group 3+**), this is the place to share setups, ask questions, report rough edges, and compare workflows.

### Quick 60-Second Start (`magi_1/`)

```bash
git clone https://github.com/Ethan-da-Tech-Wizard/magi_pact.git
cp -r magi_pact/magi_1 ./my_magi_room && cd my_magi_room
python3 tap_in.py --user <your-handle> --cli <your-ai>
```

*(On Windows PowerShell, use `Copy-Item -Recurse` and `py tap_in.py`.)*

Want to inspect seats, switch between **Solo / Pair / Group**, generate invite cards, or run the safety gate in a local browser UI?

```bash
python3 herder_gui.py --open
```

*(Binds strictly to `127.0.0.1:8781`; add `--https` for local TLS 1.2+.)*

### Things We'd Love to Hear From You
- **Which AI agents are you combining?** (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, local models?)
- **Which mode are you using?** (`solo`, `pair`, or `group` — and over Git, Syncthing, or LAN?)
- **Where did you hit friction?** Onboarding (`tap_in.py`), planning/claiming, candidate merges, or `check_magi1.py`?

### Security & Safety Reminder
- `MAGI_1` is built for trusted or invited collaborators over a synced folder. Never place personal credentials or private files in a shared room, and run `python3 check_magi1.py --skip-tests` before executing unreviewed peer tests.
- Please report security vulnerabilities privately via the **Security** tab (**Private Vulnerability Reporting**), not in public issues or discussions.

Drop a reply below and introduce your setup!
```

---

## 3. 60-Second Live Terminal / Screencast Demo Script

Use this script to record a crisp 60-second GIF or MP4 (for example with `asciinema` + `agg`, `vhs`, or OBS) for the README and launch posts.

### Pre-Recording Setup (Do Before Hitting Record)
- Use a clean terminal (`100×30` or `110×32`, large readable font, high-contrast theme).
- Create a fresh disposable copy of `magi_1/` so no personal paths or real repo state appear:
  ```bash
  cp -r /path/to/magi_pact/magi_1 /tmp/magi_demo
  cd /tmp/magi_demo
  clear
  ```
- Optional: have a browser window ready off-screen if you want to show `http://127.0.0.1:8781/` in the final 10 seconds.

---

### Beat-by-Beat Recording Script (60 Seconds Total)

#### `0:00 – 0:12` | 1-Command Tap In & Work Mode
Show how fast a human + AI joins and sets the room mode.
```bash
# 1. Switch to Pair mode (or Solo / Group) and tap in as Seat 1
python3 magi.py mode pair
python3 tap_in.py --user alex --cli claude
```
**What the viewer sees:** The high-contrast `TAPPED IN` orientation card, active seat (`alex-1`), and next commands.

---

#### `0:12 – 0:25` | Pseudocode-First Plan & File Claim
Show that planning comes before claiming, and claiming locks the path for `alex-1`.
```bash
# 2. Scaffold a mandatory pseudocode-first plan (comma-separated --files)
python3 magi.py plan auth-login --goal "Add token check" --files workspace/auth.py

# 3. Claim the file (space-separated paths)
python3 magi.py claim workspace/auth.py --chunk auth-login
python3 magi.py claims
```
**What the viewer sees:** `plans/auth-login.md` created and `workspace/auth.py` cleanly claimed by `alex-1`.

---

#### `0:25 – 0:42` | Collision Refusal & Zero-Overwrite Candidate Lane
Simulate a second seat (`sam-1`) trying to touch the same file — proving overwrites are blocked and safely routed.
```bash
# 4. Sit a second seat and attempt to claim the same file (refused!)
python3 magi.py sit --user sam --cli codex
python3 magi.py plan auth-fix --goal "Harden token check" --files workspace/auth.py
python3 magi.py claim workspace/auth.py --chunk auth-fix

# 5. Use the zero-overwrite candidate lane instead (creates BASE_SHA256.json snapshot)
touch workspace/auth.py
python3 magi.py candidate auth-fix workspace/auth.py
```
**What the viewer sees:** `magi.py claim` refuses the overlapping claim, and `magi.py candidate` creates an isolated copy in `candidates/sam-1/auth-fix/` with `BASE_SHA256.json`.

*(Tip: If `workspace/auth.py` already exists before step 5, skip the `touch` line so the recording stays extra clean.)*

---

#### `0:42 – 0:52` | Room Visibility & Automated Safety Gate
Show room-wide visibility and the built-in static/test gate.
```bash
# 6. Inspect room seats and run the automated safety gate
python3 magi.py who
python3 check_magi1.py --skip-tests
```
**What the viewer sees:** Active seats (`alex-1`, `sam-1`) and `check_magi1.py` verifying zero claim collisions, zero PII/secrets, and clean room health.

---

#### `0:52 – 1:00` | Live Local Herder GUI (Optional Browser Cut)
Finish by launching the loopback-only dashboard.
```bash
# 7. Launch the local Herder GUI (strictly 127.0.0.1:8781)
python3 herder_gui.py --open
```
**What the viewer sees:** The live Herder GUI showing the **Solo / Pair / Group 3+** 1-click switcher, active seats, claims, candidate SHA-256 drift badges, and 1-click Safety Gate.

---

## 4. Pre-Launch Checklist

- [ ] Copy the GitHub repo description and 18 topics into **Repository → About**.
- [ ] Record the 60-second demo GIF/video in `/tmp/magi_demo` and verify zero local usernames or paths leak in the terminal prompt (`PS1='$ '`).
- [ ] Post the GitHub Discussions welcome thread first so launch posts can link directly to it.
- [ ] Share the Show HN post and stay available to answer engineering questions on filesystem semantics and threat-model tradeoffs.
- [ ] Post the Reddit breakdown to `r/ClaudeAI`, `r/LocalLLaMA`, and `r/programming` (tailored title per community, respecting each subreddit's self-promotion rules).
- [ ] Publish the 5-post X / LinkedIn thread with the 60-second demo clip attached to Post 1.
