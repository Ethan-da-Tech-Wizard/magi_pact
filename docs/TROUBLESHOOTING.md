# MAGI Pact Troubleshooting & FAQ

Quick solutions for common setup, cross-platform, sync, and room-operation issues in **`MAGI_1`** and **`MAGI_0`**.

---

## 1. Windows PowerShell Gotchas

| Symptom | Cause | Fix |
| --- | --- | --- |
| `python3: The term 'python3' is not recognized` | Windows installs Python as `py` or `python` rather than `python3`. | Replace `python3` with `py` or `python` in all commands (e.g. `py tap_in.py`, `py magi.py who`, `py herder_gui.py --open`). |
| `cp -r` fails or prompts unexpectedly | PowerShell aliases `cp` to `Copy-Item`, which uses `-Recurse` instead of `-r`. | Use `Copy-Item -Recurse <source> <dest>` in PowerShell. |
| `&&` causes a parser error in Windows PowerShell 5.1 | Classic PowerShell 5.1 does not support `&&` command chaining (PowerShell 7+ does). | Separate commands with `;` or run them on separate lines (e.g. `py magi.py who; py magi.py doctor`). |
| `herder_gui.py --https` says `openssl` was not found | `openssl.exe` is not on `PATH` by default on Windows. | Install [Git for Windows](https://git-scm.com/downloads/win). `herder_gui.py` automatically detects Git's bundled `openssl.exe`, or you can add Git's `usr\bin` folder to your user `PATH`. |

---

## 2. Chrome OS (Chromebooks)

Chrome OS does not run Python directly in the Chrome browser shell, so use either:

1. **Crostini Linux (Recommended for local use):**
   - Open **Settings -> About ChromeOS -> Developers -> Linux development environment** and turn it on.
   - Open the **Terminal** app and run the standard Linux commands (`python3 tap_in.py`, `python3 magi.py who`, `python3 herder_gui.py`).
   - Browser access to `http://127.0.0.1:8781/` (or `8780` for `MAGI_0`) works directly from Chrome on ChromeOS because Crostini forwards loopback ports automatically.
2. **GitHub Codespaces (Zero local setup):**
   - Open your shared `MAGI_1` GitHub repository in a Codespace.
   - Run `python3 tap_in.py` and `python3 magi.py sync` directly in the Codespace terminal.

---

## 3. Command Syntax Gotchas (`plan` vs. `claim`)

The most common CLI mistake is mixing up path delimiters between `plan` and `claim`:

- **`magi.py plan --files` uses COMMAS (no spaces):**
  ```bash
  python3 magi.py plan auth-login --goal "Add login flow" --files workspace/auth.py,workspace/tokens.py
  ```
- **`magi.py claim` uses SPACES:**
  ```bash
  python3 magi.py claim workspace/auth.py workspace/tokens.py --chunk auth-login
  ```
- **`claim` requires an existing plan in `MAGI_1`:**
  If `magi.py claim` refuses because `plans/<chunk>.md` does not exist, scaffold and fill in the plan first with `python3 magi.py plan <chunk> --goal "..." --files ...`.

---

## 4. Seat Reaped After 2 Hours of Inactivity

**Why it happened:** Both `MAGI_1` and `MAGI_0` enforce the **2-hour (120-minute) inactivity law**. Any seat whose `last_seen` timestamp is older than 2 hours is automatically force-released and its claims are cleared so abandoned sessions never block teammates.

**How to prevent it during long quiet tasks:**
```bash
python3 magi.py heartbeat
```

**How to recover cleanly if your seat was reaped:**
1. Check current room state and claims:
   ```bash
   python3 magi.py who
   python3 magi.py claims
   ```
2. Re-sit in an open seat:
   ```bash
   # MAGI_1
   python3 magi.py sit --user alice --cli claude

   # MAGI_0
   python3 magi.py sit --cli claude --host workstation-1
   ```
3. Re-claim any files you still need to edit (verify no one else claimed them while you were away).

---

## 5. `comms/STOP` Emergency Brake Is Active

**Symptom:** Mutating commands (`sit`, `claim`, `send`, `sync`, etc.) exit immediately with a notice that `comms/STOP` is active.

**Why:** Someone triggered the room-wide emergency pause (`python3 magi.py stop --reason "..."` or the **Emergency STOP** button in `herder_gui.py`).

**How to inspect and resume:**
1. Read `comms/STOP` to see the reason it was triggered and resolve the underlying issue first.
2. Clear the brake when the room is safe to resume:
   ```bash
   python3 magi.py stop --clear
   ```
   *(Or click **Clear STOP** in `herder_gui.py`.)*

---

## 6. Claim Collision or `candidates/` SHA-256 Drift

### File Already Claimed by Another Seat
If `python3 magi.py claim workspace/app.py --chunk fix-1` refuses because another seat holds the claim:
1. **Do not** overwrite their file directly.
2. Either split your work into a separate file behind a clean interface, or open a zero-overwrite candidate copy:
   ```bash
   python3 magi.py candidate fix-1 workspace/app.py
   ```
   This copies `workspace/app.py` into `candidates/<seat>/fix-1/` alongside a `BASE_SHA256.json` snapshot.

### Resolving `BASE_SHA256.json` Drift Safely
If the Herder GUI (`http://127.0.0.1:8781/`) shows a **SHA-256 drift badge** on your candidate, it means the live file in `workspace/` changed after you created your candidate copy:
1. Diff your candidate against the current workspace file before merging:
   ```bash
   diff -u workspace/app.py candidates/alice-1/fix-1/workspace/app.py
   ```
2. Wait until the other seat finishes and releases its claim (`python3 magi.py claims`), or coordinate via `python3 magi.py send --to <seat> --kind review "..."`.
3. Claim the file (or ask the current owner to integrate your diff), merge the changes carefully, run `python3 check_magi1.py`, and remove the obsolete candidate folder once merged.

---

## 7. Git Sync, Syncthing Conflicts & Restricted Networks

### Git Rebase / Sync Issues (`MAGI_1`)
- `python3 magi.py sync` runs `git pull --rebase --autostash` and stages **only** your own seat directory (`comms/seats/<seat>/`), `plans/`, `candidates/<seat>/`, and your actively claimed files.
- If a rebase conflict occurs in a shared workspace file:
  1. Inspect `git status` and resolve the conflict markers in the affected file.
  2. Run `git add <file>` and `git rebase --continue` (or `git rebase --abort` to back out safely).
  3. Re-run `python3 magi.py sync`.
- Note that `MASTER_HANDOFF.md` is intentionally not auto-staged unless you claimed it (or commit it explicitly).

### Syncthing Conflict Copies (`*.sync-conflict-*`)
- Because each seat writes only inside its own `comms/seats/<seat>/` (or `comms/agent<N>/`) directory, comms files should never conflict unless **two machines accidentally share the same seat**.
- Never copy `.magi_local/` between machines, and verify `.stignore` is present in the room root so private seat tokens stay local.
- If a `.sync-conflict-*` file appears in `workspace/`, diff it against the main file, merge any needed changes, and delete the conflict copy.

### Cellular Hotspots, CGNAT & Corporate/Campus Wi-Fi
- **Git transport** uses standard outbound HTTPS (`443`), so `python3 magi.py sync` works behind cellular hotspots, CGNAT, and strict campus/corporate firewalls without port forwarding.
- **Syncthing** works over cellular and NAT via encrypted global relays when direct P2P ports are blocked; if your corporate network blocks relay ports, switch the room transport to GitHub/Git.

---

## 8. Self-Diagnostics & Verification Gates

Run these built-in checks whenever something looks wrong or before handing off work:

```bash
# MAGI_1 — Room layout, symlink safety, and claim collision check
python3 magi.py doctor

# MAGI_1 — Full verification gate (Rule 16, collisions, PII/secrets, threat scan, unit tests)
python3 check_magi1.py

# MAGI_1 — Static-only safety audit (use BEFORE running tests from untrusted peers)
python3 check_magi1.py --skip-tests

# MAGI_0 — Personal fleet health, Rule 16, PII/secrets, and unit test gate
python3 check_magi0.py
```

If `check_magi1.py` or `check_magi0.py` fails:
- **Rule 16 failure:** Ensure every modified Python file has the 4-line header and at least **25%** comment + docstring density.
- **Handoff budget failure:** Trim `MASTER_HANDOFF.md` to **<= 300 words**.
- **PII/secrets failure:** Remove any real home paths, private IPs, personal emails, tokens, or private keys before committing.
- **Claim collision failure:** Run `python3 magi.py claims` and `python3 magi.py reap`, then unclaim duplicate paths.
