#!/usr/bin/env python3
# PROGRAM:       magi_0/planned_edit.py
# PROGRAMMER:    MAGI Pact Open Contributors
# LAST MODIFIED: 2026-12-31
# PURPOSE:       Apply a documented Python edit under a live solo claim.
"""Opt-in cooperative edits for MAGI_0.

The plan and receipt stay in the local session directory. No service,
network connection or Git configuration is required.
"""

import argparse
import difflib
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import sys
import tokenize

import magi


def require(condition, message):
    """Reject invalid input even when Python assertions are disabled."""
    if not condition:
        raise ValueError(message)


def digest(data):
    """Compare original bytes, including line endings and whitespace."""
    # Hash the raw input so an absent file, an empty file and a changed
    # line ending each produce a distinguishable baseline.
    return hashlib.sha256(data).hexdigest()


def lease(seat, name):
    """Require a live session with exactly one matching, unexpired claim."""
    magi.check_stop_brake()
    # Authenticate through the public CLI's local session. Only timestamps
    # and seat numbers are included in the receipt, never session secrets.
    number, credential = magi.resolve_local_seat(seat)
    presence = magi.verify_ownership(number, credential)
    claims = [
        row for row in magi.collect_active_claims()
        if magi.paths_overlap(name, row["path"])
    ]
    # Do not let a directory claim authorize every file in a subtree.
    # A competing claim visible after synchronization also blocks the edit.
    require(len(claims) == 1 and claims[0]["seat"] == seat
            and claims[0]["path"] == name, "exclusive file claim required")
    return [number, presence["joined_at"], claims[0]["claimed_at"], claims[0]["expires_at"]]


def validate_plan(data):
    """Require completed sections in a predictable review order."""
    # Normalize Windows line endings before matching entire heading lines.
    # Keep the original bytes for the receipt so any later edit is visible.
    sections = re.split(
        r"(?m)^## (Objective|Inputs|Pseudocode|Failures|Verification)[ \t]*$",
        data.decode("utf-8").replace("\r\n", "\n"),
    )
    require(sections[1::2] == ["Objective", "Inputs", "Pseudocode", "Failures", "Verification"],
            "expected Objective, Inputs, Pseudocode, Failures and Verification headings")
    # Structure is mechanically testable. A reviewer still needs to decide
    # whether the proposed algorithm and acceptance cases are sufficient.
    for body in sections[2::2]:
        require(len(body.split()) >= 5 and not re.search(r"(?i)\b(TBD|TODO|FIXME)\b", body),
                "complete each plan section before editing")


def review(old, new):
    """Check syntax and explanatory comments without executing the candidate."""
    require(new.strip() and new != old, "empty or unchanged candidate")
    # Parse the proposed file before changing anything on disk. The code
    # object is discarded, so imports and module-level actions never run.
    text = new.decode("utf-8")
    compile(text, "<candidate>", "exec")
    # Tokenization excludes apparent comments inside multiline strings.
    comment_lines = {
        token.start[0] for token in tokenize.tokenize(io.BytesIO(new).readline)
        if token.type == tokenize.COMMENT
    }
    before, after = old.decode("utf-8").splitlines(), text.splitlines()
    notes = set()
    added = 0
    # Count only new nonblank lines. Existing source and pure deletions
    # do not create a requirement to rewrite unrelated legacy comments.
    for op, _, _, start, end in difflib.SequenceMatcher(None, before, after).get_opcodes():
        if op not in ("insert", "replace"):
            continue
        for i in range(start, end):
            line = after[i].strip()
            if not line:
                continue
            added += 1
            # Repeated banners only count once. Interpreter directives and
            # short labels are not explanations of the changed behavior.
            if (i + 1 in comment_lines and line.startswith("#")
                    and not line.startswith("#!") and len(line[1:].split()) >= 4):
                notes.add(line)
    # Integer comparison avoids rounding down for a short patch.
    # Even a single new statement needs a reason for its inclusion.
    require(4 * len(notes) >= added, "need 25% explanatory comments on added lines")


def snapshot(seat, name, plan):
    """Bind approval to the current plan, source and claim generation."""
    # Recheck path containment each time. A parent may have become a
    # symlink since the seat first requested the file.
    require(magi.normalize_rel_path(name) == name, "use the canonical target path")
    path = magi.ROOT_DIR / name
    require(not path.exists() or path.is_file(), "expected a regular source file")
    magi.assert_no_symlink_in_chain(plan, magi.ROOT_DIR)
    # None distinguishes a new file from an existing zero-byte file.
    return {
        "lease": lease(seat, name),
        "source": digest(path.read_bytes()) if path.exists() else None,
        "plan": digest(plan.read_bytes()),
    }


def main():
    """Serialize local participants and consume approval after a single write."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("begin", "apply"))
    parser.add_argument("--seat", type=int, required=True)
    parser.add_argument("path")
    args = parser.parse_args()
    name = magi.normalize_rel_path(args.path)
    require(name == args.path and name.endswith(".py"), "use a canonical Python path")
    magi.ensure_layout()
    magi.check_stop_brake()
    # Read stdin before acquiring the lock so a slow pipe cannot block peers.
    candidate = sys.stdin.buffer.read() if args.action == "apply" else None
    plan = magi.LOCAL_DIR / f"plan-{args.seat}.md"
    # A digest keeps nested paths from creating extra local directories.
    # Case variants share a receipt key on case-insensitive filesystems.
    key = digest(name.casefold().encode("utf-8"))
    receipt = magi.LOCAL_DIR / f"edit-{args.seat}-{key}.json"
    lock = magi.LOCAL_DIR / "planned-edit.lock"
    # mkdir is exclusive on the local filesystem. Leave a pre-existing
    # lock untouched, including one left by an interrupted writer.
    lock.mkdir(mode=0o700)
    try:
        state = snapshot(args.seat, name, plan)
        magi.assert_no_symlink_in_chain(receipt, magi.ROOT_DIR)
        # A new begin explicitly replaces a previous baseline. The apply
        # path must never initialize its own approval after a stale read.
        if args.action == "begin":
            data = plan.read_bytes()
            require(digest(data) == state["plan"], "plan changed during review")
            validate_plan(data)
            magi.atomic_write_json(receipt, state, mode=0o600)
            print("Plan recorded. Keep the target unchanged until apply.")
            return

        # Check before parsing and once more just before replacement.
        # Cooperating local writers cannot interleave their snapshots.
        require(state == json.loads(receipt.read_bytes()), "stale plan, source or claim")
        target = magi.ROOT_DIR / name
        old = target.read_bytes() if target.exists() else b""
        review(old, candidate)
        # Preserve normal executable and access bits for existing scripts.
        # Do not transfer special permission bits to replacement content.
        mode = stat.S_IMODE(target.stat().st_mode) & 0o777 if target.exists() else 0o644
        require(snapshot(args.seat, name, plan) == state, "edit changed during review")
        magi.atomic_write_text(target, candidate.decode("utf-8"), mode=mode)
        # Only consume the receipt once the atomic replacement succeeds.
        # A rejected candidate can be corrected against the same baseline.
        receipt.unlink()
        print("Edit applied. Test before releasing the claim.")
    finally:
        lock.rmdir()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, SyntaxError, tokenize.TokenError) as error:
        # Avoid echoing candidate source or local absolute paths to a log.
        message = str(error) if type(error) is ValueError else type(error).__name__
        sys.exit(f"Edit refused: {message}")
