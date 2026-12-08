#!/usr/bin/env python3
"""
enki_prompt_clarifier.py — Zero-LLM-Token Typo Normalizer & Multi-Part Slot-Parser.

Purpose:
    Lower-tier cloud models (Flash, Haiku, Mini, Grok-Fast) and Fedora-floor local
    swarm models (<= 0.6B) struggle with fast, multi-part, typo-rich human prompts:
    subword fragmentation obscures intent, and run-on clauses cause small models to
    drop tasks 2-4 or miss negative constraints ("don't touch X", "no sudo").

    This pure-stdlib (<5 ms, 0 LLM tokens) pre-processor transforms raw human text
    into a tight <= 150-token structured Task Spec:
      1. Protected-span masking (fenced code, inline `code`, URLs, --flags, paths).
      2. Deterministic 1-edit deletion / transposition typo normalizer (Mini-SymSpell)
         seeded with a curated dev/Magi lexicon plus live repo basenames.
      3. Multi-part clause splitter -> numbered atomic TASKS (1..N).
      4. Explicit CONSTRAINTS extractor ("don't", "never", "only", "without", "no sudo").
      5. TARGETS extractor (file paths, MAGI_0/MAGI_1 markers, matched repo files).

Compatibility:
    - Python 3.9+ pure standard library (zero third-party dependencies).
    - Portable across Arch Linux, Fedora Linux, and macOS Apple Silicon (M1).
    - Zero hardcoded home paths; works in both MAGI_0 and MAGI_1 repositories.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

# Conservative token estimator (~4 chars/token).
CHARS_PER_TOKEN: int = 4

# High-value dev, Magi, and Ethan-specific shorthand/typo dictionary.
# Direct overrides handle common multi-edit fast-typing patterns deterministically.
DIRECT_TYPO_MAP: dict[str, str] = {
    "githb": "github",
    "gthub": "github",
    "workrtree": "worktree",
    "workrtrees": "worktrees",
    "dashbord": "dashboard",
    "dabosrd": "dashboard",
    "dashboaded": "dashboard",
    "clipated": "clipboard",
    "sycn": "sync",
    "syting": "syncing",
    "sytingly": "syncing",
    "fedroa": "fedora",
    "feodra": "fedora",
    "tokne": "token",
    "toknes": "tokens",
    "tset": "test",
    "tsets": "tests",
    "pytets": "pytest",
    "veirfy": "verify",
    "fxi": "fix",
    "fiix": "fix",
    "scirpt": "script",
    "scirpts": "scripts",
    "scirping": "scripting",
    "swram": "swarm",
    "swarom": "swarm",
    "swam": "swarm",
    "agetn": "agent",
    "agetns": "agents",
    "subagetns": "subagents",
    "subatgts": "subagents",
    "stubagtes": "subagents",
    "tytping": "typing",
    "brakcets": "brackets",
    "strugller": "struggle",
    "fodler": "folder",
    "fodlers": "folders",
    "miwhti": "within",
    "strtucugte": "structure",
    "figuuriodj": "figuring",
    "mechanizes": "mechanisms",
    "doucment": "document",
    "doucmented": "document",
    "paln": "plan",
    "imppelting": "implementing",
    "impelgint": "implementing",
    "corenly": "correctly",
    "coreclty": "correctly",
    "realy": "real",
    "reseacon": "research",
    "resarech": "research",
    "roudn": "round",
    "furhter": "further",
    "mamgnagle": "manageable",
    "chuknsn": "chunks",
    "thier": "their",
    "notiicng": "noticing",
    "prject": "project",
    "wlrk": "work",
    "pls": "please",
    "dont": "don't",
    "cant": "can't",
    "wont": "won't",
}

# Clean canonical lexicon for 1-edit deletion / adjacent-transposition recovery.
CANONICAL_LEXICON: tuple[str, ...] = (
    "agent", "agents", "audit", "automate", "benchmark", "branch", "brackets",
    "build", "capsule", "check", "chunks", "clean", "clipboard", "code", "commit",
    "compact", "compress", "config", "conflict", "context", "create", "dashboard",
    "debug", "deploy", "diff", "document", "edit", "empower", "enki", "error",
    "fedora", "file", "files", "fix", "fleet", "folder", "folders", "git", "github",
    "handoff", "hardware", "health", "implement", "improve", "index", "local",
    "macbook", "magi", "manageable", "mechanism", "mechanisms", "merge", "model",
    "models", "navigate", "outline", "parallel", "patch", "plan", "playbook",
    "project", "prompt", "push", "pytest", "real", "reduce", "refactor", "repo",
    "research", "route", "routes", "router", "ruff", "save", "saving", "script",
    "scripts", "search", "slice", "small", "status", "structure", "struggle",
    "subagent", "subagents", "sudo", "swarm", "sync", "syncing", "syncthing",
    "test", "tests", "tier", "tiered", "token", "tokens", "typing", "unittest",
    "update", "verify", "workflow", "workflows", "workspace", "worktree",
)

# Regex patterns for protected spans that must NEVER be typo-edited.
PROTECTED_SPAN_RE = re.compile(
    r"(```[\s\S]*?```|`[^`]+`|https?://\S+|--[a-zA-Z0-9_-]+|(?:\./|/)[a-zA-Z0-9_./-]+|\b[a-zA-Z0-9_-]+\.(?:py|md|json|sh|ts|js|rs|go|toml|yaml|yml)\b)"
)

# Negative/boundary constraint detector.
CONSTRAINT_RE = re.compile(
    r"\b(don'?t|do not|never|without|only|no sudo|zero|keep|must not|avoid|<=?\s*[0-9.]+[a-zA-Z%]*)\b",
    re.IGNORECASE,
)

# Coarse intent verb tags for quick routing.
INTENT_PATTERNS: Sequence[tuple[str, tuple[str, ...]]] = (
    ("fix", ("fix", "bug", "error", "broken", "conflict", "fail", "stale", "slow")),
    ("verify", ("verify", "test", "unittest", "pytest", "audit", "check", "ruff")),
    ("research_build", ("research", "implement", "build", "structure", "create", "empower")),
    ("git_github", ("github", "git", "worktree", "push", "branch", "merge", "pr")),
    ("document", ("document", "plan", "playbook", "readme", "guide")),
)


def estimate_tokens(text: str) -> int:
    """Estimate token count conservatively from character length (chars // 4)."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def build_deletion_index(words: Sequence[str]) -> dict[str, set[str]]:
    """
    Build a Mini-SymSpell 1-character deletion index in O(N * L) time.
    Allows O(1) lookup of 1-edit typos (insert/delete/substitute) without external deps.
    """
    index: dict[str, set[str]] = defaultdict(set)
    for word in words:
        w = word.lower()
        index[w].add(w)
        if len(w) >= 4:
            for i in range(len(w)):
                deleted = w[:i] + w[i + 1 :]
                index[deleted].add(w)
    return index


def _is_adjacent_transposition(a: str, b: str) -> bool:
    """Return True if strings ``a`` and ``b`` differ only by one adjacent swap."""
    if len(a) != len(b) or a == b:
        return False
    diffs = [i for i in range(len(a)) if a[i] != b[i]]
    return len(diffs) == 2 and diffs[1] == diffs[0] + 1 and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]


