#!/usr/bin/env python3
"""
token_router.py — Deterministic Token-Saving Workflow & Route Engine for MAGI_0 & MAGI_1.

Purpose:
    Lower-tier cloud models (Flash, Haiku, Mini, fast tiers) and constrained local
    swarm models (<= 0.6B params, <= 1.5 GiB RAM) lose accuracy when startup files
    and bus logs consume thousands of tokens before coding starts. This module
    provides four pure-stdlib, zero-LLM-token primitives:

    1. ``agents-slice`` — Extracts only the relevant Markdown topic section(s) of
       ``AGENTS.md`` capped to a strict token budget.
    2. ``bus-compact`` — Compresses ``magi.py room -n N`` output into 1-line headers
       preserving sender, packet, and actionable summary.
    3. ``route`` — Typo-tolerant deterministic intent router that auto-detects
       ``MAGI_0`` vs ``MAGI_1`` and emits a <=250-token 3-step micro-workflow.
    4. ``audit`` — Measures real on-disk byte and token counts before vs. after
       slicing/compression with zero fabricated metrics.

License:
    Dual-licensed under MIT or Apache-2.0 (matching magi_pact).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

# Conservative character-to-token estimator (~4 chars per token).
CHARS_PER_TOKEN: int = 4

# Per-turn token diet ceilings by model tier.
TIER_TOKEN_BUDGETS: dict[str, int] = {
    "local": 600,
    "low": 1200,
    "standard": 4000,
}

# Topic -> heading keyword matchers for surgical AGENTS.md slicing.
TOPIC_HEADING_MATCHERS: dict[str, tuple[str, ...]] = {
    "essentials": ("essentials", "start", "overview", "source of truth", "what this"),
    "bus": ("working as magi", "bus", "claim", "comms", "handoff"),
    "git": ("git", "worktree", "branch", "commit"),
    "github": ("github", "ci", "pull request", "push", "release"),
    "dashboard": ("dashboard", "herder", "clipboard", "ui"),
    "hardware": ("hardware", "fedora", "ram", "fleet", "three computers"),
    "testing": ("test", "verify", "verification", "safety", "check"),
    "rules": ("rules", "essentials", "invariants", "protocol"),
}

# Typo-tolerant deterministic intent keyword table.
INTENT_KEYWORDS: Sequence[tuple[str, tuple[str, ...], str]] = (
    (
        "git_github",
        ("github", "githb", "git", "worktree", "workrtree", "branch", "push", "pr", "ci", "merge"),
        "github",
    ),
    (
        "dashboard",
        ("dashboard", "dashbord", "herder", "paste", "clipboard", "ui", "browser"),
        "dashboard",
    ),
    (
        "sync_fleet",
        ("syncthing", "sync", "sycn", "fedora", "fedroa", "macbook", "m1", "fleet"),
        "hardware",
    ),
    (
        "token_saver",
        ("token", "tokne", "capsule", "compact", "low-tier", "tier", "budget", "context", "magi_0", "magi_1"),
        "essentials",
    ),
    (
        "test_verify",
        ("test", "tset", "verify", "veirfy", "check", "audit", "unittest", "pytest", "ruff", "lint"),
        "testing",
    ),
    (
        "bugfix",
        ("fix", "fxi", "bug", "error", "broken", "fail", "crash", "stale", "stuck", "slow", "conflict"),
        "testing",
    ),
    (
        "docs_plan",
        ("doc", "docs", "document", "plan", "playbook", "readme", "handoff", "guide"),
        "rules",
    ),
    (
        "feature",
        ("build", "create", "add", "script", "automate", "swarm", "agent", "router", "workflow"),
        "bus",
    ),
)


def estimate_tokens(text: str) -> int:
    """Estimate token count conservatively from character length (chars // 4)."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def resolve_root(root_arg: str | None) -> Path:
    """Resolve workspace root cleanly without hardcoding user-specific paths."""
    if root_arg:
        return Path(root_arg).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "AGENTS.md").exists() or (cwd / "magi_1").exists() or (cwd / "pact").exists():
        return cwd
    return Path(__file__).resolve().parent.parent


def detect_workspace_mode(root: Path) -> str:
    """Auto-detect MAGI_0 vs MAGI_1 vs GENERIC workspace layout."""
    if (root / "scripts" / "ethan_capped_run.sh").exists() or (root / "data" / "rules" / "CORE.md").exists():
        return "MAGI_0"
    if (root / "magi_1" / "magi.py").exists() or (root / "pact" / "protocol.py").exists() or (root / "magi_config.json").exists():
        return "MAGI_1"
    return "GENERIC"


