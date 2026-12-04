# MAGI_0 — Personal Multi-Device AI Fleet (32 Seats, Zero PII)

[← Back to Magi Pact Overview](../README.md) · [Architecture](../docs/ARCHITECTURE.md) · [Troubleshooting](../docs/TROUBLESHOOTING.md)

**MAGI_0** is the clean, PII-scrubbed edition of the single-owner multi-device AI fleet bus. Use it across **your own computers** (desktop, laptop, Linux/macOS/Windows) synced with Syncthing or Git.

- **Seats:** **32 seats (`1–32`)**, strictly first-come, first-served — **no orchestrator or boss seat**.
- **Conflict-Free Comms:** Seat `N` writes strictly to `comms/agentN/` (`presence.json`, `outbox.jsonl`, `claims.json`, `cursor.json`).
- **Private Local Tokens:** Stored in `.magi_local/` (excluded by `.gitignore` and `.stignore`).
- **Zero Dependencies:** Pure Python 3 standard library. *(Windows PowerShell: use `py` or `python` in place of `python3`.)*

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

# 6. Watch all 32 seats live in the Herder GUI (http://127.0.0.1:8780/)
python3 herder_gui.py

# 7. Release your seat when finished
python3 magi.py leave
```

---

## Operations, Safety & Verification

| Task | Command | Notes |
| --- | --- | --- |
| **Stay active (2-hour policy)** | `python3 magi.py heartbeat` | Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its claims are cleared. Run `heartbeat` during long quiet tasks. |
| **Reap expired seats** | `python3 magi.py reap` | Force-release any seats inactive for >= 2 hours on demand. |
| **Emergency STOP brake** | `python3 magi.py stop --reason "..."` | Creates `comms/STOP` and halts mutating commands across your fleet immediately. |
| **Clear STOP brake** | `python3 magi.py stop --clear` | Removes `comms/STOP` so normal fleet operations can resume. |
| **Run health & safety gate** | `python3 check_magi0.py` | Verifies fleet layout, zero claim collisions, zero PII/secrets, and health invariants. |
| **Run unit tests** | `python3 -m unittest discover -s tests -v` | Runs the local `MAGI_0` test suite using Python's stdlib `unittest`. |

---

Want to collaborate with **other people and their AIs** (unlimited seats, untrusted-peer safety, pseudocode-first plans, close-work candidate lanes)? Grab the **[`magi_1/`](../magi_1/README.md)** kit instead — or see [Architecture](../docs/ARCHITECTURE.md) and [Troubleshooting](../docs/TROUBLESHOOTING.md) for deeper guides.
