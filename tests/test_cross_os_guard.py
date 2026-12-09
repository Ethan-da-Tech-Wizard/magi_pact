#!/usr/bin/env python3
"""Unit tests for pact.cross_os_guard (macOS symlink-TMPDIR & Windows portability guard)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pact import cross_os_guard as guard


class TestCrossOsGuard(unittest.TestCase):
    """Verify static cross-OS trap detection and macOS symlink-TMPDIR simulation."""

    def test_static_scanner_flags_posix_import_and_path_traps(self) -> None:
        """Unconditional fcntl import, /home literal, and str(relative_to) must be flagged."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bad = root / "bad_mod.py"
            bad.write_text(
                "import fcntl\n"
                "from pathlib import Path\n"
                "BASE = '/home/someone/project'\n"
                "def rel(p: Path, r: Path) -> str:\n"
                "    return str(p.relative_to(r))\n",
                encoding="utf-8",
            )
            codes = {iss["code"] for iss in guard.scan_python_file(bad, root)}
            self.assertIn("POSIX_ONLY_IMPORT", codes)
            self.assertIn("HARDCODED_HOME_PATH", codes)
            self.assertIn("WIN_BACKSLASH_RELATIVE_TO", codes)

    def test_clean_portable_file_passes(self) -> None:
        """Guarded imports and resolved .as_posix() paths must pass cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            good = root / "good_mod.py"
            good.write_text(
                "from pathlib import Path\n"
                "try:\n"
                "    import fcntl\n"
                "except ImportError:\n"
                "    fcntl = None\n"
                "def rel(p: Path, r: Path) -> str:\n"
                "    return p.resolve().relative_to(r.resolve()).as_posix()\n",
                encoding="utf-8",
            )
            res = guard.evaluate_cross_os_guard(root, explicit_files=[good], run_symlink_sim=False)
            self.assertTrue(res["ok"], msg=str(res["errors"]))


if __name__ == "__main__":
    unittest.main()
