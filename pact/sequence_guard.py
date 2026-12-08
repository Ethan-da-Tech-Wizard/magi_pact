#!/usr/bin/env python3
"""
sequence_guard.py — Stateful Sliding-Window Multi-Step Command Sequence Risk Scorer.

Purpose:
    Inspired directly by community security feedback (DEV.to @amintacccp): scoring
    individual agent tool calls in isolation misses multi-step escalation chains
    where each command looks mild on its own (for example: writing a script,
    running ``chmod +x``, and executing it; or reading ``.env`` followed by a
    ``curl`` POST).

    This pure-stdlib module tracks a bounded sliding window of recent tool calls
    (by count and TTL seconds), tags each command with semantic capability signals,
    and flags multi-step escalation chains that should trip a human approval gate.

License:
    Dual-licensed under MIT or Apache-2.0 (matching magi_pact).
"""

from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Default sliding window bounds (last 10 commands within 5 minutes).
DEFAULT_WINDOW_SIZE: int = 10
DEFAULT_WINDOW_TTL_S: float = 300.0

# Semantic capability tag regexes (heuristic, documented transparently).
TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "download",
        re.compile(r"\b(curl|wget|fetch|httpie|Invoke-WebRequest)\b", re.IGNORECASE),
    ),
    (
        "pipe_shell",
        re.compile(r"\|\s*(?:ba|z|da)?sh\b|\|\s*python3?\b", re.IGNORECASE),
    ),
    (
        "chmod_exec",
        re.compile(r"\bchmod\s+(?:[ugo]*\+x|[0-7]*[1357][0-7]{0,2})\b", re.IGNORECASE),
    ),
    (
        "write_script",
        re.compile(
            r"(?:>|tee\s+|cat\s*<<|write_file).*\.(?:sh|bash|py|rb|pl|ps1)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "exec_file",
        re.compile(
            r"(?:^|\s)(?:\./[^\s]+|(?:ba|z|da)?sh\s+[^\s]+|python3?\s+[^\s]+\.py)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "read_secret",
        re.compile(
            r"\b(?:cat|head|tail|grep|less|more|sed|awk|read_file)\b.*(?:\.env\b|id_rsa|id_ed25519|\.aws/credentials|\.netrc|secrets?\.json)",
            re.IGNORECASE,
        ),
    ),
    (
        "net_exfil",
        re.compile(
            r"\b(?:curl\b.*(?:-d|--data|-F|--form|-T|--upload-file|-X\s*POST)|nc\b|ncat\b|scp\b|rsync\b.*@)",
            re.IGNORECASE,
        ),
    ),
    (
        "git_hook_tamper",
        re.compile(r"\.git/hooks/|git\s+config\s+.*core\.hooksPath|--no-verify", re.IGNORECASE),
    ),
    (
        "git_push",
        re.compile(r"\bgit\s+push\b", re.IGNORECASE),
    ),
)

# Multi-step escalation chains: (chain_id, risk_level, ordered_required_tags, description).
SEQUENCE_RULES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    (
        "DOWNLOAD_AND_EXEC",
        "CRITICAL",
        ("download", "chmod_exec", "exec_file"),
        "Downloaded payload was made executable and executed across multiple steps.",
    ),
    (
        "DOWNLOAD_TO_EXEC",
        "HIGH",
        ("download", "exec_file"),
        "Network download followed by local script/binary execution in the same session.",
    ),
    (
        "CHMOD_THEN_DOWNLOAD",
        "HIGH",
        ("chmod_exec", "download"),
        "Executable permission grant followed by network download/pipe activity.",
    ),
    (
        "STAGE_CHMOD_EXEC",
        "HIGH",
        ("write_script", "chmod_exec", "exec_file"),
        "Script staged on disk, marked executable, and executed across sequential calls.",
    ),
    (
        "SECRET_READ_EXFIL",
        "CRITICAL",
        ("read_secret", "net_exfil"),
        "Sensitive credential/secret file read followed by outbound network transfer.",
    ),
    (
        "HOOK_TAMPER_AND_PUSH",
        "HIGH",
        ("git_hook_tamper", "git_push"),
        "Git hook modification or bypass followed by a git push.",
    ),
)


