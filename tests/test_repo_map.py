#!/usr/bin/env python3
"""Unit tests for pact.repo_map (Personalized PageRank AST Repo-Map packer)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pact import repo_map


class TestRepoMap(unittest.TestCase):
    """Verify PageRank ranking, hard token caps, and live MAGI_1 token savings."""

    def test_synthetic_pagerank_and_cap(self) -> None:
        """Target file must rank #1 and output must obey max_tokens."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "pact"
            pkg.mkdir()
            (pkg / "core_auth.py").write_text(
                "def verify_token(tok: str) -> bool:\n"
                + ("    _pad = 'x' * 60\n" * 40)
                + "    return bool(tok)\n",
                encoding="utf-8",
            )
            (pkg / "cli_app.py").write_text(
                "import core_auth\n\ndef run(arg: str) -> bool:\n    return core_auth.verify_token(arg)\n",
                encoding="utf-8",
            )
            pack = repo_map.build_repo_map_pack(
                root=root,
                query="verify_token core_auth",
                target_files=["core_auth.py"],
                max_tokens=450,
            )
            self.assertEqual(pack["top_files"][0], "pact/core_auth.py")
            self.assertLessEqual(int(pack["packed_tokens"]), 460)
            self.assertIn("TIER A: AST REPO-MAP", str(pack["content"]))
            self.assertIn("TIER B: FOCUSED SYMBOL SLICE", str(pack["content"]))

    def test_live_magi1_repo_map_savings(self) -> None:
        """Live magi_pact scan must rank token_router.py #1 and save >75% vs full files."""
        repo_root = Path(__file__).resolve().parent.parent
        pack = repo_map.build_repo_map_pack(
            root=repo_root,
            scope="pact",
            query="token_router slice_agents_markdown",
            target_files=["token_router.py"],
            max_tokens=600,
        )
        self.assertEqual(pack["top_files"][0], "pact/token_router.py")
        self.assertLessEqual(int(pack["packed_tokens"]), 620)
        self.assertGreaterEqual(float(pack["savings_pct"]), 75.0)


if __name__ == "__main__":
    unittest.main()
