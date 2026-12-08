#!/usr/bin/env python3
"""
enki_repo_map.py — Personalized PageRank AST Repo-Map & Focused Hunk-Slice Packer.

Purpose:
    Dumping whole Python files (8,000-40,000 tokens) into lower-tier cloud models
    (Flash, Haiku, Mini, Grok-Fast) or Fedora-floor local swarm models (<= 0.6B,
    <= 1536 MiB RAM) causes lost-in-the-middle drift and broken edits.

    Inspired by Aider's Repo-Map and SWE-agent's bounded ACI viewer, this pure-stdlib
    module builds a fast import/symbol graph over a scoped workspace directory, runs
    12 iterations of Personalized PageRank (d=0.85) biased toward target files or
    query keywords, and packs a strict <= 600-1000 token Two-Tier Context Pack:

      - Tier A (~35% budget): Top-ranked AST skeletons (class/def signatures + Lstart-Lend).
      - Tier B (~65% budget): Exact L<n>: source slice for the top matched symbol/target.

    Always reports real raw-file tokens vs. packed tokens with zero fabricated metrics.

Compatibility:
    - Python 3.9+ pure standard library (zero third-party dependencies).
    - Works identically in MAGI_0 (TWU_LLC), MAGI_1 (magi_pact), and generic Python repos.
    - Fedora-floor safe: skips archive/.git/__pycache__/.venv and caps scan count.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

# Conservative token estimator (~4 chars/token).
CHARS_PER_TOKEN: int = 4

# Directories never scanned by the repo-map to stay fast (<150ms) and noise-free.
SKIP_DIRS: set[str] = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "archive",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}


def estimate_tokens(text: str) -> int:
    """Estimate token count conservatively from character length (chars // 4)."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def discover_python_files(
    root: Path,
    scope: str | None = None,
    max_files: int = 120,
    priority_terms: Sequence[str] | None = None,
) -> list[Path]:
    """
    Collect Python source files under ``root`` (or ``root / scope``) while skipping
    noisy/archive folders. In large repositories (1,000+ scripts), files whose
    name matches ``priority_terms`` (targets or query keywords) are ALWAYS included
    first before filling remaining slots up to ``max_files``.
    """
    base = (root / scope).resolve() if scope else root.resolve()
    if not base.exists():
        return []

    terms = [t.lower() for t in (priority_terms or []) if len(t) >= 3]
    priority_hits: list[Path] = []
    other_hits: list[Path] = []
    seen: set[Path] = set()

    def _walk(directory: Path) -> None:
        # Allow scanning full directory entries to catch priority matches,
        # while capping non-priority collection cleanly.
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (p.is_dir(), p.name))
        except OSError:
            return
        for entry in entries:
            if entry.is_dir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                _walk(entry)
            elif entry.is_file() and entry.suffix == ".py":
                if entry in seen:
                    continue
                seen.add(entry)
                name_low = entry.name.lower()
                if terms and any(t in name_low for t in terms):
                    priority_hits.append(entry)
                elif len(other_hits) < max_files:
                    other_hits.append(entry)

    # If scanning a large repo root with no explicit scope, prioritize core code dirs first.
    if not scope:
        priority_dirs = [base / d for d in ("pact", "magi_1", "scripts", "tests") if (base / d).is_dir()]
        if priority_dirs:
            for pdir in priority_dirs:
                _walk(pdir)
            combined = priority_hits[:max_files]
            if len(combined) < max_files:
                combined.extend(other_hits[: max_files - len(combined)])
            return combined

    _walk(base)
    combined = priority_hits[:max_files]
    if len(combined) < max_files:
        combined.extend(other_hits[: max_files - len(combined)])
    return combined


def extract_ast_metadata(path: Path) -> dict[str, object]:
    """
    Parse a Python file with ``ast.parse`` and extract:
      - ``symbols``: list of ``(name, signature, start_line, end_line)``
      - ``imports``: set of imported module stems for graph edges
      - ``raw_tokens``: exact estimated token count of the full file on disk
    """
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"symbols": [], "imports": set(), "raw_tokens": 0, "lines": []}

    lines = source.splitlines()
    raw_tokens = estimate_tokens(source)
    symbols: list[tuple[str, str, int, int]] = []
    imports: set[str] = set()

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {"symbols": [], "imports": set(), "raw_tokens": raw_tokens, "lines": lines}

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.add(node.module.split(".")[-1])
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ClassDef):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            symbols.append((node.name, f"class {node.name} (L{node.lineno}-L{end_ln})", node.lineno, end_ln))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            arg_names = [a.arg for a in node.args.args[:5]]
            suffix = ", ..." if len(node.args.args) > 5 else ""
            sig = f"def {node.name}({', '.join(arg_names)}{suffix}) (L{node.lineno}-L{end_ln})"
            symbols.append((node.name, sig, node.lineno, end_ln))

    return {
        "symbols": symbols,
        "imports": imports,
        "raw_tokens": raw_tokens,
        "lines": lines,
    }


