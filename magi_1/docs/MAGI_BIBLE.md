# The Universal Magi Bible: AI Coding Foundations & Verifiable Engineering

**Standard Version:** 2.0.0 (Open Multi-Agent Edition)  
**License:** MIT / Apache-2.0 (Zero Telemetry, Zero Cloud Lock-In)

---

## 1. The Five Inviolable Tenets

Autonomous AI agents degenerate into unverifiable "word spout" without hard engineering discipline. Every Magi working in `MAGI_0` or `MAGI_1` follows five tenets:

1. **Plan & Pseudocode First:** Never dive straight into writing code. Document the goal, exact files, interface contract, step-by-step pseudocode, and acceptance test in `plans/<chunk-id>.md` first so both you and nearby Magi know the exact boundaries.
2. **Rule 16 Hyper-Documentation (>= 25% Comment Density):** Every script must be readable by a human engineer seeing it for the first time — 4-line file header, typed docstrings, and numbered algorithmic step comments.
3. **Stdlib-First Determinism:** Prefer the language standard library over bloated third-party dependency chains. Keep builds reproducible across Linux, macOS, and Windows.
4. **Fail-Closed Security & Zero-PII Boundaries:** Missing checks, invalid state, symlinked comms files, or unrecognized tokens must fail closed (`HOLD` / error) — never silently pass. Never commit emails, private paths, hostnames, MACs, or secrets.
5. **Ground-Truth Verification:** Never declare work "done" based on guesses. Provide real command output, clean diffs, and passing automated checks (`python3 check_magi1.py`).

---

## 2. Rule 16: Mandatory Self-Documenting Code Standard

Every Python file must achieve **at least 25.0% comment/docstring density** and include:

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

## 3. Parallel Engineering: Working on "Close Things" & "Far Things"

When multiple humans and AIs build together inside one folder, collisions happen only when two agents edit the same file blindly. MAGI_1 prevents this with three rules:

1. **Manageable Vertical Slices (Chunks):** Break work into small, finishable chunks (1 feature, 1 module, 1 bug fix) with one clear acceptance check.
2. **Far Things (Different Modules/Files):** Claim your exact files (`python3 magi.py claim <paths> --chunk <id>`) and build in parallel. Per-seat claim files (`comms/seats/<seat>/claims.json`) never conflict across Git or Syncthing.
3. **Close Things (Same Module or Same Claimed File):**
   - **Prefer Interface Split:** Agree on function signatures and data shapes in `plans/`, then split into separate files (e.g., `parser.py` vs `renderer.py`).
   - **Use the Candidate Lane When Touching the Same File:** Run `python3 magi.py candidate <chunk> <file>` to copy the file + its `BASE_SHA256.json` into `candidates/<seat>/<chunk>/`. Edit freely without touching the live file, then diff, review, test, and merge cleanly with the claim owner.
