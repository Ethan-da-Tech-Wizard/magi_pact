# Choosing Your Route: `MAGI_0` (Solo Self-Fleet) vs `MAGI_1` (Multi-Human Team + Self)

MAGI Pact gives you **two first-class routes** in one repository, backed by the same zero-dependency Python core and real, permissively-licensed open-source tools (`ripgrep`, `tach`, `just`, `uvx`, `bubblewrap`, and the official `@modelcontextprotocol/server-filesystem`).

---

## Side-by-Side Comparison

| Dimension | Route A: `MAGI_0` (Solo Self-Fleet) | Route B: `MAGI_1` (Multi-Human Team + Self — Fancy Route) |
| :--- | :--- | :--- |
| **Best for** | **1 human** running 2–32 parallel AI coding agents (Claude Code, Codex, Gemini CLI, local models) | **2+ humans AND their AI agents** collaborating across laptops/machines (also works great solo when you want the full UI!) |
| **Seat capacity** | Up to 32 first-come, first-served seats | Unlimited human + AI seats across machines |
| **Collaboration model** | Fast local seat claims, shared room, non-file resource locks | Cross-machine Git / Syncthing / Tailscale / WireGuard sync + **candidate diff lanes** when edits overlap |
| **Dashboard** | Lightweight local Herder status view (`127.0.0.1`) | Full interactive **Herder GUI** (`127.0.0.1`) with live seat roster, candidate lane diff review, and room feed |
| **MCP & FSMCP** | `magi_0/fsmcp_server.py` + official `@modelcontextprotocol/server-filesystem` | `magi_1/mcp_server.py` + official `@modelcontextprotocol/server-filesystem` |
| **DDD Enforcement** | `tach.toml` (`uvx tach check`) + stdlib AST fallback | `tach.toml` (`uvx tach check`) + stdlib AST fallback + cross-team boundary checks |
| **Scripting & Sandbox** | Typed `justfile` + Linux `bwrap` kernel sandbox | Typed `justfile` + Linux `bwrap` kernel sandbox |

---

## 1-Command Setup for Either Route

### Route A — Set Up `MAGI_0` (Solo Self-Fleet)

```bash
python3 scripts/magi_setup.py --route magi_0 --target .
```

### Route B — Set Up `MAGI_1` (Multi-Human Team + Self Fancy Route)

```bash
python3 scripts/magi_setup.py --route magi_1 --target .
```

Both commands safely generate (never overwriting existing files unless `--force` is passed):
- `.mcp.json` — Ready for Claude Code, Cursor, Gemini CLI, Codex, and Antigravity.
- `tach.toml` — Rust-backed DDD Bounded Context boundary rules (`uvx tach check`).
- `justfile` — Typed, discoverable command book (`just --list`) so agents stop hallucinating raw shell commands.
- `.magi_route.json` — Route metadata and quickstart commands.

---

## Open-Source Toolchain & Verified Licenses

Instead of reinventing every layer from scratch, `pact/oss_toolchain.py` integrates battle-tested open-source tools with automatic host detection and offline stdlib fallbacks:

| Tool | Role in MAGI Pact | Verified SPDX License | Runner |
| :--- | :--- | :--- | :--- |
| **ripgrep (`rg`)** | Fast `.gitignore`-aware regex search for FSMCP | `MIT OR Unlicense` | Native binary |
| **ast-grep (`sg`)** | Tree-sitter structural AST search & refactoring | `MIT` | `sg` or `npx @ast-grep/cli` |
| **@modelcontextprotocol/server-filesystem** | Official MCP Filesystem Server with strict directory roots | `MIT` | `npx -y` |
| **tach** | Rust-backed Python DDD Bounded Context enforcer | `MIT` | `tach` or `uvx tach` |
| **import-linter** | Declarative Python architectural contract verifier | `BSD-2-Clause` | `uvx --from import-linter` |
| **dependency-cruiser** | JS/TS DDD module boundary verifier | `MIT` | `npx -y dependency-cruiser` |
| **ruff** | Sub-second Python linter & formatter | `MIT` | `ruff` or `uvx ruff` |
| **just** | Typed, discoverable `justfile` command runner | `CC0-1.0` | Native binary |
| **uv / uvx** | Zero-install ephemeral Python tool runner | `MIT OR Apache-2.0` | Native binary |
| **bubblewrap (`bwrap`)** | Linux kernel namespace sandbox hiding `~/.ssh` & network | `LGPL-2.0-or-later` | Native binary |

Run `python3 pact/oss_toolchain.py detect` at any time to see which tools are installed natively vs. ephemeral-ready via `uvx` / `npx` on your machine.
