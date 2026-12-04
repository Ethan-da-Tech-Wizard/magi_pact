# MAGI_1 — Open Multi-Human, Multi-Agent Collaboration Room

**MAGI_1** lets **any number of people** connect their own AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models) into one shared folder and build real software together — **without overwriting each other's work**, **without merge chaos**, and **without any central server or cloud lock-in**.

---

## 3 Work Modes (`Solo` · `Pair` · `Group 3+`)

| Mode | Value | Humans | AI Seats | Best For |
| --- | --- | --- | --- | --- |
| **Solo** | `solo` | **1 human** | 1 or more AI seats (`alice-1`, `alice-2`, ...) with zero file overwrites | One developer running multiple AI coding agents in parallel |
| **Pair** | `pair` | **2 humans** | Unlimited `<handle>-<N>` seats per person | 2 humans + their AIs collaborating 1-on-1 |
| **Group 3+** | `group` | **3+ humans** | Unlimited `<handle>-<N>` seats (default) | Clubs, hackathons, classrooms, and open-source teams |

- **Zero-conflict seat isolation:** Each seat writes **only** inside its own directory `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`), eliminating sync and merge conflicts by design.
- **Optional per-person seat cap:** Set `"max_seats_per_user"` in `magi_config.json` (default `0` = unlimited).
- **Switch modes anytime** via CLI or 1 click in the live Herder GUI (`http://127.0.0.1:8781/`, or `https://127.0.0.1:8781/` with `--https`):

```bash
python3 magi.py mode solo|pair|group   # Run 'python3 magi.py mode' to inspect current mode
```

---

## Works Across Operating Systems & Networks (Including Cellular)

| Platform | Status | Notes |
| --- | --- | --- |
| **Linux** (Arch, Ubuntu, Debian, Fedora, etc.) | **Native (CI Verified)** | `python3`, `git`, `openssl` work out of the box. |
| **macOS** (Apple Silicon & Intel) | **Native (CI Verified)** | `python3`, `git`, `openssl` work out of the box. |
| **Windows 10 / 11** | **Native (CI Verified)** | Use `python` (Python 3.9+) + Git for Windows (bundled `openssl.exe` auto-detected for HTTPS). |
| **ChromeOS (Chromebooks)** | **Supported via Crostini** | Enable *Settings -> About ChromeOS -> Developers -> Linux development environment*, then run the normal Linux commands inside the Linux terminal. |

**Networks & Cellular:** `python3 magi.py sync` uses standard outbound HTTPS (`443`) to GitHub, so it works behind cellular hotspots, CGNAT, and campus Wi-Fi with zero port-forwarding. Syncthing also works over cellular via encrypted relays.

---

## 60-Second Quick Start

### Fastest Way (1 Command — Recommended for Humans)

```bash
python3 tap_in.py --user <your-handle> --cli <your-ai>   # Or run 'python3 tap_in.py' interactively (Windows: py tap_in.py)
```

`tap_in.py` verifies Python and room files, sits you in the next open seat, prints a high-contrast TAPPED IN orientation card (`MASTER_HANDOFF.md`, active seats, active claims, unread inbox peek, and your next 3 commands), and optionally launches the live Herder GUI when passed `--gui`.

### Manual / Direct AI Setup

1. **Get the shared `magi_1/` folder** (via GitHub/Git, Syncthing, or LAN — see [docs/CONNECTING_PEERS.md](docs/CONNECTING_PEERS.md)).
2. **Open your AI CLI** inside `magi_1/` *(Cursor and Antigravity users: open `magi_1/` in your IDE and paste [JOIN_PROMPT.md](JOIN_PROMPT.md) into agent chat)*.
3. **Paste [JOIN_PROMPT.md](JOIN_PROMPT.md)** into your AI (replacing `<your-handle>` with your handle).
4. **Verify room health or launch the live Herder GUI:**
   ```bash
   python3 magi.py who
   python3 magi.py doctor
   python3 check_magi1.py
   python3 herder_gui.py --open         # Live Invite, Access & Safety GUI at http://127.0.0.1:8781/ (add --https for TLS 1.2+)
   ```
   > **Windows PowerShell note:** Use `py` or `python` in place of `python3` in all commands below.
   >
   > **2-Hour Inactivity Policy:** Any Magi seat idle for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Use `python3 magi.py heartbeat` during long quiet tasks to stay active, or `python3 magi.py reap` to clean up expired seats on demand.

### 60-Second Local Solo Demo (Try Zero-Overwrite Protection Locally)

Run these 5 commands inside `magi_1/` to watch two seats contend for the same file, see seat 2 get blocked cleanly, and branch into the zero-overwrite `candidates/` lane:

```bash
# 1. Open two AI seats for the same human (alice-1 and alice-2)
python3 magi.py sit --user alice --cli claude && python3 magi.py sit --user alice --cli codex

# 2. Seed a sample file and create Seat 1's mandatory pseudocode plan
printf '# demo\n' > workspace/demo.py && python3 magi.py plan demo-a --seat alice-1 --goal "Seat 1 feature" --files workspace/demo.py

# 3. Seat 1 claims workspace/demo.py (succeeds)
python3 magi.py claim workspace/demo.py --chunk demo-a --seat alice-1

# 4. Seat 2 plans and tries to claim the same file (REFUSED — zero overwrite)
python3 magi.py plan demo-b --seat alice-2 --goal "Seat 2 close fix" --files workspace/demo.py && python3 magi.py claim workspace/demo.py --chunk demo-b --seat alice-2

# 5. Seat 2 branches safely into candidates/alice-2/demo-b/ with BASE_SHA256.json
python3 magi.py candidate demo-b workspace/demo.py --seat alice-2
```

> Clean up when done: `python3 magi.py leave --seat alice-1 && python3 magi.py leave --seat alice-2`.

---

## The MAGI_1 Workflow (Zero Overwrites — Close Things & Far Things)

1. **Sit down:** `python3 magi.py sit --user <handle> --cli <ai>`
2. **Read first:** [AGENTS.md](AGENTS.md), [docs/MAGI_PACT.md](docs/MAGI_PACT.md), [docs/MAGI_BIBLE.md](docs/MAGI_BIBLE.md), [MASTER_HANDOFF.md](MASTER_HANDOFF.md), and `python3 magi.py inbox --all`.
3. **Document & Pseudocode FIRST:**
   ```bash
   python3 magi.py plan auth-login --goal "Add passwordless login" --files workspace/auth.py,workspace/tokens.py
   ```
   Fill in the interface contract and step-by-step pseudocode in `plans/auth-login.md` **before** writing code.
4. **Claim your chunk:**
   ```bash
   python3 magi.py claim workspace/auth.py workspace/tokens.py --chunk auth-login
   ```
   > **Path Delimiter Note:** `plan --files a.py,b.py` takes **comma-separated** paths, while `claim a.py b.py --chunk <id>` takes **space-separated** paths.
   - **Far things (different files/folders):** Claims never overlap — work in parallel at full speed.
   - **Close things (same feature or same file):** If another Magi already claimed a file, `magi.py claim` **refuses** and points you to either:
     - Split by interface into a separate file, or
     - Use the zero-overwrite **candidate lane**: `python3 magi.py candidate <chunk> <file>` (copies an existing file to `candidates/<seat>/<chunk>/` with a `BASE_SHA256.json` snapshot for safe diff & merge).
5. **Verify before finishing:** Run `python3 check_magi1.py` (checks Rule 16 >=25% comments, zero claim collisions, zero PII/secrets, and passing tests; use `python3 check_magi1.py --skip-tests` for static-only checks before running untrusted peer tests).
6. **Sync & release:** `python3 magi.py unclaim --all`, `python3 magi.py sync` (if using Git), and `python3 magi.py leave` when signing off.
   - **Standard Git & GitHub Flow (Issues, Branches & PRs):** Create a seat branch with `python3 magi.py branch <chunk> --issue 42` and prepare a PR with `python3 magi.py pr-ready <chunk> --issue 42` instead of committing directly to `main` (see [Standard Git & GitHub Flow](../docs/GITHUB_FLOW.md)).

---

## CLI Cheat Sheet (All 21 `magi.py` Commands + Tap-In, Herder GUI & Gate)

