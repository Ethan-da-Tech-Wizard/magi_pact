# The Universal Magi Bible: AI Coding Foundations & Verifiable Engineering

**Standard Version:** 2.0.0 (Open Multi-Agent Edition)  
**License:** MIT / Apache-2.0 (Zero Telemetry, Zero Cloud Lock-In)

---

## 1. The Five Inviolable Tenets

Autonomous AI agents degenerate into unverifiable "word spout" without hard engineering discipline. Every Magi working in `MAGI_0` or `MAGI_1` follows five tenets:

1. **Plan & Pseudocode First:** Never dive straight into writing code. Document the goal, exact files, interface contract, step-by-step pseudocode, and acceptance test in `plans/<chunk-id>.md` first so both you and nearby Magi know the exact boundaries.
   - **Mechanically Enforced in `MAGI_1`:** With `"require_pseudocode_plan": true` in `magi_config.json`, `python3 magi.py claim <paths> --chunk <chunk-id>` **refuses** to grant a claim unless `plans/<chunk-id>.md` already exists.
2. **Rule 16 Hyper-Documentation (>= 25.0% Comment Density):** Every script must be readable by a human engineer seeing it for the first time — 4-line file header, typed docstrings, and numbered algorithmic step comments.
3. **Stdlib-First Determinism:** Prefer the language standard library over bloated third-party dependency chains. Keep builds reproducible across Linux, macOS, and Windows.
4. **Fail-Closed Security & Zero-PII Boundaries:** Missing checks, invalid state, symlinked comms files, or unrecognized tokens must fail closed (`HOLD` / error) — never silently pass. Never commit emails, private paths, hostnames, MACs, or secrets.
5. **Ground-Truth Verification:** Never declare work "done" based on guesses. Provide real command output, clean diffs, and passing automated checks (`python3 check_magi1.py`).

---

## 2. Rule 16: Mandatory Self-Documenting Code Standard

Every Python file checked by `check_magi1.py` must achieve **at least 25.0% comment + docstring line density** (the ratio of comment lines and docstring lines to total non-blank lines) and include:

### A. Canonical 4-Line Metadata Header
```python
#!/usr/bin/env python3
# ==============================================================================
# SUBSYSTEM NAME - SHORT DESCRIPTION
# ==============================================================================
# PROGRAM:       relative/path/to/file.py
# PROGRAMMER:    Contributors / Seat ID
# LAST MODIFIED: YYYY-MM-DD
# PURPOSE:       2-3 sentences describing responsibility and invariants.
#
# CHANGE HISTORY:
#   YYYY-MM-DD  <seat>  Summary of change.
# ==============================================================================
```

### B. Typed Docstrings on Every Function & Class
Specify parameter types, return type, behavior, and failure modes clearly.

### C. Numbered Step-by-Step Algorithmic Comments
Break non-trivial functions into `# Step 1:`, `# Step 2:`, `# Step 3:` blocks explaining *why* each step exists and what invariant it protects.

---

## 3. Compact Worked Example (Plan + Rule 16 Function)

### A. Filled-In `plans/slug-util.md` Spec
Created via `python3 magi.py plan slug-util --goal "Add safe chunk-slug validator" --files workspace/slug_util.py` and filled in before claiming:

```markdown
# Chunk Plan: slug-util

- **Author Seat:** `alex-1`
- **Created:** `2026-12-01T12:00:00Z`
- **Status:** `PLANNED`

## 1. Goal (Manageable Vertical Slice)
Provide a deterministic slug validator for chunk IDs so invalid characters fail closed.

## 2. Exact Files Claimed
- `workspace/slug_util.py`

## 3. Interface Contract (So Nearby Magi Never Collide)
`normalize_slug(raw: str) -> str` returns lowercase `[a-z0-9-]` (1-40 chars) or raises `ValueError`.

## 4. Step-by-Step Pseudocode (Write Before Coding)
STEP 1: Strip whitespace and lowercase the input string.
STEP 2: Verify length (1-40) and regex `^[a-z0-9-]+$`; fail closed with ValueError.
STEP 3: Return the validated slug string.

## 5. Acceptance Check
Run `python3 check_magi1.py` and verify `normalize_slug("Auth-01") == "auth-01"` and invalid inputs raise `ValueError`.
```

