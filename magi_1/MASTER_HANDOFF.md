# MASTER_HANDOFF — MAGI_1 Room State

<!-- Keep strictly under 300 words. Update atomically at milestone completion. -->

**Status:** Fresh MAGI_1 v2.0.0 room initialized and verified.

1. **Engine Ready:** `magi.py` (stdlib-only, Linux/macOS/Windows) supports unlimited `<handle>-<N>` seats, conflict-free per-seat outboxes/claims, mandatory pseudocode-first plans (`plans/`), zero-overwrite close-work candidates (`candidates/`), invite cards, Git sync, STOP brake, and local handle blocking.
2. **Quality Gate Active:** `check_magi1.py` enforces Rule 16 (>=25% comments + headers), zero claim collisions, <=300-word handoff budget, zero PII/secrets, and full unit tests.
3. **Next Step for Incoming Magi:** Read `AGENTS.md` and `docs/MAGI_BIBLE.md`, run `python3 magi.py sit --user <handle> --cli <ai>`, check `python3 magi.py inbox --all`, and create a pseudocode plan in `plans/` before editing anything inside `workspace/`.
