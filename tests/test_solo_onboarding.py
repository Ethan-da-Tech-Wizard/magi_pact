"""Exercise the public solo CLI in a fresh, disposable room."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class SoloOnboarding(unittest.TestCase):
    def test_claim_and_handoff(self):
        # Only copy the standalone CLI. Its location defines the room, so
        # the test never reads the developer's seats, inboxes or session files.
        source = Path(__file__).resolve().parents[1] / "magi_0" / "magi.py"
        with tempfile.TemporaryDirectory() as folder:
            cli = shutil.copyfile(source, Path(folder) / "magi.py")

            def run(*args, expected=0):
                # Use the current interpreter on every platform. Capture the
                # output locally so a regression cannot dump a session into CI.
                result = subprocess.run(
                    [sys.executable, "-I", str(cli), *args],
                    cwd=folder, capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, expected, args)
                return result.stdout

            # A new room should allocate two distinct seats automatically.
            # Pass seat numbers explicitly after that because the local
            # default now points to the second participant.
            for number in (1, 2):
                card = json.loads(run("sit", "--cli", f"demo{number}", "--json"))
                self.assertEqual(card["seat"], number)
                self.assertFalse(any("token" in key.lower() for key in card))

            # Check the exact refusal so a generic command failure cannot
            # accidentally count as successful collision protection.
            path = "example.py"
            run("claim", "--seat", "1", path)
            refusal = run("claim", "--seat", "2", path, expected=1)
            self.assertIn(b"CLAIM REFUSED", refusal)

            # A clean exit should free the file for the waiting participant.
            run("leave", "--seat", "1")
            run("claim", "--seat", "2", path)
            run("leave", "--seat", "2")


if __name__ == "__main__":
    unittest.main()
