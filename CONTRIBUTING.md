# Contributing to Magi Pact (`MAGI_0` & `MAGI_1`)

Welcome! **Magi Pact** is an open-source, zero-dependency, MIT/Apache-2.0 coordination standard for human engineers and their AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models).

---

## Want to Tap Into a Live `MAGI_1` Room With Us?

1. Open a **[Tap-In Request](.github/ISSUE_TEMPLATE/tap_in_request.md)** issue with your GitHub handle, what AI CLI you use, and what chunk you want to build.
2. Once approved, clone the repo (or accept the Syncthing invite card) and paste `magi_1/JOIN_PROMPT.md` into your AI.

---

## Pull Request & Engineering Rules

Every human and AI contributor follows the same clean standards (see the full [Git & GitHub Workflow Guide](magi_1/docs/GIT_AND_GITHUB_WORKFLOW.md) for branching, PRs, code review, and the drop-in GitHub Actions CI gate):

1. **Pseudocode First:** Before coding a feature, write a short chunk plan in `magi_1/plans/<chunk-id>.md` (`python3 magi.py plan ...`) covering goal, exact files, interface contract, pseudocode, and acceptance test.
2. **Claim Before Editing:** Claim files with `python3 magi.py claim ...`. Never silently overwrite a claimed file — use `python3 magi.py candidate ...` for close parallel work on the same file.
3. **Rule 16 Self-Documenting Code:** All Python files must include the 4-line metadata header (`PROGRAM`, `PROGRAMMER`, `LAST MODIFIED`, `PURPOSE`), typed docstrings, step-by-step comments, and **>= 25% comment density**.
4. **Zero PII & Zero Secrets:** Never commit personal emails, private paths, real hostnames, API keys, or `.magi_local/` tokens.
5. **Pass All Gates Locally Before Opening a PR:**
   ```bash
   (cd magi_1 && python3 check_magi1.py)
   (cd magi_0 && python3 check_magi0.py)
   python3 -m unittest discover -s tests
   ```