def personalized_pagerank(
    nodes: Sequence[str],
    edges: dict[str, set[str]],
    seed_weights: dict[str, float],
    damping: float = 0.85,
    iterations: int = 12,
) -> dict[str, float]:
    """
    Pure-stdlib power-iteration Personalized PageRank (12 iterations, d=0.85).
    Biases rank toward files matching the user's target files or query keywords.
    """
    if not nodes:
        return {}

    n = len(nodes)
    total_seed = sum(seed_weights.values())
    if total_seed > 0.0:
        personalization = {node: seed_weights.get(node, 0.0) / total_seed for node in nodes}
    else:
        personalization = {node: 1.0 / n for node in nodes}

    ranks = dict(personalization)
    for _ in range(iterations):
        new_ranks: dict[str, float] = {node: (1.0 - damping) * personalization[node] for node in nodes}
        dangling_sum = 0.0
        for src in nodes:
            targets = edges.get(src, set())
            if not targets:
                dangling_sum += ranks[src]
            else:
                share = damping * ranks[src] / len(targets)
                for dst in targets:
                    if dst in new_ranks:
                        new_ranks[dst] += share
        if dangling_sum > 0.0:
            for node in nodes:
                new_ranks[node] += damping * dangling_sum * personalization[node]
        ranks = new_ranks

    return ranks


