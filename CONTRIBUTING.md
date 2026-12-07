# Contributing to Magi Pact (`MAGI_0` & `MAGI_1`)

Thank you for spending your time and curiosity here. Whether you are fixing a small typo, improving documentation, adding a test, or building a new feature, your contribution is genuinely appreciated.

**Magi Pact** is an open-source, zero-dependency, MIT/Apache-2.0 coordination standard for human engineers and their AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, Antigravity, or local models). First-time contributors are very welcome — if anything is unclear or you want a second pair of eyes on an idea before writing code, please open an issue or leave a comment and ask.

---

## Where to Start

- **Pick a starter ticket:** Browse open [**`good first issue` tickets**](https://github.com/Ethan-da-Tech-Wizard/magi_pact/labels/good%20first%20issue) for small, self-contained tasks. Comment on an issue if you would like to claim it or have questions.
- **Understand the design:** Read [**DDD for Multi-Agent Workflows**](docs/DDD_FOR_MULTI_AGENT_WORKFLOWS.md) to see how bounded contexts, contracts, and coordination patterns fit together in Magi Pact.
- **Community standards:** All contributors follow our [Code of Conduct](CODE_OF_CONDUCT.md) — treat everyone with kindness, patience, and respect.

---

## 3-Step Contributor Workflow (Git Worktree + Feature Branch)

We recommend using a **Git worktree** with a dedicated feature branch. It keeps your `main` checkout clean and lets you (or your coding agent) work in an isolated directory without stashing or losing context.

### 1. Create an isolated worktree and feature branch

From your cloned `magi_pact` repository (with `main` up to date):

```bash
git worktree add ../magi_pact-wt-<topic> -b feat/<topic>
cd ../magi_pact-wt-<topic>
```

*(For deeper patterns on multi-agent parallel worktrees, see [Git Worktrees with Magi](docs/GIT_WORKTREES_WITH_MAGI.md).)*

### 2. Make your change and run the 1-line verification command

Keep changes focused on a single topic, and run the test suite and `MAGI_1` verifier from the worktree root before committing:

```bash
python3 -m unittest discover -s tests && python3 magi_1/check_magi1.py
```

If your change also touches `magi_0/`, run `(cd magi_0 && python3 check_magi0.py)` as well.

### 3. Push your branch, open a Pull Request, and clean up

```bash
git push -u origin feat/<topic>
```

Open a pull request against `main` with a short summary of what changed and how you tested it. Once your PR is merged, remove the temporary worktree from your main repo directory:

```bash
git worktree remove ../magi_pact-wt-<topic>
```

---

## Pull Request & Engineering Rules

Every human and AI contributor follows the same clean standards (see the full [Git & GitHub Workflow Guide](magi_1/docs/GIT_AND_GITHUB_WORKFLOW.md) for branching, PRs, code review, and the GitHub Actions CI gate):

1. **Pseudocode First:** Before coding a non-trivial feature, write a short chunk plan in `magi_1/plans/<chunk-id>.md` (`python3 magi.py plan ...`) covering goal, exact files, interface contract, pseudocode, and acceptance test.
2. **Claim Before Editing:** When working in a shared room, claim files with `python3 magi.py claim ...`. Never silently overwrite a claimed file — use `python3 magi.py candidate ...` for parallel work on the same file.
3. **Rule 16 Self-Documenting Code:** Python files include the 4-line metadata header (`PROGRAM`, `PROGRAMMER`, `LAST MODIFIED`, `PURPOSE`), typed docstrings, step-by-step comments, and **>= 25% comment density**.
4. **Zero PII & Zero Secrets:** Never commit personal emails, private paths, real hostnames, API keys, or `.magi_local/` tokens.
5. **Zero External Dependencies:** Stick to the Python 3.9+ standard library so anyone can run Magi Pact without installing third-party packages.

---

## Want to Tap Into a Live `MAGI_1` Room With Us?

1. Open a **[Tap-In Request](.github/ISSUE_TEMPLATE/tap_in_request.md)** issue with your GitHub handle, what AI CLI you use, and what chunk you want to build.
2. Once approved, clone the repo (or accept the Syncthing invite card) and paste `magi_1/JOIN_PROMPT.md` into your AI.

Thank you again for helping make Magi Pact clearer, safer, and more welcoming for everyone.
