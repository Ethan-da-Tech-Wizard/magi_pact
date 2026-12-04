# MAGI + Git & GitHub Workflow Guide

A practical, 1:1 guide for dropping **MAGI Pact** (`MAGI_1` and `MAGI_0`) into any standard software repository so humans and AI coding agents work in parallel with **zero file overwrites and zero merge chaos**.

---

## Why Pair MAGI with Git & GitHub?

### In Plain English
Git and GitHub are built to combine code *after* people finish typing. When two or more AI coding assistants (or teammates with AI CLIs) edit the same repository at the same time, they often overwrite each other's changes or create painful merge conflicts before anyone even opens a Pull Request.

**MAGI stops collisions *before* a merge conflict happens:**
- Every AI agent sits in its own seat (`alice-1`, `bob-1`, or seats `1–32` in `MAGI_0`) and writes only to its own single-writer directory.
- Before editing code, each seat posts a short plan (`plans/<chunk-id>.md`) and **claims** exact files (`magi.py claim`).
- If two seats need to touch the same module, MAGI routes overlapping edits into a zero-overwrite `candidates/` lane instead of clobbering live files.

### For Senior Engineers
MAGI does **not** replace Git, GitHub Pull Requests, `CODEOWNERS`, or CI/CD. Instead, it acts as a lightweight, zero-dependency **pre-commit coordination layer** while **Git and GitHub remain the single source of truth** for:
- Branch isolation (`magi/<seat>/<topic>` feature branches and local `git worktree` sandboxes)
- Code review, required status checks, and `CODEOWNERS` approvals
- Automated CI, secret scanning, and SAST (`.github/workflows/ci.yml`, `security.yml`, `codeql.yml`)
- Linear `main` history (`Squash & Merge`) and signed/tagged releases

---

## 1:1 Mapping: MAGI Primitives ↔ Git & GitHub

Every MAGI command maps cleanly to a standard Git/GitHub concept:

| MAGI Primitive | Git & GitHub Equivalent | Why Both Matter |
| --- | --- | --- |
| `magi.py sit` | Checkout feature branch `magi/<seat>/<topic>` (or `git worktree add` for parallel local seats) | Gives each AI seat an isolated working copy — **never commit directly to `main`** |
| `magi.py plan` | GitHub Issue or Draft PR body | Locks down the goal, exact file list, interface contract, and pseudocode in `plans/<chunk-id>.md` before production code is written |
| `magi.py claim <files>` | Explicit PR file scope | Declares live ownership of exact paths so two seats do not edit the same file concurrently |
| `magi.py candidate` | Feature branch commits / Pull Request ready for review | Isolates overlapping "close work" in `candidates/<seat>/<chunk>/` with `BASE_SHA256.json` drift snapshots before reviewed merge |
| `magi.py send --kind review` *(peer review)* | GitHub Pull Request Review + required `CODEOWNERS` / CI checks | Pairs peer-agent review packets with human GitHub PR approvals |
| `check_magi1.py` / `check_magi0.py` | GitHub Actions CI gate (`.github/workflows/ci.yml`, `security.yml`, `codeql.yml`) | Runs the exact local quality, Rule 16, claim-collision, PII/secret, and unit test gates before pushing |
| `magi.py send` | PR review comment + concise bus receipt | Posts a verifiable receipt (commit SHA + PR URL) to the seat's single-writer outbox without shared-file merge conflicts |
| `magi.py leave` | PR merged (`Squash & Merge`), feature branch deleted, `git pull origin main` | Releases the seat, clears its file claims, and returns the local clone to a clean `main` |

---

## End-to-End Lifecycle (`MAGI + Git / GitHub`)