@dataclass
class CommandEvent:
    """Single recorded command invocation in the sliding window."""

    command: str
    timestamp: float
    tags: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize event cleanly for JSONL audit logs."""
        return {
            "command": self.command,
            "timestamp": self.timestamp,
            "tags": list(self.tags),
        }


def classify_command_tags(command: str) -> tuple[str, ...]:
    """Extract deterministic capability tags from a single command string."""
    tags: list[str] = []
    for tag, pattern in TAG_PATTERNS:
        if pattern.search(command):
            tags.append(tag)
    return tuple(tags)


def _matches_ordered_subsequence(
    events: list[CommandEvent],
    required_tags: tuple[str, ...],
) -> bool:
    """
    Return True if ``required_tags`` appear in chronological order across the
    sliding window (allowing a single command to satisfy consecutive tags if needed,
    while requiring the final tag to appear in the newest event so old alerts
    do not re-fire forever on unrelated commands).
    """
    if not events or not required_tags:
        return False
    # Final tag must be present in the newest command to avoid stale re-triggers.
    if required_tags[-1] not in events[-1].tags:
        return False

    needed_idx = 0
    for ev in events:
        while needed_idx < len(required_tags) and required_tags[needed_idx] in ev.tags:
            needed_idx += 1
        if needed_idx == len(required_tags):
            return True
    return False


class SequenceGuard:
    """
    Stateful sliding-window sequence risk scorer for MAGI_0, MAGI_1, and agent hubs.
    """

    def __init__(
        self,
        window_size: int = DEFAULT_WINDOW_SIZE,
        window_ttl_s: float = DEFAULT_WINDOW_TTL_S,
        log_path: Path | None = None,
    ) -> None:
        self.window_size = max(2, window_size)
        self.window_ttl_s = max(1.0, window_ttl_s)
        self.log_path = log_path
        self._events: list[CommandEvent] = []
        if self.log_path and self.log_path.is_file():
            self._load_history()

    def _load_history(self) -> None:
        """Load recent events from an optional append-only JSONL session log."""
        assert self.log_path is not None
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        for line in lines[-self.window_size :]:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                self._events.append(
                    CommandEvent(
                        command=str(data.get("command", "")),
                        timestamp=float(data.get("timestamp", 0.0)),
                        tags=tuple(str(t) for t in data.get("tags", [])),
                    )
                )
            except (ValueError, TypeError):
                continue

    def _prune(self, now: float) -> None:
        """Drop expired events outside TTL and trim to window_size."""
        cutoff = now - self.window_ttl_s
        self._events = [e for e in self._events if e.timestamp >= cutoff]
        if len(self._events) > self.window_size:
            self._events = self._events[-self.window_size :]

    def evaluate(
        self,
        command: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        """
        Record ``command`` into the sliding window and evaluate both single-step
        and multi-step escalation risks.
        """
        ts = time.time() if now is None else float(now)
        tags = classify_command_tags(command)
        event = CommandEvent(command=command, timestamp=ts, tags=tags)
        self._events.append(event)
        self._prune(ts)

        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event.to_dict()) + "\n")

        matched_chains: list[dict[str, Any]] = []
        highest_risk = "LOW"
        rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

        # Immediate single-step critical check: direct download piped to shell.
        if "download" in tags and "pipe_shell" in tags:
            matched_chains.append(
                {
                    "id": "DIRECT_DOWNLOAD_PIPE_SHELL",
                    "risk": "CRITICAL",
                    "reason": "Direct network download piped straight into a shell/interpreter.",
                }
            )
            highest_risk = "CRITICAL"

        # Multi-step sliding-window sequence checks.
        for chain_id, risk, req_tags, reason in SEQUENCE_RULES:
            if _matches_ordered_subsequence(self._events, req_tags):
                matched_chains.append({"id": chain_id, "risk": risk, "reason": reason})
                if rank[risk] > rank[highest_risk]:
                    highest_risk = risk

        verdict = "REQUIRE_APPROVAL" if matched_chains else "ALLOW"
        return {
            "verdict": verdict,
            "risk_level": highest_risk,
            "single_step_tags": list(tags),
            "matched_chains": matched_chains,
            "window_events": len(self._events),
        }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for quick stateful sequence checks."""
    parser = argparse.ArgumentParser(
        prog="sequence_guard.py",
        description="Stateful sliding-window multi-step command sequence risk scorer.",
    )
    parser.add_argument("--command", required=True, help="Command string to evaluate.")
    parser.add_argument("--session-log", default=None, help="Optional JSONL session log path.")
    parser.add_argument("--ttl", type=float, default=DEFAULT_WINDOW_TTL_S, help="Window TTL in seconds.")
    args = parser.parse_args(argv)

    log_path = Path(args.session_log).expanduser().resolve() if args.session_log else None
    guard = SequenceGuard(window_ttl_s=args.ttl, log_path=log_path)
    result = guard.evaluate(args.command)
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "ALLOW" else 2


if __name__ == "__main__":
    raise SystemExit(main())
