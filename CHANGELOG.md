# Changelog

All notable changes to **MAGI Pact** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Per-Machine Exclusive Resource Leases & Device Pools (`magi_0/magi.py`, `magi_1/magi.py`)**: Added `--local` host-scoped resource keys (`host:<machine>:<key>` for one holder per machine across local DB stacks, booted emulators/simulators, and GPUs), `--any` pool checkout to claim the first free device from a list, and `magi.py lease [--local] [--any] [--wait S] <keys...> -- <command...>` to execute a command with `MAGI_LEASED_RESOURCE` exported and guaranteed auto-release on exit or crash.
- **Non-File Resource & Sequence Coordinator (`pact/resources.py`)**: Atomic `fcntl.flock` + `<git-common-dir>` shared ledger for monotonic sequence allocation (`next-seq` for DB migrations / ADRs), typed logical leases (`port:auto` with live `127.0.0.1` probe, `db`, `schema`, `env`, `lockfile`), cross-worktree `check-conflicts` pre-push/CI gate, `PactHerder` + `pact/cli.py` wiring, and 7th read-only MCP tool `magi_resources` in `magi_1/mcp_server.py`.
- **Executable DDD & Open-Source Interop (`pact/ddd.py`)**: Machine-readable `magi_contexts.json` (`magi_contexts.example.json`), stdlib Python AST cross-context boundary checker, low-token `preflight`, and automatic interop with MIT open-source tools (`tach`, `dependency-cruiser`, `.beads/issues.jsonl`).
- **FSMCP Progressive-Disclosure MCP & Code Mode SDK (`pact/fsmcp.py`, `pact/sdk.py`)**: 4-tool deterministic stdio MCP server (`2025-03-26` + `2026-07-28` `server/discover`) with 6 `magi://` MCP resources, `--export-fs` progressive-disclosure filesystem tree, and `MagiRoom` Python Code Mode SDK (`auto_release=True`).
- **`MAGI_0` Solo Route Parity (`magi_0/`)**: Added 1-command `magi_0/tap_in.py`, zero-dependency read-only `magi_0/mcp_server.py` (4 tools + 4 `magi0://` resources), `claims`/`unclaim`/`room`/`doctor` commands, and `--json` Robot CLI parity across `who`, `claims`, `inbox`, `room`, and `doctor`.
- **Dual-Route Documentation**: Clarified **Route 1 (`magi_0/` — Working with Yourself)** vs **Route 2 (`magi_1/` — Working with Others & Yourself)** in `README.md` and added [`docs/FSMCP_AND_SCRIPTING.md`](docs/FSMCP_AND_SCRIPTING.md).

## [2.2.0] - 2026-12-07

### Added
- **Canonical Native Stdlib MCP Server (`magi_1/mcp_server.py`)**: Unified zero-dependency JSON-RPC 2.0 `stdio` MCP server exposing all 6 read-only MAGI_1 tools (`magi_status`, `magi_who`, `magi_claims`, `magi_check_claim`, `magi_inbox_peek`, `magi_check_static`) with MCP `ToolAnnotations` (`readOnlyHint: true`), strict `additionalProperties: false` schemas, symlink/traversal containment, `--root`/`--room`/`MAGI_ROOM` support, and fail-closed `comms/STOP` enforcement. Retained `magi_1/magi_mcp.py` as a backwards-compatible 4-tool shim.
- **AAIF Agent Skill Bundle**: Added `.agents/skills/magi-pact/SKILL.md` for Claude Code, Codex CLI, Gemini CLI, Antigravity, and Copilot.
- **Domain-Driven Design (DDD) & Worktree Engineering Guides**: Added DDD-to-`MAGI_1` guides and `git worktree` parallel-agent documentation.
- **1-Command Homebrew Install**: Added Homebrew tap install instructions (`brew tap Ethan-da-Tech-Wizard/tap && brew install magi-pact`).

## [2.1.0] - 2026-12-04

