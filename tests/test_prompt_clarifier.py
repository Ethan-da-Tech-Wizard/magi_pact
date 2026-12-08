#!/usr/bin/env python3
"""Unit tests for pact.prompt_clarifier (zero-token typo normalizer & slot-parser)."""

from __future__ import annotations

import unittest

from pact import prompt_clarifier as clarifier


class TestPromptClarifier(unittest.TestCase):
    """Verify typo normalization, protected spans, clause splitting, and constraints."""

    def test_typo_normalization_preserves_code_and_flags(self) -> None:
        """Typos normalize cleanly while inline code, flags, and filenames stay untouched."""
        raw = "fxi `token_router.py` --max-tokens 300 in magi 1 fodler.. run pytets and veirfy githb workrtree"
        normalized, corrections = clarifier.normalize_prompt_text(raw)
        self.assertIn("`token_router.py`", normalized)
        self.assertIn("--max-tokens", normalized)
        self.assertIn("fix", normalized)
        self.assertIn("folder", normalized)
        self.assertIn("pytest", normalized)
        self.assertIn("github", normalized)
        self.assertIn("worktree", normalized)
        self.assertGreaterEqual(len(corrections), 5)

    def test_multi_part_tasks_and_constraints(self) -> None:
        """Compound prompt splits into numbered tasks and captures negative constraints."""
        raw = (
            "strtucugte magi 0 fodler and magi 1 fodler for low tier models.. "
            "then veirfy unittest.. don't use sudo and keep local swarm <= 0.6B"
        )
        res = clarifier.clarify_prompt(raw, max_spec_tokens=160)
        self.assertIn("MAGI_0", res["targets"])
        self.assertIn("MAGI_1", res["targets"])
        self.assertGreaterEqual(len(res["tasks"]), 3)
        self.assertGreaterEqual(len(res["constraints"]), 1)
        self.assertLessEqual(int(res["spec_tokens"]), 165)


if __name__ == "__main__":
    unittest.main()
