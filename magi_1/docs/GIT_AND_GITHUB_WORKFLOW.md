# Using MAGI_1 in Any Normal Git & GitHub Project

You do not need a special repository structure or a custom server to use **MAGI_1**. You can drop `magi_1/` into **any normal Git + GitHub project** (`my-app`, a web app, a CLI tool, a library, or a hackathon repo) so humans and AI coding agents work together using standard Git branches, Pull Requests, code reviews, and GitHub Actions CI — with **zero file overwrites**.

`MAGI_1` does not replace Git or GitHub. Instead, it adds a lightweight, plain-file coordination layer on top of your existing workflow so two developers (or two AI agents run by the same developer) never silently clobber each other's files before a Pull Request is even opened.

---

## Drop-In Setup (2 Minutes)

1. **Copy `magi_1/` into your existing repo** (for example, `my-app/magi_1/`).
2. **Copy the PR CI gate template** into your repo's workflows folder:
   ```bash
   mkdir -p .github/workflows
   cp magi_1/templates/magi-pr-gate.yml .github/workflows/magi-pr-gate.yml
   ```
3. **Protect `main` on GitHub:** Enable branch protection on `main` (require Pull Requests and the `MAGI_1 PR Gate` status check before merging).
4. **Ignore local seat tokens:** Ensure `.magi_local/` is listed in your `.gitignore` so local seat tokens are never committed.

---

## 1-to-1 Mapping: Standard Git/GitHub <-> MAGI_1

Every standard Git and GitHub habit maps directly to a `MAGI_1` step:

| Standard Git / GitHub Concept | MAGI_1 Equivalent | Why It Helps |
| --- | --- | --- |
| **GitHub Issue** | `magi.py plan <chunk> --files ...` (`plans/<chunk>.md`) | Locks down the goal, exact file list, interface contract, and pseudocode **before** any AI edits code. |
| **Feature Branch** (`git switch -c magi/<seat>/<chunk>`) | `magi.py branch <chunk>` + `magi.py claim` | Isolates commits per seat/chunk on a clean feature branch while broadcasting active file locks to every other seat. |
| **Competing Edits / Merge Conflicts** | `magi.py candidate <chunk> <file>` (`candidates/` + `BASE_SHA256.json`) | When another seat already owns a file, you work in a zero-overwrite candidate lane with a SHA-256 base snapshot for safe diffing and merging. |
| **Pull Request & Code Review** | `check_magi1.py` + `.github/PULL_REQUEST_TEMPLATE.md` + `magi.py send --to all --kind review` | Verifies Rule 16 comments, zero PII/secrets, and zero collisions locally before opening the PR, then notifies peers that the PR is ready for review. |
| **GitHub Actions CI** | Drop-in [`templates/magi-pr-gate.yml`](../templates/magi-pr-gate.yml) | Automatically enforces Rule 16, zero PII/secrets, claim collision checks, and threat/YARA scanning on every PR and `main` push. |
| **Merge & Cleanup** | `magi.py unclaim` + update `MASTER_HANDOFF.md` + `magi.py leave` | Releases file claims, records the latest state for the next human or AI in under 300 words, and frees the seat cleanly after the PR merges. |

---

## End-to-End Lifecycle

```mermaid
flowchart TD
    A["1. Sit Down & Sync (tap_in.py / git pull)"] --> B["2. Plan First: Issue to Plan (magi.py plan)"]
    B --> C["3. Create Feature Branch (magi.py branch)"]
    C --> D{"4. Claim Target Files (magi.py claim)"}
    D -- "Files Available" --> E["Edit Files on Feature Branch"]
    D -- "Already Claimed by Peer" --> F["Zero-Overwrite Candidate Lane (magi.py candidate)"]
    E --> G["5. Run Local Gate (check_magi1.py)"]
    F --> G
    G -- "Pass" --> H["6. Push Branch & Open PR (magi.py send --kind review)"]
    G -- "Fail" --> E
    H --> I["GitHub Actions CI (magi-pr-gate.yml)"]
    I -- "Checks Green & Reviewed" --> J["7. Merge PR on GitHub"]
    J --> K["8. Unclaim, Update MASTER_HANDOFF.md & Leave"]
```

