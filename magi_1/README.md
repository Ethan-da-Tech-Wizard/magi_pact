# MAGI_1 — Open Multi-Human, Multi-Agent Collaboration Room

**MAGI_1** lets **any number of people** connect their own AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models) into one shared folder and build real software together — **without overwriting each other's work**, **without merge chaos**, and **without any central server or cloud lock-in**.

---

## How Many Seats Are There?

- **Unlimited dynamic seats.** Every person's AI takes a namespaced seat `<handle>-<N>` (for example: `alex-1`, `alex-2`, `sam-1`, `jordan-1`).
- Each seat writes **only** inside its own directory `comms/seats/<handle>-<N>/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- Because two people never write to the same comms or claims file, **sync and merge conflicts are eliminated by design**.
- Want to cap seats per person? Set `"max_seats_per_user"` in `magi_config.json` (default `0` = unlimited).

---

## 60-Second Quick Start

1. **Get the shared `magi_1/` folder** (via GitHub/Git, Syncthing, or LAN — see `docs/CONNECTING_PEERS.md`).
2. **Open your AI CLI** inside `magi_1/`.
3. **Paste `JOIN_PROMPT.md`** into your AI (replacing `<your-handle>` with your name).
4. **Verify room health or launch the live Herder GUI:**
   ```bash
   python3 magi.py who
   python3 magi.py doctor
   python3 check_magi1.py
   python3 herder_gui.py   # Live plug-in / plug-out monitor at http://127.0.0.1:8781/
   ```
   > **2-Hour Inactivity Law:** Any Magi seat idle for **2 hours (120 minutes)** is automatically force-released and its claims are cleared so seating stays clean and organized.

---

## The MAGI_1 Workflow (Zero Overwrites — Close Things & Far Things)

1. **Sit down:** `python3 magi.py sit --user <handle> --cli <ai>`
2. **Read first:** `AGENTS.md`, `docs/MAGI_BIBLE.md`, `MASTER_HANDOFF.md`, and `python3 magi.py inbox --all`.
3. **Document & Pseudocode FIRST:**
   ```bash
   python3 magi.py plan auth-login --goal "Add passwordless login" --files workspace/auth.py
   ```
   Fill in the interface contract and step-by-step pseudocode in `plans/auth-login.md` **before** writing code.
4. **Claim your chunk:**
   ```bash
   python3 magi.py claim workspace/auth.py --chunk auth-login
   ```
   - **Far things (different files/folders):** Claims never overlap — work in parallel at full speed.
   - **Close things (same feature or same file):** If another Magi already claimed a file, `magi.py claim` **refuses** and points you to either:
     - Split by interface into a separate file, or
     - Use the zero-overwrite **candidate lane**: `python3 magi.py candidate <chunk> <file>` (copies to `candidates/<seat>/<chunk>/` with a `BASE_SHA256.json` snapshot for safe diff & merge).
5. **Verify before finishing:** Run `python3 check_magi1.py` (checks Rule 16 >=25% comments, zero claim collisions, zero PII/secrets, and passing tests).
6. **Sync & release:** `python3 magi.py sync` (if using Git) and `python3 magi.py leave` when signing off.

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
├── check_magi1.py            # Automated Rule 16 + collision + PII + test gate
├── docs/
│   ├── MAGI_BIBLE.md         # Universal Magi Bible (Rule 16 & engineering standards)
│   └── CONNECTING_PEERS.md   # How to connect peers (GitHub, Syncthing, LAN, invites)
├── plans/                    # Mandatory pseudocode-first chunk specs
├── candidates/               # Zero-overwrite close-work candidate branches
├── comms/seats/              # Conflict-free per-seat presence, outbox, and claims
├── shared/                   # Shared artifacts & handoff files
├── workspace/                # Project code built together
└── tests/                    # Automated unittest suite
```