```mermaid
flowchart TD
    A["1. Sync Main (git pull --rebase origin main)"]
    B["2. Sit & Branch (magi.py sit + git switch -c magi/seat/topic or git worktree add)"]
    C["3. Plan First (magi.py plan -> plans/chunk.md + GitHub Issue / Draft PR)"]
    D["4. Claim Scope (magi.py claim files --chunk chunk)"]
    E{"Touching a file claimed by another seat?"}
    F["5a. Far Work: Edit claimed files directly on feature branch"]
    G["5b. Close Work: Isolate edits via magi.py candidate"]
    H["6. Local Verification Gate (python3 check_magi1.py or check_magi0.py)"]
    I["7. Push Branch & Open GitHub PR (ci.yml + security.yml + codeql.yml)"]
    J["8. Peer Review & Receipt (GitHub PR Review + magi.py send --kind review)"]
    K["9. Squash & Merge PR to main + Delete Branch"]
    L["10. Leave & Sync (magi.py leave + git pull origin main)"]

    A --> B
    B --> C
    C --> D
    D --> E
    E -->|"No (different files)"| F
    E -->|"Yes (same module)"| G
    F --> H
    G --> H
    H --> I
    I --> J
    J --> K
    K --> L
```

---

## Copy-Paste Cheat Sheets (All 3 Modes)

All examples below use `python3` (on Windows PowerShell, substitute `py`).

### 1. Solo Mode (`solo` — 1 Human + Multiple AI Agents via `git worktree`)

Best when you run 2+ AI CLIs (for example, Claude Code + Codex + Gemini CLI) on the same machine. Each AI gets its own `git worktree` folder and its own MAGI seat so their working trees never collide.

```bash
# 1. Set Solo mode on main and create a dedicated worktree + branch for this AI seat
python3 magi.py mode solo && git worktree add ../wt-alice-1 -b magi/alice-1/auth-fix

# 2. Enter the worktree and sit down in a MAGI seat
cd ../wt-alice-1 && python3 magi.py sit --user alice --cli claude

# 3. Write a pseudocode-first plan and claim exact files before editing
python3 magi.py plan auth-fix --goal "Fix token expiry check" --files src/auth.py,tests/test_auth.py --contract "validate_token() rejects expired JWTs"
python3 magi.py claim src/auth.py tests/test_auth.py --chunk auth-fix

# 4. After editing, run the local MAGI verification gate before committing
python3 check_magi1.py

# 5. Commit, push the feature branch, and open a PR (or merge locally to main)
git add src/auth.py tests/test_auth.py plans/auth-fix.md && git commit -m "fix(auth): reject expired tokens" && git push -u origin magi/alice-1/auth-fix

# 6. Once merged, release the seat, remove the worktree, and pull main
python3 magi.py leave && cd - && git worktree remove ../wt-alice-1 && git pull --rebase origin main
```

> **Using `MAGI_0` for a personal 32-seat multi-device fleet?** Replace step 2 with `python3 magi.py sit --cli claude --host workstation-1`, claim directly with `python3 magi.py claim src/auth.py`, and run `python3 check_magi0.py` before pushing.

---

### 2. Pair Mode (`pair` — 2 Humans + Their AIs via Feature Branches + PRs)

Best when two developers (and their AI assistants) build side-by-side on the same GitHub repository.

```bash
# 1. Sync main, ensure Pair mode, and cut your seat's feature branch
git pull --rebase origin main && python3 magi.py mode pair && git switch -c magi/bob-1/api-pagination

# 2. Sit down and check who is seated and what files are already claimed
python3 magi.py sit --user bob --cli codex && python3 magi.py who && python3 magi.py claims

# 3. Publish a pseudocode-first plan and claim your PR's file scope
python3 magi.py plan api-pagination --goal "Add cursor pagination to /items" --files src/api.py,tests/test_api.py --contract "GET /items?cursor= returns next_cursor"
python3 magi.py claim src/api.py tests/test_api.py --chunk api-pagination

# 4. Run the full verification gate (Rule 16, claim collisions, PII/secrets, tests)
python3 check_magi1.py

# 5. Push branch, open GitHub PR, and post a bus review receipt with commit SHA + PR URL
git add src/api.py tests/test_api.py plans/api-pagination.md && git commit -m "feat(api): add cursor pagination" && git push -u origin magi/bob-1/api-pagination
python3 magi.py send --to all --kind review --packet PR-API-01 "PR ready: https://github.com/ORG/REPO/pull/42 (commit $(git rev-parse --short HEAD))"

# 6. After your partner approves and Squash-Merges the PR, leave and clean up
python3 magi.py leave && git switch main && git pull --rebase origin main && git branch -d magi/bob-1/api-pagination
```

