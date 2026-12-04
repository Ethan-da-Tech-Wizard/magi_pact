#!/usr/bin/env python3
# ==============================================================================
# MAGI_1 - GIT & GITHUB FLOW (BRANCH + PR-READY) UNIT TEST SUITE
# ==============================================================================
# PROGRAM:       magi_1/tests/test_github_flow.py
# PROGRAMMER:    Ethan-da-Tech-Wizard
# LAST MODIFIED: 2026-12-04
# PURPOSE:       Deterministic stdlib unittest suite verifying native MAGI_1
#                Git & GitHub Flow subcommands (`branch` and `pr-ready`) inside
#                an isolated temporary Git repository without ever touching the
#                outer repository. Covers Plan-Before-Branch enforcement, strict
#                chunk slug validation, per-seat branch creation, PR Markdown
#                body generation, issue linking, and --out path safety.
#
# CHANGE HISTORY:
#   2026-12-04  Ethan-da-Tech-Wizard  Initial Git & GitHub Flow test suite.
# ==============================================================================

"""Isolated unit tests for MAGI_1 `branch` and `pr-ready` subcommands."""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import List, Tuple

# Ensure magi_1 root is importable regardless of test runner working directory.
MAGI1_ROOT = Path(__file__).resolve().parent.parent
if str(MAGI1_ROOT) not in sys.path:
    sys.path.insert(0, str(MAGI1_ROOT))

import magi  # noqa: E402


