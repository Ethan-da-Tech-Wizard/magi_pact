# Using `git worktree` with MAGI Pact (`MAGI_1`)

> **In Plain English:** `git worktree` gives each AI coding agent its own folder and branch on disk so they cannot overwrite each other's working files. MAGI Pact adds the coordination layer across those worktrees—plans, file claims, candidate lanes, and PR handoffs—so two agents do not spend tokens building colliding changes in parallel.

---

## Why Pair `git worktree` with MAGI Pact?

`git worktree` and `magi_pact` solve two different halves of parallel AI coding:

| Problem | `git worktree` Alone | `git worktree` + MAGI Pact (`MAGI_1`) |
| --- | --- | --- |
| **Disk Isolation** | Each agent gets its own checkout directory and branch | Same disk isolation, paired with seat-scoped branches (`magi/<seat>/<chunk>`) |
| **Duplicate / Colliding Work** | Agent 2 has no idea Agent 1 is already rewriting `auth.py` until merge time | `plans/<chunk>.md` and `magi.py claim` declare intent *before* editing |
| **Overlapping Edits ("Close Work")** | Manual merge conflict resolution after both agents finish | Zero-overwrite `candidates/<seat>/<chunk>/` lane with `BASE_SHA256.json` drift tracking |
| **Multi-Human / Multi-Machine Sync** | Worktrees exist only on one local machine | Seats, plans, and claims sync across laptops and teammates over Git or Syncthing |
| **Quality & Safety Gates** | Relies on ad-hoc manual checks | Every worktree clears the same `check_magi1.py` gate (Rule 16, PII/secrets, collisions, tests) |

```mermaid
flowchart TD
    Main["Shared Git Repo (.git object store)"]
    WT1["Worktree 1: ./my-repo<br/>Branch: magi/alex-1/auth<br/>Seat: alex-1 (Claude)"]
    WT2["Worktree 2: ../wt-agent2<br/>Branch: magi/alex-2/billing<br/>Seat: alex-2 (Codex)"]
    Magi["MAGI_1 Coordination Layer<br/>plans/ · comms/seats/ · claims · candidates/"]
    PR["Pull Requests + CI -> main"]

    Main --- WT1
    Main --- WT2
    WT1 <-->|"plan, claim, check_magi1.py"| Magi
    WT2 <-->|"plan, claim, check_magi1.py"| Magi
    WT1 -->|"pr-ready"| PR
    WT2 -->|"pr-ready"| PR
```

---

## Solo Walkthrough: 2 Parallel AI Agents on One Machine

Assume your primary checkout is `./my-repo` (with the `magi_1/` kit inside it, or running directly in a `MAGI_1` room) and you want **Agent 1** on `auth-flow` while **Agent 2** works on `billing-csv`.

> **Windows note:** Substitute `py` or `python` wherever `python3` appears below.

### 1. Start Agent 1 in your main checkout

```bash
cd ./my-repo
python3 tap_in.py --user alex --cli claude
```

This assigns seat `alex-1`. Create the plan, cut the seat branch, and claim your files:

```bash
python3 magi.py plan auth-flow \
  --goal "Add session token refresh" \
  --files workspace/auth.py,workspace/tokens.py

python3 magi.py branch auth-flow --issue 42
python3 magi.py claim workspace/auth.py workspace/tokens.py --chunk auth-flow
```

### 2. Spin up a sibling worktree for Agent 2

From your main checkout, create a second working directory on its own branch (never check out the same branch twice):

```bash
git worktree add ../wt-agent2 -b magi/alex-2/billing-csv
```

Move into the new worktree and tap in as a second seat:

```bash
cd ../wt-agent2
python3 tap_in.py --user alex --cli codex
```

Verify the branch is off `main`, write the plan, and claim non-overlapping files:

```bash
python3 magi.py branch --check
python3 magi.py plan billing-csv \
  --goal "Add CSV invoice export" \
  --files workspace/billing.py

python3 magi.py claim workspace/billing.py --chunk billing-csv
```

> **Need to touch a file Agent 1 already claimed?** Do not edit it in place and hope Git sorts it out later. Branch it into the zero-overwrite candidate lane instead:
> ```bash
> python3 magi.py candidate billing-csv workspace/auth.py
> ```

### 3. Verify and open PRs from each worktree

When Agent 2 finishes its chunk inside `../wt-agent2`:

```bash
python3 check_magi1.py
python3 magi.py pr-ready billing-csv --issue 43
git push -u origin magi/alex-2/billing-csv
```

Use the printed `gh pr create` command (or open the PR on GitHub) to submit the change for review. Repeat the same steps in `./my-repo` for Agent 1 (`magi/alex-1/auth-flow`).

### 4. Clean teardown after merge

Once `magi/alex-2/billing-csv` is merged into `main`:

```bash
# Inside ../wt-agent2: release claims and seat
python3 magi.py unclaim --all
python3 magi.py leave

# Return to your primary checkout, remove the worktree, and prune metadata
cd ../my-repo
git worktree remove ../wt-agent2
git worktree prune
git branch -d magi/alex-2/billing-csv
git checkout main && git pull
```

---

## Team Walkthrough (Pair & Group 3+)

`git worktree` stays local to each developer's machine, while `magi_pact` syncs coordination state across the team via Git (or Syncthing).

1. **Set room mode once** (host or lead):
   ```bash
   python3 magi.py mode pair   # or: python3 magi.py mode group
   ```