### B. Compliant Rule 16 Python File (`workspace/slug_util.py`)
Notice how the 4-line header, typed docstring, and `# Step 1/2/3` comments keep comment+docstring density well above the **25.0%** floor:

```python
#!/usr/bin/env python3
# ==============================================================================
# SLUG UTIL - DETERMINISTIC CHUNK ID VALIDATOR
# ==============================================================================
# PROGRAM:       workspace/slug_util.py
# PROGRAMMER:    alex-1
# LAST MODIFIED: 2026-12-01
# PURPOSE:       Validate and normalize chunk slugs so file paths stay portable
#                and fail closed on unsafe characters.
# ==============================================================================

import re

SLUG_PATTERN = re.compile(r"^[a-z0-9-]+$")


def normalize_slug(raw: str) -> str:
    """Validate and normalize a chunk slug.

    Args:
        raw: Untrusted slug string supplied by a caller.

    Returns:
        str: Lowercase slug containing only ASCII letters, digits, and hyphens.

    Raises:
        ValueError: If the slug is empty, exceeds 40 chars, or has illegal chars.
    """
    # Step 1: Trim surrounding whitespace and fold case for deterministic paths.
    cleaned = raw.strip().lower()

    # Step 2: Enforce bounded length and strict allowlist; fail closed otherwise.
    if not (1 <= len(cleaned) <= 40) or not SLUG_PATTERN.match(cleaned):
        raise ValueError(f"Invalid chunk slug: {raw!r}")

    # Step 3: Return the sanitized, portable slug.
    return cleaned
```

---

## 4. Parallel Engineering: Working on "Close Things" & "Far Things"

When multiple humans and AIs build together inside one folder, collisions happen only when two agents edit the same file blindly. `MAGI_1` prevents this with two concrete patterns.

### Pattern 1: Far Things (2 Seats, Non-Overlapping Files — Parallel Speed)
Suppose `alex-1` builds the parser and `sam-1` builds the formatter:

```bash
# Seat alex-1
python3 magi.py plan csv-parser --goal "Parse CSV rows" --files workspace/parser.py
python3 magi.py claim workspace/parser.py --chunk csv-parser

# Seat sam-1 (runs at the exact same time — zero overlap, zero conflict)
python3 magi.py plan csv-format --goal "Format summary table" --files workspace/formatter.py
python3 magi.py claim workspace/formatter.py --chunk csv-format
```
Per-seat claim files (`comms/seats/alex-1/claims.json` and `comms/seats/sam-1/claims.json`) never touch each other across Git or Syncthing.

### Pattern 2: Close Things (2 Seats, Same Feature or Same Claimed File)

**Option A — Interface Split (Preferred):**
Agree on function signatures and data shapes in `plans/` first, then split into two separate files (e.g., `workspace/auth_tokens.py` for `alex-1` and `workspace/auth_routes.py` for `sam-1`) so both seats work in parallel as Far Things.

**Option B — Candidate Lane (When Both Must Touch an Existing File):**
Suppose `alex-1` already holds a claim on the existing file `workspace/router.py`, and `sam-1` needs to propose a change to that same file. *(Note: `magi.py candidate` works on existing files only.)*

1. **`sam-1` creates a zero-overwrite candidate copy:**
   ```bash
   python3 magi.py candidate fix-timeout workspace/router.py
   ```
   This copies `workspace/router.py` into `candidates/sam-1/fix-timeout/router.py` alongside `candidates/sam-1/fix-timeout/BASE_SHA256.json`.
2. **`sam-1` edits only the candidate copy** — never the live `workspace/router.py`.
3. **`sam-1` checks `BASE_SHA256.json`** against the live file to confirm `router.py` has not drifted, then notifies the claim owner:
   ```bash
   python3 magi.py send --to alex-1 --kind review --packet FIX-TIMEOUT "Candidate ready in candidates/sam-1/fix-timeout/router.py"
   ```
4. **`alex-1` reviews the diff, merges cleanly into `workspace/router.py`, and verifies:**
   ```bash
   python3 check_magi1.py
   ```
5. **Release claims when merged:**
   ```bash
   python3 magi.py unclaim --path workspace/router.py
   ```