### Added
- **Native Git & GitHub Flow Commands (`MAGI_1`)**: Added `magi.py branch <chunk> [--issue N] [--check]` for isolated seat branches and `magi.py pr-ready <chunk> [--issue N] [--out FILE]` for Pull Request readiness checks and structured PR summary generation.
- **GitHub Flow Documentation & CI Template**: Added [`docs/GITHUB_FLOW.md`](docs/GITHUB_FLOW.md), [`magi_1/docs/GIT_AND_GITHUB_WORKFLOW.md`](magi_1/docs/GIT_AND_GITHUB_WORKFLOW.md), and drop-in PR gate workflow [`magi_1/templates/magi-pr-gate.yml`](magi_1/templates/magi-pr-gate.yml).
- **Visual Assets**: Added a real zero-PII Herder GUI screenshot (`docs/assets/herder-gui-preview.png`) and self-contained vector hero banner (`docs/assets/magi-pact-hero.svg`).
- **1-Click GitHub Template Integration**: Linked the live GitHub Template repository (`Ethan-da-Tech-Wizard/magi1-room-template`) directly from `README.md` for instant room creation.

### Changed
- **CI Workflows**: Upgraded GitHub Actions workflow dependencies (Dependabot PRs #1–#4 merged).

## [2.0.0] - 2026-12-03

### Added
- **MAGI_1 (`magi_1/`)**: Standalone multi-human and multi-AI agent coordination platform supporting unlimited seats.
- **MAGI_0 (`magi_0/`)**: Standalone, PII-scrubbed 32-seat personal fleet coordination edition.
- **Collaboration Modes**: Added **Solo** (1 human), **Pair** (2 humans), and **Group** (3+ unlimited) collaboration modes across the MAGI_1 CLI, Herder GUI, and automated tests.
- **Herder GUI**: Live plug-in/plug-out web monitor for MAGI_0 and MAGI_1 featuring an Invite & Access Manager (`invite_only`, allowlist, kick), plans/candidates tracking, `--open` browser auto-launch, and live HTTP E2E tests.
- **1-Command Tap-In Wizard**: Added `tap_in.py` interactive onboarding wizard and Tap-In template for joining MAGI sessions quickly.
- **Inactivity Force-Leave Law**: Automatic 2-hour inactivity seat reclamation for both MAGI_0 and MAGI_1.
- **4-OS Support**: Expanded documentation and HTTPS/TLS setup polish for Linux, macOS, Windows, and Chrome OS.
- **Open-Source Security & Governance Pack**: Added `SECURITY.md`, `CODE_OF_CONDUCT.md`, Dependabot configuration, and GitHub Actions CI workflows for **YARA**, **Bandit** SAST, **CodeQL**, and **Gitleaks** secret scanning.

### Security
- Hardened MAGI_1 and MAGI_0 Herder GUIs with default loopback **HTTPS/TLS 1.2+** (`--https`), strict HTTP security headers, and YARA scanning gates.
- Added per-session `X-Herder-Token` **CSRF protection**, read-only mode hardening, and invite-only allowlist/kick enforcement.
- Hardened MAGI_1 and MAGI_0 security gates, documentation, and stress tests, and scrubbed all PII across standalone distributions.

## [1.0.0] - 2026-11-18

### Added
- **Legacy v1 `pact/` Package**: Serverless, decentralized 32-seat multi-agent consensus bus and message exchange with `magi` and `magi-pact` CLI entry points.
- **Multi-Device Mesh Docs**: Added the Node Slot Mesh Manual for multi-device P2P and cellular sync alongside comprehensive architectural documentation.
- **Tooling & Runtimes**: Included Go and Lua trajectory engines, web runtime module, dataset splitting/deduplication utilities, and verified regression test suite.

### Fixed
- Serialized herder seat, claim, and training slot read-modify-write operations with `flock` and ignored `.lock` sidecar files under `board/`.
- Fixed `FirmwareSafetyGate` pattern matching, `compiler_harness` timeout failure receipts, `reconcile_mesh_shards` return keys, `splits.py` overlap/SHA-256 metrics, and Lua read-only proxy metamethod closures.
- Removed tracked live coordination state, neutralized local paths, and replaced contact addresses with GitHub Issues and private vulnerability reporting.

[2.2.0]: https://github.com/Ethan-da-Tech-Wizard/magi_pact/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/Ethan-da-Tech-Wizard/magi_pact/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Ethan-da-Tech-Wizard/magi_pact/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/Ethan-da-Tech-Wizard/magi_pact/releases/tag/v1.0.0