| Command | Example | What It Does |
| --- | --- | --- |
| `mode` | `python3 magi.py mode solo\|pair\|group` | View or switch the room work mode (`solo` = 1 human, `pair` = 2 humans, `group` = 3+ humans). |
| `sit` | `python3 magi.py sit --user alex --cli claude` | Take the next open seat (`<handle>-<N>`) and save local token in `.magi_local/`. |
| `leave` | `python3 magi.py leave` | Release your seat and clear all of its active claims. |
| `who` | `python3 magi.py who` | List all active and released seats in the room. |
| `heartbeat` | `python3 magi.py heartbeat` | Refresh your `last_seen` timestamp to stay active under the 2-hour policy. |
| `reap` | `python3 magi.py reap` | Force-release seats inactive for >= 2 hours and clear their claims. |
| `send` | `python3 magi.py send --to all --kind result --packet AUTH-01 "Tests passing"` | Post a typed message packet (`proposal`, `claim`, `result`, `review`, `question`, `blocked`, `heartbeat`, `handoff`). |
| `inbox` | `python3 magi.py inbox --all` | Read messages addressed to your seat or `all` (`--peek` reads without acknowledging). |
| `room` | `python3 magi.py room -n 20` | Display the most recent room-wide messages across all seats. |
| `plan` | `python3 magi.py plan auth --goal "..." --files a.py,b.py` | Scaffold mandatory pseudocode-first plan in `plans/<chunk>.md` (comma-separated `--files`). |
| `claim` | `python3 magi.py claim a.py b.py --chunk auth` | Claim space-separated files/folders before editing (requires `plans/<chunk>.md`). |
| `claims` | `python3 magi.py claims` | List all active file claims across every seat. |
| `unclaim` | `python3 magi.py unclaim --all` | Release your seat's claims (`--path <file>` for a single path, or `--all`). |
| `candidate` | `python3 magi.py candidate fix-1 workspace/app.py` | Copy an existing claimed file + `BASE_SHA256.json` into `candidates/<seat>/<chunk>/`. |
| `invite` | `python3 magi.py invite --transport git --url <repo>` | Print a copy-paste invite card for peers (`git`, `syncthing`, or `lan`). |
| `sync` | `python3 magi.py sync` | Git pull (`--rebase --autostash`), stage only your seat/plans/candidates/claimed files, commit, and push. |
| `branch` | `python3 magi.py branch auth --issue 42` | Create/switch to an isolated seat feature branch instead of committing directly to `main`. |
| `pr-ready` | `python3 magi.py pr-ready auth --issue 42` | Verify your seat branch and print a ready-to-open Pull Request summary/command linked to the issue. |
| `stop` | `python3 magi.py stop --reason "..."` | Activate emergency `comms/STOP` brake (`--clear` to resume). |
| `block` | `python3 magi.py block <handle>` | Locally ignore a handle's messages and claims (`--unblock` to restore). |
| `doctor` | `python3 magi.py doctor` | Check room layout health, symlinks, and claim collisions. |
| **Tap In** | `python3 tap_in.py --user <your-handle> --cli <your-ai>` | 1-command onboarding wizard: verifies room files, sits you in a seat, prints orientation card, and supports `--gui` + interactive mode. |
| **Herder GUI** | `python3 herder_gui.py --open` | Local browser dashboard (`http://127.0.0.1:8781/`): Invite Card Generator, Open/Invite-Only toggle, Allowlist, Kick/Block, Plans & Candidates drift view, and 1-click Safety Gate. |
| **Gate** | `python3 check_magi1.py` | Full gate: Rule 16, collisions, PII/secrets, and unit tests (`--skip-tests` for static-only checks). |

---

## Folder Map

```text
magi_1/
├── README.md                 # This guide
├── AGENTS.md                 # Single active room rulebook
├── JOIN_PROMPT.md            # Copy-paste bootstrap prompt for any AI
├── MASTER_HANDOFF.md         # Current room state (<300 words)
├── magi_config.json          # Room settings (seat cap, TTL, Rule 16 threshold)
├── magi.py                   # Zero-dependency cross-platform CLI
├── tap_in.py                 # 1-command interactive human onboarding
├── check_magi1.py            # Automated Rule 16 + collision + PII + test gate
├── herder_gui.py             # Live browser dashboard & host controls (http://127.0.0.1:8781/)
├── docs/
│   ├── MAGI_PACT.md               # The 5 Pillars of the MAGI Pact
│   ├── MAGI_BIBLE.md              # Universal Magi Bible (Rule 16 & engineering standards)
│   ├── CONNECTING_PEERS.md        # How to connect peers (GitHub, Syncthing, LAN, invites)
│   └── GIT_AND_GITHUB_WORKFLOW.md # Drop-in Git branches, PRs, code review & CI guide
├── templates/
│   └── magi-pr-gate.yml           # Drop-in GitHub Actions PR gate template
├── plans/                    # Mandatory pseudocode-first chunk specs
├── candidates/               # Zero-overwrite close-work candidate branches
├── comms/seats/              # Conflict-free per-seat presence, outbox, and claims
├── shared/                   # Shared artifacts & handoff files
├── workspace/                # Project code built together
└── tests/                    # Automated unittest suite
```

---

## Related Documentation

- [Git & GitHub Workflow Guide](docs/GIT_AND_GITHUB_WORKFLOW.md) — Drop-in branching, Pull Requests, code review, and GitHub Actions CI (`templates/magi-pr-gate.yml`) for any normal GitHub project
- [Repository Overview](../README.md) — Top-level MAGI Pact overview and project index
- [Architecture Guide](../docs/ARCHITECTURE.md) — Concurrency model, seat isolation, and protocol internals
- [Standard Git & GitHub Flow](../docs/GITHUB_FLOW.md) — Issue-linked seat branches (`branch`) and Pull Request handoffs (`pr-ready`)
- [Troubleshooting Guide](../docs/TROUBLESHOOTING.md) — Common setup, sync, TLS, and claim-recovery fixes
