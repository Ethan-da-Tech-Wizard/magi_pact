#!/usr/bin/env python3
"""Unit tests for pact.token_router (MAGI_0 & MAGI_1 token-saving route engine)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pact import token_router as router


class TestTokenRouter(unittest.TestCase):
    """Verify topic slicing, bus compression, typo-tolerant routing, and live MAGI_1 audit."""

    def test_slice_agents_markdown_and_budget_cap(self) -> None:
        """Topic slicing must isolate matching sections and enforce max_tokens."""
        sample = (
            "# Header\nIntro\n\n"
            "## Essentials\nCore rule.\n\n"
            "### GitHub CI Gate\nAlways use worktrees.\n"
            + ("filler text " * 500)
            + "\n\n### Hardware Floor\nKeep local swarm <= 0.6B.\n"
        )
        sliced = router.slice_agents_markdown(sample, topic="hardware", max_tokens=200)
        self.assertIn("Hardware Floor", str(sliced["content"]))
        self.assertNotIn("GitHub CI Gate", str(sliced["content"]))
        self.assertLessEqual(int(sliced["slice_tokens"]), 205)
        self.assertGreater(float(sliced["savings_pct"]), 80.0)

    def test_compress_room_output(self) -> None:
        """Bus compression must keep sender/packet headers and reduce tokens."""
        long_msg = "Magi 5 -> all: " + " ".join(["detail_word"] * 80)
        raw = f"2026-12-08T03:16:32Z  Magi 5 -> all  [M5-TEST running]  To all: {long_msg}\n"
        res = router.compress_room_output(raw, max_words=10)
        self.assertEqual(res["line_count"], 1)
        self.assertIn("[Magi5|M5-TEST]", str(res["content"]))
        self.assertGreater(float(res["savings_pct"]), 80.0)

    def test_typo_tolerant_classification(self) -> None:
        """Typo-heavy natural prompts must route deterministically."""
        self.assertEqual(router.classify_intent("fix githb workrtree")[0], "git_github")
        self.assertEqual(router.classify_intent("save tokne budget magi_1")[0], "token_saver")
        self.assertEqual(router.classify_intent("sycn fedroa fleet")[0], "sync_fleet")

    def test_live_magi1_repo_mode_and_route(self) -> None:
        """Live magi_pact repository must detect MAGI_1 and keep route card <= 250 tokens."""
        repo_root = Path(__file__).resolve().parent.parent
        self.assertEqual(router.detect_workspace_mode(repo_root), "MAGI_1")
        wf = router.build_micro_workflow("fix githb ci", repo_root, tier="local")
        self.assertEqual(wf["mode"], "MAGI_1")
        self.assertLessEqual(int(wf["card_tokens"]), 250)
        self.assertIn("worktree_gate.py", str(wf["card"]))

    def test_generic_workspace_fallback(self) -> None:
        """Empty directory must cleanly detect GENERIC without crashing."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(router.detect_workspace_mode(root), "GENERIC")
            audit = router.run_token_audit(root)
            self.assertEqual(audit["mode"], "GENERIC")


if __name__ == "__main__":
    unittest.main()