2. **Sync before claiming:** Before creating a new worktree or claiming files, pull the latest `main` so you see every teammate's active seats and claims:
   ```bash
   git fetch origin && git checkout main && git pull
   python3 magi.py who
   python3 magi.py claims
   ```
3. **One worktree per active chunk:** Each teammate creates sibling worktrees using their own handle (`magi/alex-1/auth-flow`, `magi/sam-1/ui-nav`, `magi/priya-1/api-rate-limit`).
4. **Publish plans and claims early:** Push your branch (or run `python3 magi.py sync` on the room bus) right after running `plan` and `claim` so teammates' agents see the lock before touching the same files.
5. **Cross-review via PRs:** Every worktree opens a standard GitHub PR with `python3 magi.py pr-ready <chunk> --issue <N>`, runs `python3 check_magi1.py` in CI, and cleans up its worktree once merged.

---

## Avoiding Non-File Collisions (DB Migrations, Ports & Shared Schemas)

`git worktree` isolates source files on disk, but parallel agents can still collide on **non-file resources** that Git merges cleanly or never tracks:
- **DB migrations & ADRs:** Two worktrees both see `0042.sql` and create `0043_users.sql` and `0043_billing.sql` — Git merges both with zero conflict, breaking migration order.
- **Dev server ports & test databases:** Two worktrees both bind `127.0.0.1:3000` or reset the same local test DB.
- **Shared lockfiles & schemas:** Simultaneous edits to `package-lock.json`, `uv.lock`, or `prisma/schema.prisma`.

Use the zero-dependency Resource & Sequence Coordinator (`pact.resources`), which automatically stores shared state in `<git-common-dir>/magi_resources.json` across every sibling worktree on your machine:

```bash
# 1. Allocate a monotonic, never-reused migration or ADR number (seeded from disk)
python3 -m pact.resources next-seq migration --holder alex-1 --seed-dir migrations --intent "add sessions table"
# -> 0043  (next worktree calling next-seq gets 0044 automatically)

# 2. Lease the lowest free loopback port (skips leased & bound ports)
python3 -m pact.resources reserve port:auto --holder alex-1 --intent "vite dev server" --json

# 3. Lease a shared DB, schema, or lockfile before mutating it
python3 -m pact.resources reserve schema:prisma --holder alex-1 --ttl 1800 --intent "add User.role"
python3 -m pact.resources list --json

# 4. Scan all local worktrees for duplicate migration/ADR prefixes & unreserved shared files
python3 -m pact.resources check-conflicts --base origin/main --migration-dir migrations --adr-dir docs/adr

# 5. Release leases when done
python3 -m pact.resources release --all --holder alex-1
```

### Local `pre-push` Hook (`.git/hooks/pre-push`)

Block pushes automatically if any sibling worktree introduces a colliding migration/ADR prefix or an unreserved shared schema/lockfile edit:

```bash
#!/usr/bin/env bash
set -euo pipefail
python3 -m pact.resources check-conflicts \
  --base origin/main \
  --migration-dir migrations \
  --adr-dir docs/adr
```

### GitHub Actions CI Gate

Catch duplicate migration or ADR numeric prefixes across pull requests in CI:

```yaml
name: Resource & Sequence Conflict Check
on:
  pull_request:
    branches: [main]

jobs:
  check-conflicts:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - name: Check migration & ADR prefix collisions
        run: |
          python3 -m pact.resources check-conflicts \
            --base origin/main \
            --migration-dir migrations \
            --adr-dir docs/adr \
            --json
```

---

## Quick Troubleshooting

| Issue / Error | Cause | Fix |
| --- | --- | --- |
| `fatal: '<branch>' is already used by worktree at '...'` | Git forbids checking out the same branch in two worktrees at once. | Create a distinct seat branch with `-b`, e.g. `git worktree add ../wt-agent2 -b magi/alex-2/<chunk>`, or run `git worktree list` to see where the branch is checked out. |
| `fatal: '../wt-agent2' contains modified or untracked files` | `git worktree remove` refuses to delete a dirty directory (build artifacts, `.pyc`, local scratch files). | Commit or stash needed work first, remove temporary files, or—only if you are certain nothing needs saving—run `git worktree remove --force ../wt-agent2`. |
| Worktree folder was deleted manually (`rm -rf`), and Git still thinks the branch is locked | Stale administrative entries remain in `.git/worktrees/`. | Run `git worktree prune` from the main checkout, then confirm with `git worktree list`. |
| Seat claims still show up after removing a worktree | The worktree was removed before running `unclaim` / `leave`. | From your main checkout, run `python3 magi.py unclaim --all --seat <seat>` and `python3 magi.py leave --seat <seat>` (or `python3 magi.py reap` for seats inactive >= 2 hours). |
| `magi.py branch --check` fails inside a new worktree | The worktree was created directly on `main` or `master` without `-b`. | Switch to a seat branch: `python3 magi.py branch <chunk> --issue <N>`. |
| Two sibling worktrees don't see each other's new claims yet | Each worktree has its own working directory; uncommitted `comms/seats/` files stay local to the worktree that wrote them. | Commit/push your `plan` + `claim` (or `python3 magi.py sync`) and `git pull` in the other worktree before starting overlapping work. |

---

## Related Documentation

- [Normal Git & GitHub Flow (Branches, Issues & PRs)](GITHUB_FLOW.md)
- [Git & GitHub Workflow Guide (Solo / Pair / Group)](GIT_AND_GITHUB_WORKFLOW.md)
- [MAGI_1 Quick Start & CLI Reference](../magi_1/README.md)
- [Troubleshooting Guide](TROUBLESHOOTING.md)