---

### 3. Group Mode (`group` — 3+ Humans + Unlimited Seats + Branch Protection & Releases)

Best for teams, hackathons, classrooms, and open-source maintainers coordinating many humans and AI seats simultaneously.

#### Team Workflow
1. **Configure Room & Access:** Set `python3 magi.py mode group` (default: unlimited humans and seats). For private or invite-only repos, approve handles with `python3 magi.py allow <handle>` (populates `comms/ALLOWLIST.txt`).
2. **One Branch Per Seat/Chunk:** Every contributor creates `magi/<seat>/<chunk-id>` from an up-to-date `main` and records `plans/<chunk-id>.md` via `python3 magi.py plan ...`.
3. **Far Work vs. Close Work:**
   - **Far work (disjoint files):** Claim with `python3 magi.py claim <paths> --chunk <chunk-id>` and develop in parallel.
   - **Close work (same module or contested file):** Isolate edits with `python3 magi.py candidate <chunk-id> <source_file>` so `candidates/<seat>/<chunk>/` tracks `BASE_SHA256.json` without overwriting a teammate's live file.
4. **Verify Locally Before Opening a PR:** Run `python3 check_magi1.py` (or `python3 check_magi1.py --skip-tests` first when auditing an untrusted external PR).
5. **Review & Merge:** Open a GitHub Pull Request referencing `plans/<chunk-id>.md`, post a `magi.py send --to all --kind review` receipt with the commit SHA and PR URL, wait for required GitHub Actions (`ci.yml`, `security.yml`, `codeql.yml`) and `CODEOWNERS` approval, then **Squash & Merge**.
6. **Release Tags & Cleanup:** Each contributor runs `python3 magi.py leave` and deletes their merged branch. Maintainers cut releases from protected `main` using annotated semantic version tags:
   ```bash
   git switch main && git pull --rebase origin main
   git tag -a v2.1.0 -m "Release v2.1.0"
   git push origin v2.1.0
   ```
   *(In this repository, pushing a `v*` tag triggers `.github/workflows/release.yml` automatically.)*

#### Recommended GitHub Branch Protection Settings (`main`)
Configure these rules under **Settings → Branches → Branch protection rules** (or **Rulesets**) for `main`:
- [x] **Require a pull request before merging** (minimum **1 approving review**; **2** for regulated/production repos)
- [x] **Dismiss stale pull request approvals when new commits are pushed**
- [x] **Require review from Code Owners** (`CODEOWNERS`)
- [x] **Require status checks to pass before merging** and **Require branches to be up to date before merging** (`ci.yml`, `security.yml`, `codeql.yml`)
- [x] **Require conversation resolution before merging**
- [x] **Restrict force pushes** and **Block branch deletions** on `main`
- [x] **Prefer `Squash & Merge`** with **Automatically delete head branches** enabled

---

## Golden Safety Rules

1. **Never push secrets or PII:** Keep `.gitignore` and `.stignore` intact so `.magi_local/` (private seat tokens and local TLS keys) is never tracked by Git or synced by Syncthing. Never commit API keys, passwords, private emails, phone numbers, or personal home-directory paths.
2. **Never force-push shared branches (and never commit directly to `main`):** Always work on `magi/<seat>/<topic>` branches or isolated `git worktree` checkouts. If `origin/main` advances, update cleanly with `git pull --rebase origin main`.
3. **Always run `check_magi*.py` before opening a PR:** Run `python3 check_magi1.py` (or `python3 check_magi0.py`) before every push. When reviewing untrusted peer code, run `python3 check_magi1.py --skip-tests` first to complete static PII, secret, collision, and threat checks before executing any test code.
4. **Honor `comms/STOP` immediately:** If `comms/STOP` exists anywhere in the room, halt all file edits, commits, and pushes immediately until a human inspects the state and clears the stop brake (`python3 magi.py stop --clear`).
5. **Respect the 2-Hour Inactivity Force-Leave Law:** Any seat idle for **120 minutes** is automatically force-released and its claims are cleared. During long code reviews or CI runs, keep an active seat alive with `python3 magi.py heartbeat`, and always run `python3 magi.py leave` when signing off.
