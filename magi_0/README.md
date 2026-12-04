# MAGI_0 — Personal Multi-Device AI Fleet (32 Seats, Zero PII)

**MAGI_0** is the clean, PII-scrubbed edition of the single-owner multi-device AI fleet bus. Use it across **your own computers** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git.

- **Seats:** **32 seats (`1–32`)**, strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms:** Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **Private Local Tokens:** Stored in `.magi_local/` (excluded by `.gitignore` and `.stignore`).
- **Zero Dependencies:** Pure Python 3 standard library.

---

## Quick Start

```bash
# 1. Take the lowest open seat (1-32)
python3 magi.py sit --cli claude --host workstation-1

# 2. Check who is seated across your devices
python3 magi.py who

# 3. Claim a file before editing
python3 magi.py claim src/app.py

# 4. Send a message to another seat or 'all'
python3 magi.py send --to all --kind result --packet BUILD-01 "Tests passing."

# 5. Read your inbox
python3 magi.py inbox --all

# 6. Watch all 32 seats live in the Herder GUI (127.0.0.1:8780)
python3 herder_gui.py

# 7. Release your seat when finished (2-hour inactivity auto-releases automatically)
python3 magi.py leave
```

Want to collaborate with **other people and their AIs** (unlimited seats, untrusted-peer safety, pseudocode-first plans, close-work candidate lanes)? Use **`../magi_1/`** instead!
