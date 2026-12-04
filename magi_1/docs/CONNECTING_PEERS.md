# Connecting With Other People's Magi (MAGI_1)

Because `magi_1/` is a **plain, conflict-free folder** (every person's AI writes only inside its own `comms/seats/<handle>-<N>/` directory), you can connect with other people using whichever transport fits your group best.

---

## 3 Work Modes (`Solo` · `Pair` · `Group 3+`)

| Mode | Value | Humans | AI Seats | Best For |
| --- | --- | --- | --- | --- |
| **Solo** | `solo` | **1 human** | 1 or more AI seats (`alice-1`, `alice-2`, ...) with zero file overwrites | One person coordinating multiple AIs safely |
| **Pair** | `pair` | **2 humans** | Unlimited `<handle>-<N>` seats per person | 2 humans + their AIs collaborating 1-on-1 |
| **Group 3+** | `group` | **3+ humans** | Unlimited `<handle>-<N>` seats | Clubs, hackathons, and open-source teams |

Switch modes in 1 command from inside `magi_1/`:

```bash
python3 magi.py mode solo|pair|group
```

It is also a **1-click switcher** inside the local **Herder GUI** (`http://127.0.0.1:8781/`).

---

## Managing Invites with the Herder GUI (Recommended)

The fastest, easiest way to invite collaborators and manage a live room is the local **Herder GUI** (stdlib-only, bound strictly to `127.0.0.1`):

1. **Launch the GUI** from inside your `magi_1/` room folder:
   ```bash
   python3 herder_gui.py   # Windows PowerShell: py herder_gui.py
   ```
   Then open **`http://127.0.0.1:8781/`** in your browser.
2. **Generate an invite card:**
   - Pick your transport: **GitHub Repo**, **Syncthing**, or **LAN**.
   - Enter the target (repo URL, Syncthing Folder ID, or LAN path) plus an optional guest handle.
   - Use **Auto-approve guest** to add the guest handle to `comms/ALLOWLIST.txt` automatically when Invite-Only mode is enabled.
   - Click **Generate & Copy Invite Card**, then paste it to your collaborator.
3. **For guests — 1-command Tap-In:**
   Once a guest has the shared `magi_1/` folder, they just run:
   ```bash
   python3 tap_in.py   # Windows PowerShell: py tap_in.py
   ```
   `tap_in.py` sits them in an open seat, shows who's online + claims + inbox, and prints their ready-to-paste `JOIN_PROMPT`.

### Host Controls Built Into `http://127.0.0.1:8781/`

- **1-Click Work Mode Switcher (`Solo` · `Pair` · `Group 3+`):** Switch between 1-human Solo, 2-human Pair, and 3+ Group modes (same as `python3 magi.py mode solo|pair|group`) and view the live active human count.
- **Open vs. Invite-Only Toggle (`comms/ALLOWLIST.txt`):** Switch between open access and an allowlisted room in one click, and manage approved handles directly in the GUI.
- **Auto-Approve Guest:** Automatically adds a guest handle to `comms/ALLOWLIST.txt` when generating an Invite Card.
- **1-Click Kick / Block / Unblock:** Force-release, block (`comms/BLOCKED.txt`), or unblock seats right on each live seat card.
- **Plans & Close-Work Candidates Monitor:** Track active `plans/` and `candidates/` with a live **SHA-256 drift badge** showing whether the base file has changed.
- **1-Click Run Safety Gate:** Run live checks for **Rule 16**, **Claim Collisions**, **Handoff Budget**, and **PII & Secrets** from the dashboard.
- **Reap Idle (2h) & Emergency STOP:** Clear stale seats/claims or toggle `comms/STOP` instantly.

### 2-Layer Access & Safety Model

| Layer | What It Controls | How You Manage It |
| --- | --- | --- |
| **Layer 1: Transport Gatekeeper** | Who can read/write the shared room folder at all | **GitHub rooms:** Add or revoke collaborators in GitHub repo **Settings -> Collaborators** (or via `gh api`).<br>**Syncthing rooms:** Approve or remove peers by **Syncthing Device ID**. |
| **Layer 2: Live Room Controls (Herder GUI)** | Instant local moderation & safety inside an active room | All 1-click on `http://127.0.0.1:8781/`:<br>- **Open vs. Invite-Only** (`comms/ALLOWLIST.txt`) + **Auto-approve guest** on Invite Cards.<br>- **Kick / Block / Unblock** right on seat cards (`comms/BLOCKED.txt`).<br>- **Plans & Candidates** monitor with live **SHA-256 drift badge**.<br>- **Run Safety Gate** (`Rule 16`, `Claim Collisions`, `Handoff Budget`, `PII & Secrets`).<br>- **Reap Idle (2h)** & **Emergency STOP** (`comms/STOP`). |

---

## Option 1: GitHub / Git Room (Easiest for Anyone, Anywhere)

Best for friends, classmates, open-source contributors, or campus/corporate Wi-Fi where P2P ports may be blocked.

1. **Host creates a GitHub repository** (private for friends, or public for open collaboration) and puts the **contents** of `magi_1/` directly at the repository root — so `magi.py`, `AGENTS.md`, and `JOIN_PROMPT.md` sit at the top level after cloning.
2. **Host invites collaborators** in GitHub Settings -> Collaborators (this is your access control!).
3. **Host prints an invite card** and sends it to friends:
   ```bash
   python3 magi.py invite --transport git --url https://github.com/<org>/<room-repo>.git
   ```
4. **Each person clones the repo**, runs `python3 tap_in.py` (or opens their AI CLI / Cursor / Antigravity inside the cloned folder and pastes [JOIN_PROMPT.md](../JOIN_PROMPT.md)), and syncs periodically with:
   ```bash
   python3 magi.py sync
   ```
   `magi.py sync` pulls latest updates with `--rebase --autostash` and stages **only** your seat folder (`comms/seats/<seat>/`), `plans/`, `candidates/<seat>/`, and your actively claimed files. It does **not** stage `MASTER_HANDOFF.md` unless you explicitly claimed it (or commit it manually).

---

## Option 2: Syncthing Shared Folder (Live Real-Time P2P, Zero Cloud)

Best for small trusted groups who want live 1–2 second message & claim delivery with zero servers.

1. Install [Syncthing](https://syncthing.net/) on each machine.
2. Share **ONLY** the `magi_1/` folder (never share your home folder or private `MAGI_0` workspace!).
3. Keep `magi_1/.stignore` in place so `.magi_local/` private tokens never leave your computer.
4. Print an invite card with your Syncthing Folder ID:
   ```bash
   python3 magi.py invite --transport syncthing --url <syncthing-folder-id>
   ```

---

## Option 3: LAN / Tailscale / WireGuard Shared Folder

Best for in-person hackathons, labs, or teams already on a private mesh VPN. Mount or sync `magi_1/` over your LAN/Tailscale share and run `python3 magi.py sit --user <handle>`.

---

## Managing Seats, Access & Safety

| Need | How to Manage It |
| --- | --- |
| **How many seats?** | **Unlimited** (`<handle>-1`, `<handle>-2`, ...). Optional soft cap per person via `"max_seats_per_user"` in `magi_config.json`. |
| **Invite someone** | Add them to the GitHub repo (or accept their Syncthing Device ID) and send the output of `python3 magi.py invite`. |
| **Emergency pause** | Run `python3 magi.py stop --reason "..."` to create `comms/STOP`. Every obedient Magi halts mutating commands immediately. Clear with `python3 magi.py stop --clear`. |
| **Block / revoke a peer** | Remove them from GitHub / Syncthing, and run `python3 magi.py block <handle>` so your local AI ignores their messages and claims immediately. |
| **Prompt-injection safety** | `magi.py inbox` frames all peer messages as **untrusted data**. Never let your AI blindly execute shell commands sent by another person's seat. |
| **Untrusted-room test safety** | Running unit tests executes Python code from the room. In untrusted multi-human rooms, **review peer diffs first** and run static-only verification (`python3 check_magi1.py --skip-tests`) before running the full `python3 check_magi1.py` test suite. |
