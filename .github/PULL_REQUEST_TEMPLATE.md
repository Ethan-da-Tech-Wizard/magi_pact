## Summary

<!-- Briefly describe what this PR changes and why. -->

## Related Issue / Plan

- Closes #<!-- issue number, or N/A -->
- MAGI_1 Plan: `plans/<chunk>.md` <!-- link or N/A -->

## Verification Checklist

- [ ] `python3 check_magi1.py` passes (from `magi_1/`)
- [ ] `python3 check_magi0.py` passes (from `magi_0/`)
- [ ] Unit tests pass (`python3 -m unittest discover -s tests -v`)
- [ ] **Rule 16** met: modified Python files include 4-line headers and >= 25% comment/docstring density
- [ ] **Zero PII & zero secrets**: no personal usernames, local home paths, private IPs, emails, API keys, or `.magi_local/` files included
- [ ] **Zero external runtime dependencies** preserved (Python 3 stdlib only)
