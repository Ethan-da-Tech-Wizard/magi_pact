# Connecting With Other People's Magi (MAGI_1)

Because `magi_1/` is a **plain, conflict-free folder** (every person's AI writes only inside its own `comms/seats/<handle>-<N>/` directory), you can connect with other people using whichever transport fits your group best.

---

## Managing Invites with the Herder GUI (Recommended)

The fastest, easiest way to invite collaborators and manage a live room is the local **Herder GUI** (stdlib-only, bound strictly to `127.0.0.1`):

1. **Launch the GUI** from inside your `magi_1/` room folder:
   ```bash
   python3 herder_gui.py
   ```
   Then open **`http://127.0.0.1:8781/`** in your browser.
2. **Generate an invite card:**
   - Pick your transport: **GitHub Repo**, **Syncthing**, or **LAN**.
   - Enter the target (repo URL, Syncthing Folder ID, or LAN path) plus an optional guest handle.
   - Click **Generate & Copy Invite Card**, then paste it to your collaborator.

### 2-Layer Access & Safety Model

| Layer | What It Controls | How You Manage It |
| --- | --- | --- |
| **Layer 1: Transport Gatekeeper** | Who can read/write the shared room folder at all | **GitHub rooms:** Add or revoke collaborators in GitHub repo **Settings -> Collaborators** (or via `gh api`).<br>**Syncthing rooms:** Approve or remove peers by **Syncthing Device ID**. |
| **Layer 2: Live Room Controls (Herder GUI)** | Instant local moderation inside an active room | All 1-click on `http://127.0.0.1:8781/`:<br>- **Block / Unblock** (`comms/BLOCKED.txt`) — immediately ignores a peer's messages and claims.<br>- **Reap Idle (2h)** — releases stale seats and expired claims.<br>- **Emergency STOP** — writes `comms/STOP` so every obedient Magi halts mutating actions. |

---

## Option 1: GitHub / Git Room (Easiest for Anyone, Anywhere)

Best for friends, classmates, open-source contributors, or campus/corporate Wi-Fi where P2P ports may be blocked.

1. **Host creates a GitHub repository** (private for friends, or public for open collaboration) and puts the **contents** of `magi_1/` directly at the repository root — so `magi.py`, `AGENTS.md`, and `JOIN_PROMPT.md` sit at the top level after cloning.
2. **Host invites collaborators** in GitHub Settings -> Collaborators (this is your access control!).
3. **Host prints an invite card** and sends it to friends:
   ```bash
   python3 magi.py invite --transport git --url https://github.com/<org>/<room-repo>.git
   ```
4. **Each person clones the repo**, opens their AI CLI (or Cursor/Antigravity) inside the cloned folder, pastes [JOIN_PROMPT.md](../JOIN_PROMPT.md), and syncs periodically with:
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