def find_agents_file(root: Path, mode: str) -> Path | None:
    """Locate the primary AGENTS.md for the detected workspace mode."""
    candidates: list[Path] = [root / "AGENTS.md"]
    if mode == "MAGI_1":
        candidates.insert(0, root / "magi_1" / "AGENTS.md")
    for path in candidates:
        if path.is_file():
            return path
    return None


def parse_markdown_sections(markdown_text: str) -> list[tuple[str, str]]:
    """Split Markdown into (heading, body) sections at ## and ### boundaries."""
    sections: list[tuple[str, str]] = []
    current_heading = "HEADER"
    current_lines: list[str] = []

    for line in markdown_text.splitlines():
        if line.startswith(("## ", "### ")):
            if current_lines:
                sections.append((current_heading, "\n".join(current_lines).strip()))
            current_heading = line.lstrip("#").strip()
            current_lines = [line]
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_heading, "\n".join(current_lines).strip()))
    return sections


def slice_agents_markdown(
    markdown_text: str,
    topic: str,
    max_tokens: int = 650,
) -> dict[str, object]:
    """Extract only the Markdown sections matching topic, capped to max_tokens."""
    full_bytes = len(markdown_text.encode("utf-8"))
    full_tokens = estimate_tokens(markdown_text)
    sections = parse_markdown_sections(markdown_text)

    topic_key = topic.lower().strip()
    matchers = TOPIC_HEADING_MATCHERS.get(topic_key, (topic_key,))

    matched_blocks: list[str] = []
    matched_headings: list[str] = []

    if topic_key == "all":
        toc_lines = [f"- {heading}" for heading, _ in sections if heading != "HEADER"]
        content = "# AGENTS.md Section Index (use --topic <name> to slice)\n" + "\n".join(toc_lines)
        matched_headings = [h for h, _ in sections if h != "HEADER"]
    else:
        for heading, body in sections:
            h_low = heading.lower()
            if any(m in h_low for m in matchers):
                matched_headings.append(heading)
                matched_blocks.append(body)

        if not matched_blocks and sections:
            first_h, first_b = sections[0]
            matched_headings = [first_h]
            matched_blocks = [first_b]

        content = "\n\n".join(matched_blocks)

    max_chars = max(200, max_tokens * CHARS_PER_TOKEN)
    truncated = False
    if len(content) > max_chars:
        content = content[: max_chars - 32].rstrip() + "\n...[trimmed to token budget]"
        truncated = True

    slice_bytes = len(content.encode("utf-8"))
    slice_tokens = estimate_tokens(content)
    savings_pct = round((1.0 - (slice_tokens / max(1, full_tokens))) * 100.0, 2) if full_tokens > 0 else 0.0

    return {
        "topic": topic_key,
        "matched_headings": matched_headings,
        "full_bytes": full_bytes,
        "full_tokens": full_tokens,
        "slice_bytes": slice_bytes,
        "slice_tokens": slice_tokens,
        "savings_pct": max(0.0, savings_pct),
        "truncated": truncated,
        "content": content,
    }


def compress_room_output(raw_text: str, max_words: int = 12) -> dict[str, object]:
    """Compress raw magi.py room output into 1-line headers."""
    raw_bytes = len(raw_text.encode("utf-8"))
    raw_tokens = estimate_tokens(raw_text)
    compact_lines: list[str] = []

    bus_pattern = re.compile(
        r"^(?P<ts>\S+)\s+(?P<who>Magi\s+\d+|agent\d+)\s*->\s*(?P<to>Magi\s+\d+|\S+)\s+\[(?P<pkt>[^\]]+)\]\s*(?P<body>.*)$"
    )

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = bus_pattern.match(line)
        if match:
            who = match.group("who").replace(" ", "")
            pkt = match.group("pkt").split()[0]
            body = re.sub(
                r"^To\s+(?:Magi\s+\d+|Agent\s+\d+|\S+):\s*",
                "",
                match.group("body"),
                flags=re.IGNORECASE,
            ).strip()
            body = re.sub(r"^Magi\s+\d+[^:]{0,120}:\s*", "", body)
            words = body.split()
            summary = " ".join(words[:max_words]) + ("..." if len(words) > max_words else "")
            compact_lines.append(f"[{who}|{pkt}] {summary}")
        else:
            words = line.split()
            compact_lines.append(" ".join(words[:max_words]))

    compact_text = "\n".join(compact_lines) if compact_lines else "(room empty)"
    compact_bytes = len(compact_text.encode("utf-8"))
    compact_tokens = estimate_tokens(compact_text)
    savings_pct = round((1.0 - (compact_tokens / max(1, raw_tokens))) * 100.0, 2) if raw_tokens > 0 else 0.0

    return {
        "line_count": len(compact_lines),
        "raw_bytes": raw_bytes,
        "raw_tokens": raw_tokens,
        "compact_bytes": compact_bytes,
        "compact_tokens": compact_tokens,
        "savings_pct": max(0.0, savings_pct),
        "content": compact_text,
    }