def build_repo_map_pack(
    root: Path,
    query: str = "",
    target_files: Sequence[str] | None = None,
    scope: str | None = None,
    max_tokens: int = 750,
    max_files: int = 120,
) -> dict[str, object]:
    """
    Build a strict Two-Tier Context Pack (Tier A Repo-Map + Tier B Focused Symbol Slice)
    capped to ``max_tokens`` and measure exact raw-vs-packed token savings.
    """
    resolved_root = root.resolve()
    query_tokens = [tok for tok in re.findall(r"[a-zA-Z0-9_]{3,}", query.lower())]
    priority_terms = list(target_files or []) + query_tokens
    py_files = discover_python_files(resolved_root, scope=scope, max_files=max_files, priority_terms=priority_terms)
    if not py_files:
        return {
            "files_scanned": 0,
            "raw_tokens": 0,
            "packed_tokens": 0,
            "savings_pct": 0.0,
            "top_files": [],
            "content": "(no Python files found)",
        }

    # Index relative paths and module stems for directed import graph edges.
    rel_map: dict[str, Path] = {}
    stem_to_rel: dict[str, list[str]] = defaultdict(list)
    meta_by_rel: dict[str, dict[str, object]] = {}

    for path in py_files:
        rel = path.resolve().relative_to(resolved_root).as_posix()
        rel_map[rel] = path
        stem_to_rel[path.stem].append(rel)
        meta_by_rel[rel] = extract_ast_metadata(path)

    nodes = sorted(rel_map.keys())
    edges: dict[str, set[str]] = defaultdict(set)
    for rel in nodes:
        imports = meta_by_rel[rel]["imports"]
        assert isinstance(imports, set)
        for imp in imports:
            for dst in stem_to_rel.get(imp, []):
                if dst != rel:
                    edges[rel].add(dst)

    # Build Personalized PageRank seed vector from explicit targets + query tokens.
    query_tokens = [tok for tok in re.findall(r"[a-zA-Z0-9_]{3,}", query.lower())]
    target_set = {t.lower() for t in (target_files or [])}
    seed_weights: dict[str, float] = {}

    for rel in nodes:
        score = 0.0
        rel_low = rel.lower()
        for t in target_set:
            if t in rel_low:
                score += 5.0
        if query_tokens:
            # Match against file path and symbol names.
            sym_names = " ".join(s[0].lower() for s in meta_by_rel[rel]["symbols"])  # type: ignore[index]
            for qt in query_tokens:
                if qt in rel_low:
                    score += 2.0
                if qt in sym_names:
                    score += 1.5
        if score > 0.0:
            seed_weights[rel] = score

    ranks = personalized_pagerank(nodes, edges, seed_weights)
    ranked_files = sorted(nodes, key=lambda r: (-ranks.get(r, 0.0), r))

    # Tier A (~35% budget): Compact AST Repo-Map of top-ranked files.
    tier_a_budget_chars = max(280, int(max_tokens * 0.35) * CHARS_PER_TOKEN)
    tier_a_lines: list[str] = ["# TIER A: AST REPO-MAP (Personalized PageRank)"]
    used_a = len(tier_a_lines[0])
    top_included: list[str] = []

    for rel in ranked_files[:15]:
        symbols = meta_by_rel[rel]["symbols"]
        assert isinstance(symbols, list)
        sig_preview = "; ".join(s[1] for s in symbols[:6]) if symbols else "(module script)"
        entry_line = f"- {rel}: {sig_preview}"
        if used_a + len(entry_line) + 1 > tier_a_budget_chars:
            break
        tier_a_lines.append(entry_line)
        used_a += len(entry_line) + 1
        top_included.append(rel)

    # Tier B (~65% budget): Focused L<n>: symbol slice from the #1 ranked file.
    tier_b_budget_chars = max(360, int(max_tokens * 0.65) * CHARS_PER_TOKEN)
    tier_b_lines: list[str] = ["# TIER B: FOCUSED SYMBOL SLICE"]
    top_file = ranked_files[0]
    top_meta = meta_by_rel[top_file]
    top_lines: list[str] = top_meta["lines"]  # type: ignore[assignment]
    top_symbols: list[tuple[str, str, int, int]] = top_meta["symbols"]  # type: ignore[assignment]

    # Pick the best matching symbol in the #1 file, or fall back to top 25 lines.
    chosen_sym: tuple[str, str, int, int] | None = None
    if top_symbols and query_tokens:
        for sym in top_symbols:
            if any(qt in sym[0].lower() for qt in query_tokens):
                chosen_sym = sym
                break
    if chosen_sym is None and top_symbols:
        chosen_sym = top_symbols[0]

    if chosen_sym:
        _name, sig, start_ln, end_ln = chosen_sym
        tier_b_lines.append(f"## {top_file} :: {sig}")
        slice_start = max(1, start_ln)
        slice_end = min(len(top_lines), end_ln)
    else:
        tier_b_lines.append(f"## {top_file} (L1-L25)")
        slice_start = 1
        slice_end = min(len(top_lines), 25)

    used_b = sum(len(x) + 1 for x in tier_b_lines)
    for ln in range(slice_start, slice_end + 1):
        code_line = f"L{ln}: {top_lines[ln - 1]}"
        if used_b + len(code_line) + 32 > tier_b_budget_chars:
            tier_b_lines.append(f"... [L{ln}-L{slice_end} omitted to hold token budget]")
            break
        tier_b_lines.append(code_line)
        used_b += len(code_line) + 1

    content = "\n".join(tier_a_lines) + "\n\n" + "\n".join(tier_b_lines)
    packed_tokens = estimate_tokens(content)

    # Real raw-file token comparison: sum of full tokens of the top-included files.
    compared_files = top_included if top_included else [top_file]
    raw_tokens = sum(int(meta_by_rel[f]["raw_tokens"]) for f in compared_files)
    savings_pct = round((1.0 - (packed_tokens / max(1, raw_tokens))) * 100.0, 2) if raw_tokens > 0 else 0.0

    return {
        "files_scanned": len(py_files),
        "compared_files": compared_files,
        "raw_tokens": raw_tokens,
        "packed_tokens": packed_tokens,
        "savings_pct": max(0.0, savings_pct),
        "top_files": ranked_files[:5],
        "content": content,
    }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI parser for AST Repo-Map & Focused Hunk-Slice Packer."""
    parser = argparse.ArgumentParser(
        prog="enki_repo_map.py",
        description="Personalized PageRank AST Repo-Map & Focused Symbol Slice Packer for lower-tier Magi.",
    )
    parser.add_argument("--root", default=None, help="Workspace root directory (defaults to cwd).")
    parser.add_argument("--scope", default=None, help="Optional relative subdirectory to scan (e.g. pact, scripts).")
    parser.add_argument("--query", default="", help="Keywords/symbols to bias Personalized PageRank.")
    parser.add_argument("--target", action="append", default=[], help="Explicit target filename(s) to prioritize.")
    parser.add_argument("--max-tokens", type=int, default=750, help="Hard token ceiling (600 local / 1000 low-tier).")
    parser.add_argument("--max-files", type=int, default=120, help="Max Python files to scan for speed.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI entrypoint."""
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else Path.cwd().resolve()
    result = build_repo_map_pack(
        root=root,
        query=args.query,
        target_files=args.target,
        scope=args.scope,
        max_tokens=args.max_tokens,
        max_files=args.max_files,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"# [REPO-MAP PACK: {result['packed_tokens']}/{result['raw_tokens']} tok | "
            f"-{result['savings_pct']}% | scanned={result['files_scanned']} files]"
        )
        print(result["content"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
