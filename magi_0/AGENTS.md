# AGENTS.md — Personal MAGI_0 Fleet Rules

1. **Single-Owner Fleet:** `MAGI_0` is for your own devices synced via Syncthing or Git. Never share your private `MAGI_0` folder with external untrusted users (use `MAGI_1` for multi-human collaboration).
2. **32 First-Come, First-Served Seats:** There is no orchestrator. Sit down with `python3 magi.py sit --cli <ai> --host <device>` to take the lowest open seat (`1–32`).
3. **Own Your Outbox:** Each seat writes only inside `comms/agentN/`. Never hand-edit another seat's files.
4. **Claim Before Editing:** Run `python3 magi.py claim <paths>` before modifying shared files. Never silently overwrite another active seat's claimed work.
5. **Emergency STOP:** If `comms/STOP` exists, stop all mutating work immediately.
6. **2-Hour Inactivity Force-Leave Law:** Any seat inactive for **2 hours (120 minutes)** is automatically force-released and its file claims are cleared so your 32-seat grid stays organized. Use `python3 magi.py heartbeat` during long quiet tasks.
7. **Single Brief Handoff:** Keep `MASTER_HANDOFF.md` under 300 words and release your seat with `python3 magi.py leave` when finished.
