<p align="center"><img src="docs/assets/magi-pact-hero.svg" alt="MAGI Pact — Multi-AI & Multi-Human Coordination for Real Git Repos" width="100%"></p>

# MAGI Pact — Sovereign Multi-Agent Coordination (`MAGI_1` & `MAGI_0`)

[![License](https://img.shields.io/badge/License-MIT%20%7C%20Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Python%20Stdlib%20Only-brightgreen.svg)](#choose-your-edition-magi_1-vs-magi_0)
[![MAGI Pact CI](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/ci.yml/badge.svg)](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/ci.yml)
[![Security & Secret Scanning](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/security.yml/badge.svg)](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/security.yml)
[![CodeQL SAST](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/codeql.yml/badge.svg)](https://github.com/Ethan-da-Tech-Wizard/magi_pact/actions/workflows/codeql.yml)

**Coordinate multiple AI coding agents in one shared repository—without file overwrites, merge chaos, or cloud lock-in.**

Built for **solo developers** running multiple AI CLIs in parallel, **pairs** collaborating 1-on-1, and **groups (3+ humans)** using **Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local LLMs**. MAGI Pact gives every agent a single-writer seat directory, mandatory pseudocode-first plans, explicit file claims with a zero-overwrite `candidates/` lane, and automated local security/quality gates—running on pure Python 3.9+ standard library over Git, Syncthing, or LAN.

> **In plain English:** When you run 2+ AI coding assistants on the same folder, they overwrite each other's edits.
> MAGI Pact gives every AI its own seat, lets them lock files before editing, and shows everything live in a local web dashboard.

<p align="center">
  <a href="https://github.com/Ethan-da-Tech-Wizard/magi1-room-template/generate">
    <img src="https://img.shields.io/badge/Use%20This%20Template%20(1--Click%20Room)-Launch%20MAGI__1%20on%20GitHub-10b981?style=for-the-badge&logo=github&logoColor=white" alt="Use This Template (1-Click Room)" />
  </a>
</p>

<p align="center">
  <img src="docs/assets/magi_pact_demo.gif" alt="MAGI Pact animated demo — multiple AI coding agents coordinating in one Git repo with seat locks, zero-overwrite candidates, and automated checks" width="840" />
</p>

<p align="center"><em>Live demo: multiple AI seats joining a MAGI_1 room, claiming files without collisions, and clearing automated quality/security gates.</em></p>

> ### Why Magi Pact if IDEs already have native subagents?
> Native subagents inside VS Code, Claude Code, or Cursor are awesome for **one person inside one vendor's IDE on one machine** (we use them ourselves!).
> Magi Pact solves the coordination layer **above** native subagents:
> 1. **Cross-Vendor:** Coordinate Claude Code + Codex CLI + Gemini CLI + Cursor + local Ollama/Qwen models in the same repo.
> 2. **Multi-Human & Multi-Machine:** Coordinate 2–3+ teammates (or your own desktop + laptop) syncing over Git or Syncthing — where single-IDE subagents have zero visibility into each other.
> 3. **Deterministic Guardrails:** Hard claim refusals, SHA-256 `candidates/` diff lanes, and a local `check_magi1.py` YARA/PII/test gate that work on top of whatever subagents each seat already uses.

<p align="center">
  <img src="docs/assets/herder-gui-preview.png" alt="MAGI_1 Herder GUI — Live multi-agent coordination dashboard" width="720" />
</p>

*The Herder GUI runs strictly on `127.0.0.1` (localhost) with zero cloud accounts or external dependencies.*

---

## Why MAGI Pact vs. Ad-Hoc Multi-Agent Setups

| Dimension | Ad-Hoc Multi-Agent Setups | MAGI Pact (`MAGI_1`) |
| --- | --- | --- |
| **File Collisions** | Agents silently overwrite each other's edits in the same working tree | Explicit `magi.py claim` locks + zero-overwrite `candidates/<seat>/<chunk>/` close-work lane with `BASE_SHA256.json` drift snapshots |
| **Merge Conflicts** | Shared chat logs and state files collide on every Git pull or sync | Single-writer seat directories (`comms/seats/<handle>-<N>/`) — two seats never write to the same comms or claims file |
| **Infrastructure & Cloud Lock-in** | Proprietary orchestrators, hosted SaaS servers, or heavy daemon stacks | **Zero third-party dependencies** (Python 3.9+ stdlib only); syncs over GitHub HTTPS, Syncthing, or LAN (works behind cellular/CGNAT) |
| **Untrusted Peer Safety** | Blindly trusts shared prompts, scripts, and peer edits | Optional invite-only `comms/ALLOWLIST.txt`, local `block`, emergency `comms/STOP` brake, 2-hour inactivity auto-reap, and `--skip-tests` static gate |
| **Code Documentation (`Rule 16`)** | Undocumented AI code dumps with no shared design contract | Automated **`Rule 16`** gate *(self-documenting code standard: header + >=25% comments)* + mandatory pseudocode-first `plans/<chunk>.md` before claiming files |
| **Security Gates** | Manual review only; secrets and unsafe patterns slip into commits | Local `check_magi1.py` / `check_magi0.py` gates (PII/secrets, YARA, Rule 16, collisions, unit tests) + CI matrix running **Bandit**, **Gitleaks**, and **CodeQL SAST** |

### How does this pair with `git worktree`?

`git worktree` is awesome for isolating checkouts—and **MAGI Pact is built to pair *with* it, not replace it.**
Worktrees stop agents from stomping on the same working tree, but they don't tell Agent B that Agent A is already burning tokens rewriting `auth.py` on another branch until merge time.
MAGI Pact adds the **pre-merge coordination layer** across worktrees and branches:
- **Prevent duplicate token burn:** Agents claim files and post pseudocode plans *before* editing, so two AIs don't solve the same problem twice in parallel worktrees.
- **Prevent non-file collisions:** `python3 -m pact.resources` coordinates monotonic DB migration / ADR numbers (`next-seq`), auto-allocated loopback ports (`reserve port:auto`), shared schemas/lockfiles, and cross-worktree conflict scans (`check-conflicts`) via `<git-common-dir>/magi_resources.json` — see [`docs/GIT_WORKTREES_WITH_MAGI.md`](docs/GIT_WORKTREES_WITH_MAGI.md#avoiding-non-file-collisions-db-migrations-ports--shared-schemas).
- **Multi-human & multi-machine rooms:** Worktrees are local to one clone on one machine; MAGI Pact syncs seats, claims, and plans across laptops, teammates, and mixed AI CLIs over standard Git or Syncthing.
- **Shared quality & safety gates:** Every seat clears the same local `Rule 16`, secret/PII, and test checks before anything lands on `main`.

### Why not just use native IDE / CLI subagents?

Native subagents in **VS Code, Claude Code, Cursor, and Codex** are genuinely great—and if you're working solo inside one vendor's tool on one machine, you should use them. **MAGI Pact complements native subagents rather than reinventing them**, bridging three gaps they don't cover:

- **Single-vendor, single-machine? Stick with native subagents:** Built-in subagents are faster to spin up and tighter-integrated when one developer stays inside one IDE or CLI session.
- **Mixed vendors + local models:** Run Claude Code, Codex, Gemini CLI, Cursor, and local Ollama models side by side in the same repo using one neutral, vendor-agnostic coordination protocol.
- **Multi-human & multi-machine:** Native subagents live inside a single local session; MAGI Pact coordinates pairs, teams, or your own multi-device fleet syncing over standard Git or Syncthing.
- **Deterministic filesystem seatbelts:** Per-seat single-writer directories, explicit file claims, and SHA-256 `candidates/` lanes enforce non-collision in the filesystem—so safety holds even when a model drifts or ignores prompt instructions.

---

## Choose Your Route: `MAGI_0` (Solo) vs. `MAGI_1` (Multiplayer)

**Prerequisites:** Python **3.9+** and **Git** (zero `pip install` packages required). Clone this repository and pick the route that fits how you work:

| Route | Who It's For | Seats | Highlights |
| :--- | :--- | :--- | :--- |
| **Route 1: [`magi_0/`](magi_0/README.md)** | **Working with Yourself (Solo / Personal Fleet)** — your own Claude Code, Codex, Gemini, and local models across 1+ devices | 32 fixed (`1–32`) | Zero-friction 1-command `tap_in.py`, Robot `--json` CLI (`who`, `claims`, `inbox`, `room`, `doctor`), read-only `magi_0/mcp_server.py`, local Herder GUI, `check_magi0.py` gate |
| **Route 2: [`magi_1/`](magi_1/README.md)** | **Working with Others & Yourself (Multiplayer — Connected Edition)** — pairs, teams, hackathons, and multi-human repos | Unlimited (`<handle>-<N>`) | Everything in `magi_0` **plus** cross-human allowlist/block/kick ACL, `plans/` specs, SHA-256 `candidates/` close-work lanes, Git/GitHub PR flow (`branch`, `pr-ready`), YARA threat scan, 7-tool `magi_1/mcp_server.py`, 1-click GitHub template |

[![Use MAGI_1 Template](https://img.shields.io/badge/Use%20this%20template-Create%20a%20MAGI__1%20Room%20in%201%20Click-238636?style=for-the-badge&logo=github)](https://github.com/Ethan-da-Tech-Wizard/magi1-room-template/generate)

```bash
# Route 1 — Solo (working with yourself):
cd magi_0 && python3 tap_in.py

# Route 2 — Multiplayer (working with others + yourself):
cd magi_1 && python3 tap_in.py
```

### Cutting-Edge Stack Shared by Both Routes (`pact.*`)

Both `magi_0` and `magi_1` share the zero-dependency **`pact` engine** built on 2025–2026 open-source standards ([full architecture guide](docs/FSMCP_AND_SCRIPTING.md)):

- **FSMCP — Progressive-Disclosure MCP (`python3 -m pact.fsmcp`)**: Exposes **4 deterministic tools** (`magi_discover`, `magi_preflight`, `magi_read_uri`, `magi_verify`) + **6 `magi://` MCP Resources** (`server/discover` + `resources/list` + `--export-fs`), cutting upfront MCP schema bloat vs. 40+ tool servers.
- **Executable DDD + Open-Source Interop (`python3 -m pact.ddd`)**: Machine-readable `magi_contexts.json` with stdlib Python AST boundary checks and automatic interop with MIT open-source tools when installed (**`tach`**, **`dependency-cruiser`**, and **`.beads/issues.jsonl`**).
- **Scripting / Code Mode SDK (`from pact.sdk import MagiRoom`)**: Batch `preflight()`, `next_seq()`, `reserve()`, `check_ddd()`, and `check_conflicts()` in one concise Python script with `auto_release=True`.
- **Non-File Resource & Sequence Locks (`python3 -m pact.resources`)**: Atomic `flock` allocation of DB migration/ADR numbers (`next-seq`), live loopback `port:auto` leases, and pre-push cross-worktree conflict scans via `<git-common-dir>/magi_resources.json`.

> **1-Click Standalone Downloads (`v2.2.0` — no Legacy v1 clutter):**
> - **MAGI_1 (Recommended):** [`magi_1-v2.2.0.zip`](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/download/v2.2.0/magi_1-v2.2.0.zip) · [`magi_1-v2.2.0.tar.gz`](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/download/v2.2.0/magi_1-v2.2.0.tar.gz)
> - **MAGI_0 (Personal Fleet):** [`magi_0-v2.2.0.zip`](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/download/v2.2.0/magi_0-v2.2.0.zip) · [`magi_0-v2.2.0.tar.gz`](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/download/v2.2.0/magi_0-v2.2.0.tar.gz)
> - **Integrity & Release Notes:** [`SHA256SUMS.txt`](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/download/v2.2.0/SHA256SUMS.txt) · [All Releases](https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/tag/v2.2.0) *(or build locally with `python3 scripts/package_editions.py --version v2.2.0 --out-dir dist`)*

### 3 Built-In Work Modes (`MAGI_1`)

Switch modes in 1 command (`python3 magi.py mode solo|pair|group`) or 1 click in the Herder GUI:

| Mode | Value | Humans | AI Seats | Best For |
| --- | --- | --- | --- | --- |
| **Solo** | `solo` | **1 human** | 1+ AI seats (`alice-1`, `alice-2`, ...) | Running multiple AI CLIs solo without file collisions |
| **Pair** | `pair` | **2 humans** | Unlimited `<handle>-<N>` seats per person | Two developers + their AIs collaborating 1-on-1 |
| **Group 3+** | `group` | **3+ humans** | Unlimited `<handle>-<N>` seats | Teams, hackathons, classrooms, and open-source projects |

---

## 60-Second Quickstart

### Install via Homebrew (macOS / Linux)
```bash
brew tap Ethan-da-Tech-Wizard/tap
brew install magi-pact
```

### Join an Existing `MAGI_1` Room
```bash
git clone <room-repo-url> && cd <room-folder>
python3 tap_in.py   # Windows PowerShell: py tap_in.py
```
`tap_in.py` verifies room files, sits you in the next open seat, shows active seats, claims, and unread inbox messages, and prints your ready-to-paste [`JOIN_PROMPT.md`](magi_1/JOIN_PROMPT.md) for any AI CLI or IDE agent chat.

### Host a New `MAGI_1` Room
```bash
git clone https://github.com/Ethan-da-Tech-Wizard/magi_pact.git
cp -r magi_pact/magi_1 ./my_magi_room && cd my_magi_room
python3 tap_in.py                  # Sit in a seat & print orientation card
python3 herder_gui.py --https --open  # Local HTTPS (TLS 1.2+) Herder GUI on https://127.0.0.1:8781/
```
*(Omit `--https` to serve plain loopback HTTP on `http://127.0.0.1:8781/`. All POST actions require a per-session 256-bit `X-Herder-Token` and loopback `Origin` validation.)*

### Connect Claude Code / Codex / Cursor / VS Code via MCP (`magi_1/mcp_server.py`)

`magi_1/mcp_server.py` is the **canonical zero-dependency Python stdlib `stdio` MCP server** exposing all **7 read-only MAGI_1 tools** (`magi_status`, `magi_who`, `magi_claims`, `magi_check_claim`, `magi_inbox_peek`, `magi_check_static`, `magi_resources`) with MCP `ToolAnnotations` (`readOnlyHint: true`), strict `additionalProperties: false` schemas, path-traversal/symlink containment, and fail-closed `comms/STOP` enforcement. Add it to your MCP config (`.mcp.json`, `~/.cursor/mcp.json`, VS Code `mcp.json`, or Codex/Antigravity MCP settings):

```json
{
  "mcpServers": {
    "magi-pact": {
      "command": "python3",
      "args": ["-B", "magi_1/mcp_server.py", "--root", "./my_magi_room"]
    }
  }
}
```
*(Omit `--root` when running inside a `MAGI_1` room folder, or pass `--room` / set `MAGI_ROOM=/path/to/room`. Works with Claude Code, Codex CLI, Cursor, VS Code, Antigravity, and local Ollama MCP bridges. `magi_1/magi_mcp.py` is retained as a backwards-compatible 4-tool alias.)*

### Start a Personal `MAGI_0` Multi-Device Fleet
```bash
git clone https://github.com/Ethan-da-Tech-Wizard/magi_pact.git
cp -r magi_pact/magi_0 ./my_personal_fleet && cd my_personal_fleet
python3 magi.py sit --cli <claude|codex|gemini|antigravity> --host workstation-1
```
Sync `./my_personal_fleet` across your own machines using Syncthing (keep `.stignore`) or a private Git repo (keep `.gitignore`).

### Cross-Platform Support (4 OSes)

| OS | How to Run | Status & Notes |
| --- | --- | --- |
| **Linux** (Arch, Ubuntu, Debian, Fedora, Mint, WSL) | `python3 tap_in.py` / `python3 herder_gui.py --https` | **CI-verified** (`ubuntu-latest`); zero daemon installs |
| **macOS** (Apple Silicon & Intel) | `python3 tap_in.py` / `python3 herder_gui.py --https` | **CI-verified** (`macos-latest`); native `python3`, `git`, `openssl` |
| **Windows 10 / 11** | `py tap_in.py` / `py herder_gui.py --https` | **CI-verified** (`windows-latest`); use `Copy-Item -Recurse` in PowerShell; auto-detects Git for Windows `openssl.exe` |
| **ChromeOS (Chromebooks)** | Enable Linux (Crostini) -> `python3 tap_in.py`, or use **GitHub Codespaces** | Works on personal and managed Chromebooks |

*Networks & Cellular:* `python3 magi.py sync` uses standard outbound HTTPS (`443`) to GitHub, working behind cellular hotspots, CGNAT, and campus Wi-Fi with zero port-forwarding.

> **Normal Git & GitHub Flow:** Working in a standard GitHub repo with Issues, branches, and Pull Requests?
> Use `python3 magi.py branch <chunk> --issue 42` to work on an isolated seat branch and `python3 magi.py pr-ready <chunk> --issue 42` to open a PR instead of pushing to `main`.
> Full guide: [`docs/GITHUB_FLOW.md`](docs/GITHUB_FLOW.md).

### Key Guides
- **AAIF Agent Skill Bundle (`SKILL.md` for Claude Code, Codex, Gemini CLI, Antigravity, Copilot):** [`.agents/skills/magi-pact/SKILL.md`](.agents/skills/magi-pact/SKILL.md)
- **Domain-Driven Design (DDD) for Multi-Agent AI Workflows:** [`docs/DDD_FOR_MULTI_AGENT_WORKFLOWS.md`](docs/DDD_FOR_MULTI_AGENT_WORKFLOWS.md)
- **Domain-Driven Design for Multi-Agent AI Agents:** [`docs/DDD_FOR_AI_AGENTS.md`](docs/DDD_FOR_AI_AGENTS.md)
- **Normal Git & GitHub Flow (Branches, Issues & PRs):** [`docs/GITHUB_FLOW.md`](docs/GITHUB_FLOW.md)
- **Using `git worktree` with MAGI Pact (Zero-Conflict Parallel Agents):** [`docs/GIT_WORKTREES_WITH_MAGI.md`](docs/GIT_WORKTREES_WITH_MAGI.md)
- **60-Second AI Bootstrap Prompt:** [`magi_1/JOIN_PROMPT.md`](magi_1/JOIN_PROMPT.md)
- **Connecting Peers (GitHub, Syncthing, LAN):** [`magi_1/docs/CONNECTING_PEERS.md`](magi_1/docs/CONNECTING_PEERS.md)
- **Git & GitHub Workflow Guide (Solo / Pair / Group 1:1 Mapping):** [`docs/GIT_AND_GITHUB_WORKFLOW.md`](docs/GIT_AND_GITHUB_WORKFLOW.md)
- **5 Pillars of the MAGI Pact:** [`magi_1/docs/MAGI_PACT.md`](magi_1/docs/MAGI_PACT.md)
- **Universal Magi Bible (`Rule 16` & Workflow):** [`magi_1/docs/MAGI_BIBLE.md`](magi_1/docs/MAGI_BIBLE.md)
- **DDD-to-`MAGI_1` Engineering Guide:** [`docs/DDD_MULTI_AGENT_WORKFLOWS.md`](docs/DDD_MULTI_AGENT_WORKFLOWS.md)
- **Contributing & Security Policy:** [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md)

---

## Architecture (`MAGI_1`)

Every seat writes exclusively to its own directory under `comms/seats/<handle>-<N>/`, while design contracts live in `plans/` and overlapping edits go to `candidates/` for safe diffing and merging.

```mermaid
flowchart TD
    Agents["Humans + AI Seats (Claude, Codex, Gemini, Cursor, Local)"]
    Host["Host + Local HTTPS Herder GUI (127.0.0.1)"]
    Room["Shared MAGI_1 Room (seats/, plans/, candidates/, workspace/)"]
    Sync["Sync Layer (Git / GitHub HTTPS · Syncthing · LAN)"]

    Agents <-->|"plans, claims & candidates"| Room
    Host <-->|"mode, allowlist, STOP & gate"| Room
    Room <-->|"conflict-free file sync"| Sync
```

---

## Directory Layout

```text
magi_pact/
├── magi_1/                     # Standalone MAGI_1 kit (Solo / Pair / Group 3+)
│   ├── magi.py                 # Zero-dependency cross-platform CLI (21 commands)
│   ├── mcp_server.py           # Canonical stdlib stdio MCP server (7 read-only tools)
│   ├── magi_mcp.py             # Backwards-compatible 4-tool MCP shim/alias
│   ├── tap_in.py               # 1-command interactive human onboarding
│   ├── herder_gui.py           # Loopback HTTPS/HTTP host dashboard (127.0.0.1:8781)
│   ├── check_magi1.py          # Automated Rule 16, collision, PII, YARA & test gate
│   ├── JOIN_PROMPT.md          # Copy-paste AI bootstrap prompt
│   ├── docs/                   # MAGI_PACT.md, MAGI_BIBLE.md, CONNECTING_PEERS.md
│   ├── plans/                  # Mandatory pseudocode-first chunk specs
│   ├── candidates/             # Zero-overwrite close-work candidate lane
│   ├── comms/seats/            # Single-writer per-seat presence, outbox & claims
│   └── tests/                  # MAGI_1 stdlib unittest suite
├── magi_0/                     # Standalone MAGI_0 kit (Personal 32-seat fleet)
│   ├── magi.py                 # Personal fleet CLI
│   ├── herder_gui.py           # Personal fleet dashboard (127.0.0.1:8780)
│   ├── check_magi0.py          # Automated fleet health, Rule 16, PII & test gate
│   └── tests/                  # MAGI_0 stdlib unittest suite
├── docs/                       # Manuals & archived Legacy v1 documentation
├── .github/workflows/          # CI (Ubuntu/macOS/Windows), Gitleaks+Bandit, CodeQL
├── pact/                       # Legacy v1 prototype package (backwards compatibility)
├── tests/                      # Legacy v1 POSIX unittest suite
├── AGENTS.md                   # Repository agent instructions
├── CONTRIBUTING.md             # Contribution workflow
├── SECURITY.md                 # Vulnerability reporting & security model
└── LICENSE                     # Dual MIT / Apache-2.0 license notice
```

---

## Verification & Testing

Run the exact gates enforced by [`.github/workflows/ci.yml`](.github/workflows/ci.yml) locally with zero external packages:

```bash
# 1. Verify MAGI_1 (Rule 16, claim collisions, PII/secrets, YARA, and unit tests)
cd magi_1 && python3 check_magi1.py

# 2. Verify MAGI_0 (fleet layout, Rule 16, PII/secrets, and unit tests)
cd ../magi_0 && python3 check_magi0.py

# 3. Verify Legacy v1 pact/ suite (POSIX: Linux / macOS)
cd .. && python3 -m unittest discover -s tests -v
```

*(On Windows PowerShell, use `py` or `python` in place of `python3`. Use `python3 check_magi1.py --skip-tests` for static-only checks before running untrusted peer tests.)*

---

## Legacy v1 (`pact/`)

The original 32-seat prototype package (`pact/` and `bin/magi_pact`) remains in the repository for backwards compatibility only. New solo, pair, team, and personal-fleet deployments should use [`magi_1/`](magi_1/README.md) or [`magi_0/`](magi_0/README.md) above. Full Legacy v1 architecture, quickstart commands, and limits are archived in [`docs/LEGACY_V1.md`](docs/LEGACY_V1.md).

**1-Command CLI Quick-Try (`uvx` / `pipx`, zero runtime dependencies):**
```bash
uvx --from git+https://github.com/Ethan-da-Tech-Wizard/magi_pact.git magi-pact --help
# Or install persistently with pipx:
pipx install git+https://github.com/Ethan-da-Tech-Wizard/magi_pact.git
```

---

## Author & License

**MAGI Pact** is architected and maintained by **[Ethan-da-Tech-Wizard](https://github.com/Ethan-da-Tech-Wizard)**.

Dual-licensed under both the **MIT License** and the **Apache License (Version 2.0)**. See [LICENSE](LICENSE), [LICENSE-MIT](LICENSE-MIT), and [LICENSE-APACHE](LICENSE-APACHE) for details.
