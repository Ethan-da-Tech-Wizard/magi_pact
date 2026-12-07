# Open-Source Ecosystem Integrations (MAGI_0 & MAGI_1)

Magi Pact's core stays **100% zero-dependency Python 3 stdlib** so any machine can run it in seconds. Instead of reinventing solved problems from scratch, `MAGI_0` (solo / personal fleet) and `MAGI_1` (team + solo rooms) automatically detect and pair with verified **MIT / Apache-2.0 / BSD / Unlicense** open-source tools when installed on `PATH`.

---

## Verified Open-Source Pairings (Audited 2026-12-07)

| Layer | Open-Source Tool | Upstream License | How Magi Pact Pairs With It |
| --- | --- | --- | --- |
| **Filesystem MCP (FSMCP)** | [`@modelcontextprotocol/server-filesystem`](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem) & MCP `2026-07-28` Spec | `MIT` / `Apache-2.0` | `magi_0/fsmcp_server.py` follows the official filesystem tool contract (`read_file`, `write_file`, `edit_file`, `list_directory`, `directory_tree`, `search_files`, `get_file_info`), adds CLI-jailed roots (`--allowed-dir`, `--read-only`), and layers MAGI claim-gating + DDD ACL enforcement on top. |
| **Fast Code Search** | [`BurntSushi/ripgrep`](https://github.com/BurntSushi/ripgrep) (`rg`) | `Unlicense OR MIT` | Automatically used by `fsmcp_server.py` (`fs_search_files`) when `rg` is on `PATH`, with pure-Python stdlib fallback. |
| **Git Worktrees for Agents** | [`max-sixty/worktrunk`](https://github.com/max-sixty/worktrunk) (`wt`) | `Apache-2.0` | Automates per-seat `git worktree` creation/teardown alongside `magi.py claim` so parallel agents never share a working tree. |
| **DDD Boundary Enforcement** | [`tach-org/tach`](https://github.com/tach-org/tach) & [`import-linter`](https://github.com/import-linter/import-linter) | `MIT` / `BSD-2-Clause` | Pairs with `magi_0/ddd_engine.py` (`magi_ddd.json`) to enforce bounded-context import contracts in Rust/Python CI. |
| **Structural AST Linting** | [`ast-grep/ast-grep`](https://github.com/ast-grep/ast-grep) (`sg`) & [`tree-sitter`](https://github.com/tree-sitter/tree-sitter) | `MIT` | Optional structural AST lint/rewrite complement to stdlib AST checks. |
| **Task & Tool Runner** | [`jdx/mise`](https://github.com/jdx/mise) & [`astral-sh/uv`](https://github.com/astral-sh/uv) | `MIT` / `MIT OR Apache-2.0` | Optional `magi_0/mise.toml` wraps `sit`, `check`, `ddd-check`, `fsmcp`, and `herder`; `uvx` enables zero-install CLI launch. |
| **Git-Backed Task Graph** | [`gastownhall/beads`](https://github.com/gastownhall/beads) | `MIT` | Optional dependency-aware task graph that complements MAGI seat claims and handoffs. |
| **OS Sandbox (External Binary Only)** | [`containers/bubblewrap`](https://github.com/containers/bubblewrap) (`bwrap`) | `LGPL-2.1` (system binary) | Invoked **only as an optional external system binary** by `magi_0/script_runner.py` (`--unshare-net`, read-only `/usr`) — never bundled. |

---

## License Compliance Notes

- Magi Pact itself is dual-licensed **`MIT OR Apache-2.0`**.
- Tools with non-OSI riders (e.g., `mcp_agent_mail` with its OpenAI/Anthropic rider) are **explicitly excluded** and never adopted or bundled.
- Optional LGPL/GPL system utilities (`bwrap`, `serena`) are never vendored; they are invoked strictly as external user-installed binaries if present.

---

## Choosing Your Route: `MAGI_0` vs `MAGI_1`

| Route | Best For | Key Capabilities |
| --- | --- | --- |
| **`magi_0/` (Solo / Personal Fleet)** | Working with **yourself** across 1+ of your own machines (Claude Code + Codex + Gemini CLI + local models) | 32 fixed seats (`1–32`), conflict-free per-seat dirs, `fsmcp_server.py` (claim-gated + DDD-enforced FSMCP), `ddd_engine.py`, `script_runner.py` (`bwrap`-sandboxable recipes), `mise.toml`, Herder GUI (`127.0.0.1:8780`), `check_magi0.py`. |
| **`magi_1/` (Multiplayer Team + Solo)** | Working with **other people and their AIs** (and yourself) across machines | Everything in `magi_0` **plus** unlimited `<handle>-<N>` seats, 1-command `tap_in.py` onboarding, untrusted-peer allowlists, mandatory `plans/`, zero-overwrite `candidates/` merge lanes, `branch`/`pr-ready` GitHub Flow, YARA threat gate, and Herder GUI (`127.0.0.1:8781`). |