---

## 6-Command Daily Developer Workflow

Run these 6 commands from inside your `magi_1/` directory during normal day-to-day feature work (shown with example handle `alice`, AI `claude`, and chunk `auth-login` in `my-app`):

> **Windows PowerShell note:** Replace `python3` with `py` or `python`, and run one command per line (do not chain commands with `&&`).

```bash
# 1. Sit down and orient yourself (active seats, claims, and unread messages)
python3 tap_in.py --user alice --cli claude

# 2. Write the pseudocode-first plan (comma-separated --files)
python3 magi.py plan auth-login --goal "Add login endpoint" --files ../src/auth.py,../src/tokens.py

# 3. Create a clean feature branch (magi/<seat>/<chunk>) and claim your files (space-separated)
python3 magi.py branch auth-login
python3 magi.py claim ../src/auth.py ../src/tokens.py --chunk auth-login

# 4. Implement your changes, then run the full local quality, PII, collision & test gate
python3 check_magi1.py

# 5. Commit on your feature branch, push to GitHub, and notify peers for PR review
git push -u origin HEAD
python3 magi.py send --to all --kind review --packet AUTH-01 "PR opened for auth-login"

# 6. After the PR merges on GitHub: release claims, update MASTER_HANDOFF.md, and sign off
python3 magi.py unclaim --all
python3 magi.py leave
```

*(If another seat already claimed `../src/auth.py` in Step 3, do not force-overwrite it — run `python3 magi.py candidate auth-login ../src/auth.py` to edit a safe copy inside `candidates/<seat>/auth-login/` with `BASE_SHA256.json`, then include or reconcile it during PR review.)*

---

## Tips for Solo, Pair, and Group Repos

### General GitHub Repo Hygiene (All Modes)
- **Protect `main`:** Turn on GitHub Branch Protection Rules for `main` (require a Pull Request before merging and require the `MAGI_1 PR Gate` workflow check to pass).
- **Never push directly to `main`:** Always work on a `magi/<seat>/<chunk>` feature branch and merge through a Pull Request.
- **Review `candidates/` explicitly in PRs:** If a PR introduces files under `magi_1/candidates/<seat>/<chunk>/`, compare them against `BASE_SHA256.json` and the current target file, merge the winning changes into the target file, and remove stale candidate copies before merging.

### Solo Mode (`python3 magi.py mode solo`)
- **1 human, multiple AI seats (`alice-1`, `alice-2`, ...):** Put each AI seat on its own `magi/alice-1/<chunk>` or `magi/alice-2/<chunk>` branch so you can review and merge each agent's PR independently.
- Keep one AI on far-apart files while another works on tests or docs; if two agents need the same file, let the second use `candidates/` so you can diff both approaches cleanly.

### Pair Mode (`python3 magi.py mode pair`)
- **2 humans (`alice` and `bob`) + their AI seats:** Assign each person distinct chunks via `plans/<chunk>.md` and cross-review each other's Pull Requests.
- Use `magi.py send --to all --kind review` when your PR is ready so your partner's AI seat sees it in `magi.py inbox --all`.

### Group 3+ Mode (`python3 magi.py mode group`)
- **3+ humans (clubs, hackathons, classrooms, open-source teams):** Keep PRs small (one `plans/<chunk>.md` per PR) so claims stay short-lived and reviews stay fast.
- Rely on GitHub Actions (`templates/magi-pr-gate.yml`) as the neutral referee on every PR, and use `python3 magi.py reap` if a teammate disconnects without running `magi.py leave` (seats idle for 2 hours are automatically eligible for cleanup).
- Never auto-run shell commands or scripts pasted by peers in room messages — always inspect diffs in the GitHub PR UI first.

---

## Related Guides

- [MAGI_1 README](../README.md) — Quick start, CLI cheat sheet, and work modes
- [Connecting Peers](CONNECTING_PEERS.md) — GitHub, Syncthing, and LAN room setup
- [PR Gate Workflow Template](../templates/magi-pr-gate.yml) — Drop-in GitHub Actions workflow
- [MAGI Pact](MAGI_PACT.md) — The 5 core pillars of zero-overwrite collaboration