def fetch_live_room(root: Path, mode: str, limit: int = 10) -> str:
    """Run local magi.py room command safely with a short timeout."""
    if mode == "MAGI_0" and (root / "scripts" / "magi.py").is_file():
        cmd = [sys.executable, str(root / "scripts" / "magi.py"), "room", "-n", str(limit)]
    elif (root / "magi_1" / "magi.py").is_file():
        cmd = [sys.executable, str(root / "magi_1" / "magi.py"), "room", "-n", str(limit)]
    elif (root / "magi.py").is_file():
        cmd = [sys.executable, str(root / "magi.py"), "room", "-n", str(limit)]
    else:
        return ""

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        return (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def classify_intent(prompt: str) -> tuple[str, str]:
    """Classify a raw prompt into (intent, agents_topic) deterministically."""
    lowered = prompt.lower()
    best_intent = "status_check"
    best_topic = "essentials"
    best_score = 0

    for intent, keywords, topic in INTENT_KEYWORDS:
        score = sum(1 for kw in keywords if kw in lowered)
        if score > best_score:
            best_score = score
            best_intent = intent
            best_topic = topic

    return best_intent, best_topic


def build_micro_workflow(prompt: str, root: Path, tier: str = "low") -> dict[str, object]:
    """Generate a <=250-token 3-step micro-workflow tailored to workspace mode and tier."""
    mode = detect_workspace_mode(root)
    intent, topic = classify_intent(prompt)
    budget = TIER_TOKEN_BUDGETS.get(tier, TIER_TOKEN_BUDGETS["low"])

    if mode == "MAGI_0":
        step_read = f"python3 scripts/enki_token_router.py agents-slice --topic {topic} --max-tokens {min(450, budget // 2)}"
        step_nav = "python3 scripts/enki_nav.py outline <target_file>"
        step_verify = "python3 -B -m unittest -q <test_file>"
        guard_line = "Claim before edit; release when done; respect hardware invariants."
    elif mode == "MAGI_1":
        step_read = f"python3 pact/token_router.py agents-slice --topic {topic} --max-tokens {min(450, budget // 2)}"
        step_nav = "Inspect target symbol lines only; avoid full-file dumps."
        step_verify = "ruff check . && python3 -m unittest discover -s tests"
        if intent == "git_github":
            step_verify = "python3 pact/worktree_gate.py --check && ruff check ."
        guard_line = "Use sibling git worktree (../wt-*); zero private paths; keep changes minimal."
    else:
        step_read = f"python3 pact/token_router.py agents-slice --topic {topic} --max-tokens 400"
        step_nav = "Inspect only target file outline before editing."
        step_verify = "Run focused unit tests and git diff --stat."
        guard_line = "Keep edits small, portable, and verified."

    steps = [
        f"1. SLICE:  {step_read}",
        f"2. LOCATE: {step_nav}",
        f"3. VERIFY: {step_verify}",
    ]
    compact_card = "\n".join(
        [
            f"MODE={mode} | TIER={tier} (<= {budget} tok/turn) | INTENT={intent}",
            *steps,
            f"GUARD: {guard_line}",
        ]
    )

    return {
        "mode": mode,
        "tier": tier,
        "tier_budget_tokens": budget,
        "intent": intent,
        "agents_topic": topic,
        "card_tokens": estimate_tokens(compact_card),
        "steps": steps,
        "guard": guard_line,
        "card": compact_card,
    }


def run_token_audit(root: Path) -> dict[str, object]:
    """Measure real on-disk startup token sinks vs. routed/sliced token usage."""
    mode = detect_workspace_mode(root)
    agents_path = find_agents_file(root, mode)
    agents_text = agents_path.read_text(encoding="utf-8", errors="replace") if agents_path else ""

    startup_files: list[Path] = []
    if agents_path:
        startup_files.append(agents_path)
    for rel in ("data/rules/CORE.md", "MASTER_HANDOFF.md", "magi_1/MASTER_HANDOFF.md"):
        candidate = root / rel
        if candidate.is_file():
            startup_files.append(candidate)

    file_breakdown: dict[str, dict[str, int]] = {}
    raw_file_bytes = 0
    raw_file_tokens = 0
    for path in startup_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        b_len = len(text.encode("utf-8"))
        t_len = estimate_tokens(text)
        rel_name = str(path.relative_to(root))
        file_breakdown[rel_name] = {"bytes": b_len, "tokens": t_len}
        raw_file_bytes += b_len
        raw_file_tokens += t_len

    raw_room = fetch_live_room(root, mode, limit=10)
    room_stats = compress_room_output(raw_room)
    slice_stats = slice_agents_markdown(agents_text, topic="essentials", max_tokens=450)
    route_stats = build_micro_workflow("save token budget in magi_1", root, tier="low")

    total_raw_tokens = raw_file_tokens + int(room_stats["raw_tokens"])
    total_routed_tokens = (
        int(slice_stats["slice_tokens"])
        + int(room_stats["compact_tokens"])
        + int(route_stats["card_tokens"])
    )
    overall_savings_pct = (
        round((1.0 - (total_routed_tokens / max(1, total_raw_tokens))) * 100.0, 2)
        if total_raw_tokens > 0
        else 0.0
    )

    return {
        "workspace_root": str(root),
        "mode": mode,
        "startup_files": file_breakdown,
        "raw_startup_bytes": raw_file_bytes + int(room_stats["raw_bytes"]),
        "raw_startup_tokens": total_raw_tokens,
        "routed_tokens": total_routed_tokens,
        "overall_savings_pct": max(0.0, overall_savings_pct),
        "agents_slice_savings_pct": slice_stats["savings_pct"],
        "bus_compact_savings_pct": room_stats["savings_pct"],
        "route_card_tokens": route_stats["card_tokens"],
    }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI parser with 4 focused subcommands."""
    parser = argparse.ArgumentParser(
        prog="token_router.py",
        description="Deterministic token-saving router, AGENTS.md slicer, and bus compressor.",
    )
    parser.add_argument("--root", default=None, help="Workspace root directory (auto-detected if omitted).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_slice = sub.add_parser("agents-slice", help="Extract only the relevant topic section(s) of AGENTS.md.")
    p_slice.add_argument("--topic", default="essentials", help="Topic name or 'all' for section index.")
    p_slice.add_argument("--max-tokens", type=int, default=650, help="Hard token ceiling for the slice.")

    p_bus = sub.add_parser("bus-compact", help="Compress magi.py room output into 1-line headers.")
    p_bus.add_argument("--limit", type=int, default=10, help="Number of recent room messages to compact.")

    p_route = sub.add_parser("route", help="Route a raw user prompt into a <=250-token 3-step micro-workflow.")
    p_route.add_argument("--prompt", required=True, help="Raw user message (typo-tolerant).")
    p_route.add_argument("--tier", choices=("local", "low", "standard"), default="low", help="Target model tier.")

    sub.add_parser("audit", help="Measure real raw vs. routed token counts on disk.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the requested token-saving subcommand."""
    args = build_parser().parse_args(argv)
    root = resolve_root(args.root)
    mode = detect_workspace_mode(root)

    if args.command == "agents-slice":
        agents_path = find_agents_file(root, mode)
        text = agents_path.read_text(encoding="utf-8", errors="replace") if agents_path else ""
        result = slice_agents_markdown(text, topic=args.topic, max_tokens=args.max_tokens)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"# [AGENTS SLICE: {result['topic']} | {result['slice_tokens']}/{result['full_tokens']} tok | -{result['savings_pct']}%]")
            print(result["content"])
        return 0

    if args.command == "bus-compact":
        raw_room = fetch_live_room(root, mode, limit=args.limit)
        result = compress_room_output(raw_room)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"# [BUS COMPACT: {result['compact_tokens']}/{result['raw_tokens']} tok | -{result['savings_pct']}%]")
            print(result["content"])
        return 0

    if args.command == "route":
        result = build_micro_workflow(args.prompt, root, tier=args.tier)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(result["card"])
        return 0

    if args.command == "audit":
        result = run_token_audit(root)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"Workspace: {result['workspace_root']} (mode={result['mode']})")
            print(f"Raw startup:    {result['raw_startup_tokens']} tok ({result['raw_startup_bytes']} B)")
            print(f"Routed startup: {result['routed_tokens']} tok (route card={result['route_card_tokens']} tok)")
            print(f"Real savings:   -{result['overall_savings_pct']}% overall | -{result['agents_slice_savings_pct']}% AGENTS.md | -{result['bus_compact_savings_pct']}% bus")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