class TestGitHubFlow(unittest.TestCase):
    """Isolated Git & GitHub Flow tests for `magi.py branch` and `pr-ready`."""

    def setUp(self) -> None:
        """Create an isolated temp directory with a fresh Git repository.

        Rebinds all module-level MAGI_1 path globals to the temporary directory
        so tests never mutate or read the outer workspace or Git repository.
        """
        # Step 1: Create a clean temporary directory for this test case.
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        # Step 2: Snapshot original magi.py path constants for tearDown().
        self._orig_paths = (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.ALLOWLIST_FILE,
            magi.CONFIG_FILE,
        )

        # Step 3: Point all magi.py path globals at the isolated temp repo.
        magi.ROOT_DIR = self.root
        magi.COMMS_DIR = self.root / "comms"
        magi.SEATS_DIR = magi.COMMS_DIR / "seats"
        magi.PLANS_DIR = self.root / "plans"
        magi.CANDIDATES_DIR = self.root / "candidates"
        magi.SHARED_DIR = self.root / "shared"
        magi.WORKSPACE_DIR = self.root / "workspace"
        magi.LOCAL_DIR = self.root / ".magi_local"
        magi.STOP_FILE = magi.COMMS_DIR / "STOP"
        magi.BLOCKED_FILE = magi.COMMS_DIR / "BLOCKED.txt"
        magi.ALLOWLIST_FILE = magi.COMMS_DIR / "ALLOWLIST.txt"
        magi.CONFIG_FILE = self.root / "magi_config.json"
        magi.ensure_layout()

        # Step 4: Initialize an isolated Git repository on 'main' with a base commit.
        self._git(["init"])
        self._git(["config", "user.name", "Magi Tester"])
        self._git(["config", "user.email", "tester@example.com"])
        self._git(["checkout", "-B", "main"])
        (self.root / "README.md").write_text("# Isolated Test Repo\n", encoding="utf-8")
        self._git(["add", "README.md"])
        self._git(["commit", "-m", "chore: initial commit"])

    def tearDown(self) -> None:
        """Restore original magi.py path constants and remove the temp repo."""
        # Step 1: Restore every module-level path global to its original value.
        (
            magi.ROOT_DIR,
            magi.COMMS_DIR,
            magi.SEATS_DIR,
            magi.PLANS_DIR,
            magi.CANDIDATES_DIR,
            magi.SHARED_DIR,
            magi.WORKSPACE_DIR,
            magi.LOCAL_DIR,
            magi.STOP_FILE,
            magi.BLOCKED_FILE,
            magi.ALLOWLIST_FILE,
            magi.CONFIG_FILE,
        ) = self._orig_paths
        # Step 2: Clean up temporary directory and isolated Git repo.
        self.tmp.cleanup()

    def _git(self, args: List[str]) -> str:
        """Run a Git command strictly inside self.root with shell=False.

        Uses explicit UTF-8 decoding with replacement so tests stay portable
        across Linux, macOS, and Windows terminals.

        Args:
            args: List of Git subcommand arguments.

        Returns:
            str: Trimmed standard output from Git.
        """
        # Execute git strictly via argument list inside the isolated temp repo.
        proc = subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            shell=False,
        )
        return proc.stdout.strip()

    def _run_cli(self, argv: List[str]) -> Tuple[int, str]:
        """Invoke magi.main() in-process and capture stdout output.

        Avoids spawning extra Python subprocesses while still exercising full
        argparse parsing and subcommand dispatch.

        Args:
            argv: CLI argument list (excluding script name).

        Returns:
            Tuple[int, str]: (exit_code, captured_stdout).
        """
        # Capture all printed CLI output into an in-memory buffer.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = magi.main(argv)
        return rc, buf.getvalue()

    def _sit_and_plan(self, handle: str, chunk: str, goal: str, files: str) -> None:
        """Helper to seat a user and scaffold a valid pseudocode plan.

        Mirrors the canonical MAGI_1 onboarding sequence (sit -> plan) required
        before creating a feature branch or claiming files.

        Args:
            handle: Human handle for `magi.py sit`.
            chunk: Chunk identifier for `magi.py plan`.
            goal: One-sentence goal recorded in plans/<chunk>.md.
            files: Comma-separated relative file paths for the plan.
        """
        # Step 1: Take a local seat for the test user.
        rc_sit, _ = self._run_cli(["sit", "--user", handle, "--cli", "codex"])
        self.assertEqual(rc_sit, 0)
        # Step 2: Create the mandatory pseudocode plan before branching.
        rc_plan, _ = self._run_cli(
            ["plan", chunk, "--goal", goal, "--files", files]
        )
        self.assertEqual(rc_plan, 0)

    def test_branch_refuses_when_plan_missing(self) -> None:
        """Verify `branch` fails closed when plans/<chunk>.md does not exist.

        Ensures the Plan-Before-Branch gate blocks branch creation when no plan
        has been scaffolded and guides the user toward `magi.py plan`.
        """
        # Step 1: Sit as a valid user without creating a plan file.
        rc_sit, _ = self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self.assertEqual(rc_sit, 0)

        # Step 2: Attempt to branch without a plan and assert Plan-Before-Branch gate.
        with self.assertRaises(SystemExit) as ctx:
            self._run_cli(["branch", "missing-plan-chunk"])
        # Confirm error message identifies the missing plan and remediation command.
        msg = str(ctx.exception)
        self.assertIn("plans/missing-plan-chunk.md", msg)
        self.assertIn("python3 magi.py plan missing-plan-chunk", msg)

        # Step 3: Confirm the repository stayed on 'main'.
        self.assertEqual(self._git(["branch", "--show-current"]), "main")

    def test_branch_refuses_unsafe_chunk_slugs(self) -> None:
        """Verify `branch` rejects traversal, leading-hyphen, and malformed slugs.

        Tests both direct slug validator rejection and full CLI dispatch to
        prevent path traversal and Git option injection attacks.
        """
        # Step 1: Seat a user so slug validation is tested directly.
        rc_sit, _ = self._run_cli(["sit", "--user", "alice", "--cli", "claude"])
        self.assertEqual(rc_sit, 0)

        # Step 2: Test CLI rejection for path traversal and leading-hyphen slugs.
        unsafe_slugs = ["../bad", "foo/bar", "bad..slug", "has space", "-flag", "--evil"]
        for bad_slug in unsafe_slugs:
            with self.subTest(bad_slug=bad_slug):
                # Validate both direct helper validation and CLI dispatch.
                with self.assertRaises(SystemExit):
                    magi.validate_git_chunk_slug(bad_slug)
                with self.assertRaises(SystemExit):
                    self._run_cli(["branch", "--", bad_slug])

        # Step 3: Confirm the isolated Git repository never left 'main'.
        self.assertEqual(self._git(["branch", "--show-current"]), "main")

    def test_branch_creates_and_switches_after_sit_and_plan(self) -> None:
        """Verify `branch` creates and checks out `magi/<seat>/<chunk>` cleanly.

        Exercises the full sit -> plan -> branch sequence with optional --base
        and --issue flags and verifies both Git HEAD and CLI confirmation output.
        """
        # Step 1: Sit and create a valid pseudocode plan first.
        self._sit_and_plan(
            handle="alice",
            chunk="auth-flow",
            goal="Implement token refresh middleware",
            files="workspace/auth.py",
        )

        # Step 2: Run `branch` with --base main and --issue 42.
        rc, out = self._run_cli(
            ["branch", "auth-flow", "--base", "main", "--issue", "42"]
        )
        self.assertEqual(rc, 0)

        # Step 3: Verify Git switched to 'magi/alice-1/auth-flow' and output is crisp.
        self.assertEqual(
            self._git(["branch", "--show-current"]),
            "magi/alice-1/auth-flow",
        )
        # Confirm branch name, linked issue line, and next-step claim hint appear.
        self.assertIn("magi/alice-1/auth-flow", out)
        self.assertIn("Linked Issue: #42", out)
        self.assertIn("python3 magi.py claim --chunk auth-flow", out)

    def test_branch_reports_clear_error_outside_git_repo(self) -> None:
        """Verify `branch` exits cleanly with a git init hint when not in a repo.

        Creates a separate temporary workspace with no .git directory to ensure
        non-Git rooms receive actionable guidance instead of raw tracebacks.
        """
        # Step 1: Create a second temp dir that has NO .git directory.
        with tempfile.TemporaryDirectory() as non_git_tmp:
            non_git_root = Path(non_git_tmp)
            # Snapshot current bindings so we restore the main test repo cleanly.
            saved = (
                magi.ROOT_DIR,
                magi.COMMS_DIR,
                magi.SEATS_DIR,
                magi.PLANS_DIR,
                magi.CANDIDATES_DIR,
                magi.SHARED_DIR,
                magi.WORKSPACE_DIR,
                magi.LOCAL_DIR,
                magi.STOP_FILE,
                magi.BLOCKED_FILE,
                magi.ALLOWLIST_FILE,
                magi.CONFIG_FILE,
            )
            try:
                # Rebind magi.py globals to the non-Git directory.
                magi.ROOT_DIR = non_git_root
                magi.COMMS_DIR = non_git_root / "comms"
                magi.SEATS_DIR = magi.COMMS_DIR / "seats"
                magi.PLANS_DIR = non_git_root / "plans"
                magi.CANDIDATES_DIR = non_git_root / "candidates"
                magi.SHARED_DIR = non_git_root / "shared"
                magi.WORKSPACE_DIR = non_git_root / "workspace"
                magi.LOCAL_DIR = non_git_root / ".magi_local"
                magi.STOP_FILE = magi.COMMS_DIR / "STOP"
                magi.BLOCKED_FILE = magi.COMMS_DIR / "BLOCKED.txt"
                magi.ALLOWLIST_FILE = magi.COMMS_DIR / "ALLOWLIST.txt"
                magi.CONFIG_FILE = non_git_root / "magi_config.json"
                magi.ensure_layout()

                # Step 2: Sit and plan, then verify `branch` asks to run `git init`.
                self._sit_and_plan(
                    handle="bob",
                    chunk="no-git-chunk",
                    goal="Verify clean error without git",
                    files="workspace/demo.py",
                )
                with self.assertRaises(SystemExit) as ctx:
                    self._run_cli(["branch", "no-git-chunk"])
                self.assertIn("git init", str(ctx.exception))
            finally:
                # Always restore outer test repo path globals even on assertion error.
                (
                    magi.ROOT_DIR,
                    magi.COMMS_DIR,
                    magi.SEATS_DIR,
                    magi.PLANS_DIR,
                    magi.CANDIDATES_DIR,
                    magi.SHARED_DIR,
                    magi.WORKSPACE_DIR,
                    magi.LOCAL_DIR,
                    magi.STOP_FILE,
                    magi.BLOCKED_FILE,
                    magi.ALLOWLIST_FILE,
                    magi.CONFIG_FILE,
                ) = saved

    def test_pr_ready_generates_markdown_and_writes_out_file(self) -> None:
        """Verify `pr-ready` builds full PR Markdown with issue link and --out.

        Confirms that plan goal, active branch, issue close keyword, active
        claims, diff summary, verification checklist, and copy-paste `gh` CLI
        command are generated cleanly, and that `--out` rejects traversal.
        """
        # Step 1: Sit, plan, branch, claim, and commit a real change on the branch.
        self._sit_and_plan(
            handle="alice",
            chunk="github-flow",
            goal="Add native branch and PR readiness helpers",
            files="workspace/feature.py",
        )
        rc_br, _ = self._run_cli(["branch", "github-flow", "--base", "main"])
        self.assertEqual(rc_br, 0)
        rc_claim, _ = self._run_cli(
            ["claim", "workspace/feature.py", "--chunk", "github-flow"]
        )
        self.assertEqual(rc_claim, 0)

        # Create and commit a sample workspace file so git diff --stat has real output.
        feature_file = self.root / "workspace" / "feature.py"
        feature_file.write_text("# Demo feature module\nVALUE = 42\n", encoding="utf-8")
        self._git(["add", "workspace/feature.py"])
        self._git(["commit", "-m", "feat: add workspace feature module"])

        # Step 2: Run `pr-ready` with --issue 42 and --out shared/pr_body.md.
        rc_pr, out_pr = self._run_cli(
            [
                "pr-ready",
                "github-flow",
                "--base",
                "main",
                "--issue",
                "42",
                "--out",
                "shared/pr_body.md",
            ]
        )
        self.assertEqual(rc_pr, 0)

        # Step 3: Verify stdout prints the saved path and exact gh pr create command.
        self.assertIn("shared/pr_body.md", out_pr)
        self.assertIn(
            'gh pr create --title "[alice-1] github-flow" --body-file shared/pr_body.md',
            out_pr,
        )

        # Step 4: Inspect written Markdown content for all required PR sections.
        pr_file = self.root / "shared" / "pr_body.md"
        self.assertTrue(pr_file.is_file())
        body = pr_file.read_text(encoding="utf-8")
        # Check Summary, issue link, Plan & Claims, Changed Files, and Checklist.
        self.assertIn("## Summary", body)
        self.assertIn("Add native branch and PR readiness helpers", body)
        self.assertIn("magi/alice-1/github-flow", body)
        self.assertIn("Closes #42", body)
        self.assertIn("## Plan & Claims", body)
        self.assertIn("plans/github-flow.md", body)
        self.assertIn("workspace/feature.py", body)
        self.assertIn("## Changed Files", body)
        self.assertIn("## Verification Checklist", body)
        self.assertIn("python3 check_magi1.py", body)

        # Step 5: Verify --out rejects path traversal outside the repository root.
        with self.assertRaises(SystemExit):
            self._run_cli(
                ["pr-ready", "github-flow", "--out", "../escape_pr.md"]
            )


if __name__ == "__main__":
    unittest.main()
