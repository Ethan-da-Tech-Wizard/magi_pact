"""Check real solo CLI edits in an isolated, disposable room.

All processes share one temporary folder to exercise file persistence.
The tests use synthetic plans and never touch an existing room.
"""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class PlannedEdit(unittest.TestCase):
    """Check claim enforcement and candidate application end to end."""

    def test_edit(self):
        """Exercise the real claim ledger and prove refusals preserve bytes."""
        source = Path(__file__).resolve().parents[1] / "magi_0"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Neither session files nor real source changes leave this directory.
            for script in ("magi.py", "planned_edit.py"):
                shutil.copyfile(source / script, root / script)

            def run(*args, data=None, expected=0):
                """Run a bounded CLI call and check the precise exit code."""
                # Subprocesses exercise persistence across separate CLI calls.
                result = subprocess.run(
                    [sys.executable, "-B", *args], cwd=root, input=data,
                    timeout=15, capture_output=True,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                return result.stderr

            # Fix the seat number so private plan filenames are predictable.
            # This also avoids depending on any default seat selection.
            run("magi.py", "sit", "--cli", "demo", "--seat", "1")
            filename = "sample.py"
            target = root / filename
            plan = root / ".magi_local" / "plan-1.md"
            begin = ("planned_edit.py", "begin", "--seat", "1", filename)
            apply = ("planned_edit.py", "apply", "--seat", "1", filename)
            # A complete plan alone cannot authorize an unclaimed file.
            spec = "".join(
                f"## {key}\nKeep a spare slot for retries.\n"
                for key in ("Objective", "Inputs", "Pseudocode", "Failures", "Verification")
            )
            plan.write_text(spec, encoding="utf-8")
            self.assertIn(b"claim", run(*begin, expected=1))
            run("magi.py", "claim", "--seat", "1", filename)
            # Use the exact same path and valid lease while isolating the
            # missing plan sections as the only reason for refusal.
            plan.write_text("## Objective", encoding="utf-8")
            self.assertIn(b"heading", run(*begin, expected=1))

            # A refusal must not create an empty destination.
            plan.write_text(spec, encoding="utf-8")
            run(*begin)
            self.assertIn(b"25%", run(*apply, data=b"slots = 2\n", expected=1))
            self.assertFalse(target.exists())
            # Keep the replacement valid for the remaining failure cases.
            # That way syntax cannot mask stale plan or source detection.
            good = b"# Keep one spare slot for retries.\nslots = 2\n"
            plan.write_text(spec + "changed", encoding="utf-8")
            self.assertIn(b"stale", run(*apply, data=good, expected=1))

            # Simulate an editor creating the file after the baseline.
            run(*begin)
            # The initial state was missing. This must differ from both an
            # empty destination and a new file containing unrelated code.
            target.write_bytes(b"slots = 9\n")
            self.assertIn(b"stale", run(*apply, data=good, expected=1))
            self.assertEqual(target.read_bytes(), b"slots = 9\n")

            # Review the current baseline and allow exactly one replacement.
            run(*begin)
            # A lock owned by another writer must survive the failed call.
            lock = root / ".magi_local" / "planned-edit.lock"
            lock.mkdir()
            self.assertIn(b"FileExistsError", run(*apply, data=good, expected=1))
            self.assertTrue(lock.is_dir())
            # Release only the artificial lock created by this test.
            # A successful retry demonstrates the receipt was preserved.
            lock.rmdir()
            run(*apply, data=good)
            self.assertEqual(target.read_bytes(), good)
            # Replay must fail even while the seat still holds the claim.
            # Only a new begin can approve another change.
            run(*apply, data=good, expected=1)
            run("magi.py", "leave", "--seat", "1")


if __name__ == "__main__":
    unittest.main()
