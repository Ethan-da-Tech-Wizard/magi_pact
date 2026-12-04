# Using MAGI_1 with Standard Git & GitHub Flow

> **In Plain English:** You keep your normal GitHub workflow—Issues, feature branches, Pull Requests, and CI—without learning a new source-control system. MAGI_1 simply sits underneath as a traffic controller so multiple AI coding agents never collide, overwrite each other's files, or push half-baked edits straight to `main`.

---

## Visual Workflow

```mermaid
flowchart TD
    A["1. GitHub Issue (#42) & Plan — magi.py plan (plans/&lt;chunk&gt;.md)"]
    B["2. Feature Branch — magi.py branch (magi/&lt;seat&gt;/&lt;chunk&gt;)"]
    C["3. Claim Files — magi.py claim (or candidates/ lane if overlapping)"]
    D["4. Verify & Prep PR — check_magi1.py + magi.py pr-ready"]
    E["5. GitHub Pull Request + Required CI Review"]
    F["6. Merge to main & Release Claim — magi.py unclaim"]

    A --> B --> C --> D --> E --> F
```

---

## 1-to-1 Concept Mapping

If you already know basic GitHub Flow, you already know 90% of MAGI_1:

| Git / GitHub Concept | MAGI_1 Equivalent | Why It Helps |
| --- | --- | --- |
| **GitHub Issue (`#42`)** | `plans/<chunk>.md` via `magi.py plan` | Forces every AI to write its interface contract and pseudocode *before* editing code. |
| **Feature Branch** | `magi/<seat>/<chunk>` via `magi.py branch` | Keeps each AI seat's work isolated off `main` with clear attribution. |
| **File Ownership** | `magi.py claim <files> --chunk <chunk>` | Blocks a second AI from silently overwriting a file another seat is actively editing. |
| **Overlap / Conflict Prep** | `candidates/<seat>/<chunk>/` via `magi.py candidate` | Lets a second AI draft an alternative edit with a `BASE_SHA256.json` snapshot—zero overwrites. |
| **PR Description** | `magi.py pr-ready <chunk> --issue 42` | Auto-generates a clean PR summary linking the Issue, plan, claimed files, and gate status. |
| **Local Pre-Flight / CI** | `python3 check_magi1.py` | Verifies Rule 16 comments, zero claim collisions, zero PII/secrets, and passing tests. |
| **Post-Merge Cleanup** | `magi.py unclaim --all` & `magi.py leave` | Frees claimed paths and seat state once the PR lands on `main`. |

---

## 60-Second Normal Project Walkthrough

Assume your team has **GitHub Issue `#42`** (*"Add passwordless login"*) and you are working inside `magi_1/`.

> **Windows note:** Use `py` or `python` wherever `python3` appears below.

### 1. Tap in to a seat
```bash
python3 tap_in.py --user alice --cli claude
```
This assigns you an isolated seat (for example `alice-1`) and prints your room status, active claims, and unread messages.

### 2. Write the pseudocode plan first
```bash
python3 magi.py plan auth-login \
  --goal "Add passwordless login (#42)" \
  --files workspace/auth.py,workspace/tokens.py
```
Open `plans/auth-login.md` and fill in the interface contract and step-by-step pseudocode before writing code.

### 3. Cut a seat-scoped feature branch
```bash
python3 magi.py branch auth-login --issue 42
```
Creates and switches to `magi/alice-1/auth-login`, keeping `main` clean and tying your branch to Issue `#42`.

### 4. Claim your files before editing
```bash
python3 magi.py claim workspace/auth.py workspace/tokens.py --chunk auth-login
```
- **Different files ("far things"):** Claim succeeds immediately—edit at full speed.
- **Same file ("close things"):** If another seat already claimed `workspace/auth.py`, `claim` refuses cleanly. Branch into the zero-overwrite candidate lane instead:
  ```bash
  python3 magi.py candidate auth-login workspace/auth.py
  ```

### 5. Implement, then run the MAGI safety gate
```bash
python3 check_magi1.py
```
Confirms your code passes Rule 16 comment coverage, zero claim collisions, zero leaked PII/secrets, and the unit test suite.

### 6. Generate your PR body and open the Pull Request
```bash
python3 magi.py pr-ready auth-login --issue 42 --out /tmp/pr.md
git push -u origin magi/alice-1/auth-login
gh pr create --title "feat(auth): add passwordless login (#42)" --body-file /tmp/pr.md
```

### 7. Merge on GitHub and release your claim
Once CI is green and the PR is merged into `main`:
```bash
git checkout main && git pull
python3 magi.py unclaim --all
python3 magi.py leave          # Optional when signing off for the day
```

---

## Solo, Pair & Group (3+) Patterns

Switch modes anytime with `python3 magi.py mode solo|pair|group`:

### Solo (`solo` — 1 human, 2–3 parallel AI branches)
- Open multiple seats under your own handle (`alice-1`, `alice-2`, `alice-3`), each on its own `magi/<seat>/<chunk>` branch.
- Point each AI at separate files (for example, `alice-1` on `workspace/auth.py` and `alice-2` on `workspace/billing.py`).
- Because claims are enforced locally across seats, your AI agents cannot step on each other's edits.
- Open a separate PR per seat branch, review the diffs yourself, and merge them into `main` one by one.

### Pair (`pair` — 2 humans + their AIs)
- Split the sprint's GitHub Issues by module or interface contract in `plans/<chunk>.md`.
- Each developer runs their own AI seat(s) on `magi/<handle>-<N>/<chunk>` branches and opens standard GitHub PRs.
- **Cross-review rule:** Human A reviews Human B's AI-authored PRs (and vice versa), checking the `plans/<chunk>.md` contract, the git diff, and the `check_magi1.py` result before approving.
- If both humans need to touch the same hot file, the second seat uses `magi.py candidate` so both approaches can be compared cleanly before merging.

### Group 3+ (`group` — Teams, classrooms, and open-source repos)
Pair MAGI_1 with standard GitHub repository guardrails so `main` stays rock-solid at scale:

1. **Branch Protection on `main`:**
   - Require a Pull Request before merging (block direct pushes to `main`).
   - Require at least 1–2 human approvals and dismiss stale approvals on new pushes.
2. **`CODEOWNERS`:**
   - Assign domain owners to critical paths (e.g., `/workspace/auth/` or `/.github/`) so AI-generated PRs touching sensitive code automatically request the right human reviewers.
3. **Required CI Status Checks:**
   - Run `python3 check_magi1.py` (plus your project's own linter/test suite) in GitHub Actions on every PR.
   - Mark those checks as **Required** so no PR with a claim collision, secret leak, missing Rule 16 comments, or failing test can be merged.
4. **Automatic Stale-Seat Hygiene:**
   - Inactive seats expire after 2 hours (`python3 magi.py reap`), so a teammate who closes their laptop never holds a file claim hostage.

---

## Related Documentation

- [MAGI_1 Quick Start & CLI Reference](../magi_1/README.md)
- [MAGI Pact Architecture](ARCHITECTURE.md)
- [Connecting Peers (GitHub, Syncthing & LAN)](../magi_1/docs/CONNECTING_PEERS.md)
- [Troubleshooting Guide](TROUBLESHOOTING.md)
