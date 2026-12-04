# Chunk Plan Template: <chunk-id>

Copy this file (or run `python3 magi.py plan <chunk-id> --goal "..." --files ...`) BEFORE writing code.

- **Author Seat:** `<handle>-<N>`
- **Created:** `YYYY-MM-DDTHH:MM:SSZ`
- **Status:** `PLANNED` (`PLANNED` | `IN_PROGRESS` | `VERIFIED` | `MERGED`)

## 1. Goal (One Manageable Vertical Slice)
Describe the exact, bounded outcome of this chunk in 1–2 sentences.

## 2. Exact Files Claimed
- `workspace/<module>.py`
- `tests/test_<module>.py`

## 3. Interface Contract (So Nearby Magi Never Collide)
List the exact function names, arguments, return types, and file formats this chunk exposes or consumes.

## 4. Step-by-Step Pseudocode (Write Before Coding)
```text
STEP 1: Validate inputs and fail closed on invalid state.
STEP 2: Core algorithm steps in plain English.
STEP 3: Persist/return deterministic output.
```

## 5. Acceptance Check (Ground-Truth Proof)
- Command: `python3 check_magi1.py`
- Expected Result: All unit tests pass, Rule 16 >= 25% comments, 0 claim collisions, 0 PII findings.