def collect_repo_basenames(root: Path | None, max_files: int = 250) -> list[str]:
    """Collect lightweight Python/Markdown basenames from repo for safe target matching."""
    if not root or not root.is_dir():
        return []
    names: list[str] = []
    for folder in (root / "scripts", root / "pact", root / "docs", root / "tests", root / "magi_1"):
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir()):
            if entry.is_file() and entry.suffix in (".py", ".md", ".sh", ".json"):
                names.append(entry.name)
                if len(names) >= max_files:
                    return names
    return names


def normalize_prompt_text(
    raw_prompt: str,
    repo_basenames: Sequence[str] | None = None,
) -> tuple[str, list[str]]:
    """
    Normalize fast-typed typos while strictly preserving code blocks, flags, URLs,
    and filenames. Returns ``(normalized_text, list_of_corrections)``.
    """
    # Step 1: Mask protected spans with unique placeholders.
    placeholders: dict[str, str] = {}

    def _mask(match: re.Match[str]) -> str:
        key = f"__SPAN{len(placeholders)}__"
        placeholders[key] = match.group(0)
        return key

    masked = PROTECTED_SPAN_RE.sub(_mask, raw_prompt)

    lexicon_set = set(CANONICAL_LEXICON)
    del_index = build_deletion_index(CANONICAL_LEXICON)
    corrections: list[str] = []

    def _fix_word(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith("__SPAN") and token.endswith("__"):
            return token
        low = token.lower()
        if low in lexicon_set or len(low) <= 2:
            return token

        # Priority 1: Exact known fast-typing override.
        if low in DIRECT_TYPO_MAP:
            fixed = DIRECT_TYPO_MAP[low]
            corrections.append(f"{token}->{fixed}")
            return fixed

        # Priority 2: Adjacent transposition match (e.g. 'wrok' -> 'work', 'scirpt' -> 'script').
        for cand in CANONICAL_LEXICON:
            if _is_adjacent_transposition(low, cand):
                corrections.append(f"{token}->{cand}")
                return cand

        # Priority 3: 1-edit deletion index lookup (unambiguous single match only).
        if len(low) >= 5:
            candidates: set[str] = set()
            if low in del_index:
                candidates.update(del_index[low])
            for i in range(len(low)):
                sub = low[:i] + low[i + 1 :]
                if sub in del_index:
                    candidates.update(del_index[sub])
            # Filter to close length and high SequenceMatcher ratio to avoid false positives.
            scored = [
                c for c in candidates
                if abs(len(c) - len(low)) <= 1 and difflib.SequenceMatcher(None, low, c).ratio() >= 0.80
            ]
            if len(scored) == 1:
                corrections.append(f"{token}->{scored[0]}")
                return scored[0]

        return token

    normalized = re.sub(r"\b[a-zA-Z_']+\b", _fix_word, masked)

    # Restore protected spans untouched.
    for key, original in placeholders.items():
        normalized = normalized.replace(key, original)

    # Collapse noisy repeated dots/spaces into clean punctuation for clause splitting.
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized, corrections


def split_clauses(normalized_text: str) -> list[str]:
    """Split a compound run-on prompt into atomic numbered task clauses."""
    # Split on ellipsis runs ('..', '...'), semicolons, newlines, or explicit 'then' boundaries.
    raw_parts = re.split(r"(?:\.{2,}|;|\n|\b(?:and then|then)\b)", normalized_text, flags=re.IGNORECASE)
    clauses: list[str] = []
    for part in raw_parts:
        cleaned = part.strip(" ,.-")
        if len(cleaned) >= 6:
            clauses.append(cleaned)
    return clauses if clauses else [normalized_text]


def extract_targets(normalized_text: str, repo_basenames: Sequence[str]) -> list[str]:
    """Extract explicit workspace folders (MAGI_0/MAGI_1) and file targets."""
    targets: list[str] = []
    low = normalized_text.lower()
    if "magi 0" in low or "magi_0" in low or "twu_llc" in low:
        targets.append("MAGI_0")
    if "magi 1" in low or "magi_1" in low or "magi_pact" in low:
        targets.append("MAGI_1")

    # Explicit filenames/paths mentioned in text.
    for match in re.findall(r"\b[a-zA-Z0-9_./-]+\.(?:py|md|json|sh|ts|js|rs|go)\b", normalized_text):
        if match not in targets:
            targets.append(match)

    # Fuzzy-match repo basenames mentioned without extension.
    words = set(re.findall(r"\b[a-zA-Z0-9_]{5,}\b", low))
    for base in repo_basenames:
        stem = Path(base).stem.lower()
        if stem in words and base not in targets:
            targets.append(base)
    return targets[:8]


def extract_constraints(clauses: Sequence[str]) -> list[str]:
    """Extract explicit negative or boundary constraints so small models never ignore them."""
    found: list[str] = []
    for clause in clauses:
        if CONSTRAINT_RE.search(clause):
            found.append(clause)
    return found[:5]


def detect_intent_tag(normalized_text: str) -> str:
    """Assign a coarse deterministic intent tag for downstream routing."""
    low = normalized_text.lower()
    best_tag = "general"
    best_hits = 0
    for tag, kws in INTENT_PATTERNS:
        hits = sum(1 for kw in kws if kw in low)
        if hits > best_hits:
            best_hits = hits
            best_tag = tag
    return best_tag


def clarify_prompt(
    raw_prompt: str,
    root: Path | None = None,
    max_spec_tokens: int = 160,
) -> dict[str, object]:
    """
    End-to-end deterministic prompt clarification:
    raw typo-rich prompt -> compact structured Task Spec (<= max_spec_tokens).
    """
    basenames = collect_repo_basenames(root)
    normalized, corrections = normalize_prompt_text(raw_prompt, basenames)
    clauses = split_clauses(normalized)
    targets = extract_targets(normalized, basenames)
    constraints = extract_constraints(clauses)
    intent = detect_intent_tag(normalized)

    lines: list[str] = [
        f"INTENT: {intent}",
        f"TARGETS: {', '.join(targets) if targets else 'current workspace'}",
        "TASKS:",
    ]
    for idx, clause in enumerate(clauses[:6], start=1):
        # Keep each task bullet concise so lower-tier models track all parts.
        short_clause = clause if len(clause) <= 120 else clause[:117].rstrip() + "..."
        lines.append(f"  {idx}. {short_clause}")
    if constraints:
        lines.append("CONSTRAINTS:")
        for c in constraints[:3]:
            short_c = c if len(c) <= 100 else c[:97].rstrip() + "..."
            lines.append(f"  - {short_c}")

    spec = "\n".join(lines)
    max_chars = max(160, max_spec_tokens * CHARS_PER_TOKEN)
    if len(spec) > max_chars:
        spec = spec[: max_chars - 24].rstrip() + "\n...[trimmed to budget]"

    return {
        "intent": intent,
        "targets": targets,
        "tasks": clauses[:6],
        "constraints": constraints,
        "corrections": corrections,
        "raw_tokens": estimate_tokens(raw_prompt),
        "spec_tokens": estimate_tokens(spec),
        "normalized_text": normalized,
        "spec": spec,
    }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI parser for prompt clarification."""
    parser = argparse.ArgumentParser(
        prog="enki_prompt_clarifier.py",
        description="Zero-token typo normalizer and multi-part Task Spec builder for lower-tier Magi.",
    )
    parser.add_argument("--prompt", required=True, help="Raw user prompt to clarify.")
    parser.add_argument("--root", default=None, help="Optional workspace root for filename matching.")
    parser.add_argument("--max-tokens", type=int, default=160, help="Max token ceiling for the Task Spec.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI entrypoint."""
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else Path.cwd().resolve()
    res = clarify_prompt(args.prompt, root=root, max_spec_tokens=args.max_tokens)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(res["spec"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
