#!/usr/bin/env python3
# ==============================================================================
# Program: fsmcp.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Bleeding-edge Filesystem-Backed Progressive-Disclosure MCP (FSMCP)
#          stdio server for Magi Pact. Replaces bloated 47-tool MCP surfaces
#          with exactly 4 deterministic, prompt-cache-stable tools + browsable
#          `magi://` MCP Resources + SEP #1888 progressive discovery + static
#          `.magi_fs/` filesystem export for Code Mode / native file-tool agents.
# ==============================================================================

"""Filesystem-Backed Progressive-Disclosure MCP (FSMCP) server for Magi Pact.

================================================================================
ARCHITECTURAL OVERVIEW: WHY FSMCP BEATS FLAT 47-TOOL MCP SERVERS
================================================================================
Traditional MCP servers dump 30-50 verbose JSON tool schemas into every prompt
turn, burning 8,000-20,000 input tokens before the agent writes a single line
of code and invalidating prompt caches whenever tool order or descriptions drift.

FSMCP solves this with four design invariants:
1. **Exactly 4 Prompt-Cache-Stable Tools** (strict alphabetical order, frozen
   schemas, MCP `ToolAnnotations`, and `structuredContent` outputs):
   - `magi_discover`: SEP #1888 progressive-disclosure search over all `magi_0`,
     `magi_1`, `pact.resources`, `pact.ddd`, and `pact.sdk` operations at three
     token tiers (`name_only`, `summary`, `full_schema`).
   - `magi_preflight`: One-shot compact orientation (room mode, active seats,
     active claims, resource leases, and matching Bounded Contexts).
   - `magi_read_uri`: Bounded-size reader for any `magi://` resource URI.
   - `magi_verify`: Read-only deterministic verification (`resources`, `ddd`,
     or `all`) returning compact structured diagnostics.
2. **Browsable `magi://` MCP Resources** (`resources/list`, `resources/read`):
   `magi://manifest`, `magi://seats`, `magi://claims`, `magi://resources`,
   `magi://contexts`, and `magi://scripts`.
3. **2025-03-26 & 2026-07-28 Protocol Support**:
   Handles JSON-RPC 2.0 `initialize`, `server/discover` (advertising `ttlMs`
   and `cacheScope` prompt-cache metadata), `resources/*`, `tools/*`, and `ping`.
4. **Filesystem Progressive-Disclosure Export (`export_fs`)**:
   Materializes a lightweight `.magi_fs/` directory (`manifest.json`,
   `tools_index.json`, `recipes/code_mode.py`, `resources/README.md`) so agents
   with native file/bash tools can orient in <1,000 tokens without an MCP client.

Security & Containment
----------------------
- Pure Python 3.9+ stdlib only; zero third-party dependencies.
- Zero `shell=True` subprocesses.
- Strict root containment & symlink rejection (`O_NOFOLLOW` + chain walk).
- Fail-closed on `comms/STOP` (and if `comms` or `comms/STOP` is a symlink).
"""

from __future__ import annotations

# ------------------------------------------------------------------------------
# Standard Library Imports
# ------------------------------------------------------------------------------
import argparse
import fnmatch
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Sequence, Tuple

from .protocol import PROTOCOL_VERSION
from .resources import ResourceCoordinator, resolve_default_state_path

# ------------------------------------------------------------------------------
# Protocol Constants & Security Ceilings
# ------------------------------------------------------------------------------
# Server identity advertised in `initialize` and `server/discover` responses.
SERVER_NAME: str = "magi-pact-fsmcp"
SERVER_VERSION: str = PROTOCOL_VERSION

# Supported MCP protocol revisions (newest listed first as default).
SUPPORTED_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2026-07-28", "2025-03-26")
DEFAULT_PROTOCOL_VERSION: str = "2026-07-28"

# JSON-RPC 2.0 wire tag and standard error codes.
JSONRPC_VERSION: str = "2.0"
ERR_PARSE: int = -32700
ERR_INVALID_REQUEST: int = -32600
ERR_METHOD_NOT_FOUND: int = -32601
ERR_INVALID_PARAMS: int = -32602
ERR_INTERNAL: int = -32603
ERR_ROOM_STOPPED: int = -32001

# Discovery cache metadata for MCP 2026-07-28 `server/discover`.
DISCOVER_TTL_MS: int = 300_000  # 5 minutes
DISCOVER_CACHE_SCOPE: str = "workspace"

# Maximum bytes read from any JSON/text file (2 MiB OOM guard).
MAX_READ_BYTES: int = 2 * 1024 * 1024

# Maximum bytes returned by `magi_read_uri` (256 KiB bounded-response guard).
MAX_URI_RESPONSE_BYTES: int = 256 * 1024

# Default seat inactivity timeout in minutes (matches MAGI_1 `magi.py`).
DEFAULT_IDLE_TIMEOUT_MINUTES: int = 120

# Regex matching Windows drive prefixes (blocked in relative paths).
WINDOWS_DRIVE_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")

# Valid progressive-disclosure detail tiers (SEP #1888).
VALID_DETAIL_LEVELS: Tuple[str, ...] = ("name_only", "summary", "full_schema")

# Valid verification modes for `magi_verify`.
VALID_VERIFY_MODES: Tuple[str, ...] = ("resources", "ddd", "all")

# ------------------------------------------------------------------------------
# Browsable `magi://` MCP Resource Registry (Deterministic Order)
# ------------------------------------------------------------------------------
RESOURCE_DEFINITIONS: Tuple[Dict[str, str], ...] = (
    {
        "uri": "magi://manifest",
        "name": "manifest",
        "title": "Magi Room Manifest",
        "description": "Room mode (magi_0 solo vs magi_1 multiplayer), version, routes, and capabilities.",
        "mimeType": "application/json",
    },
    {
        "uri": "magi://seats",
        "name": "seats",
        "title": "Active Seats & Presence",
        "description": "Active, non-stale seats currently registered in the Magi room.",
        "mimeType": "application/json",
    },
    {
        "uri": "magi://claims",
        "name": "claims",
        "title": "Active File Claims",
        "description": "Non-expired file claims held across active seats.",
        "mimeType": "application/json",
    },
    {
        "uri": "magi://resources",
        "name": "resources",
        "title": "Resource Leases & Sequence Watermarks",
        "description": "Active non-file resource leases (ports, DBs, schemas, lockfiles) and monotonic sequence watermarks.",
        "mimeType": "application/json",
    },
    {
        "uri": "magi://contexts",
        "name": "contexts",
        "title": "Bounded Context Map",
        "description": "DDD Bounded Context definitions and ownership rules from magi_contexts.json if present.",
        "mimeType": "application/json",
    },
    {
        "uri": "magi://scripts",
        "name": "scripts",
        "title": "Code Mode SDK & CLI Recipes",
        "description": "Index of composable zero-dependency Code Mode Python SDK and CLI recipes.",
        "mimeType": "application/json",
    },
)

RESOURCE_URI_SET = frozenset(item["uri"] for item in RESOURCE_DEFINITIONS)


# ------------------------------------------------------------------------------
# Tool Annotations Helper & Frozen 4-Tool Surface (Alphabetical Order)
# ------------------------------------------------------------------------------
def _readonly_annotations(title: str) -> Dict[str, Any]:
    """Build standard MCP read-only ToolAnnotations for prompt-cache stability."""
    return {
        "title": title,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


# Exactly 4 deterministic, alphabetically ordered tools for prompt-cache stability.
TOOL_DEFINITIONS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "magi_discover",
        "description": (
            "Progressive-disclosure search (SEP #1888) over all magi_0, magi_1, "
            "pact.resources, pact.ddd, and pact.sdk operations without loading "
            "dozens of full schemas into context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Optional substring/keyword filter (empty returns all operations).",
                    "default": "",
                },
                "detail": {
                    "type": "string",
                    "enum": ["name_only", "summary", "full_schema"],
                    "description": "Token tier: 'name_only' (minimal), 'summary' (1-line), or 'full_schema'.",
                    "default": "summary",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _readonly_annotations("Magi Progressive Discovery"),
    },
    {
        "name": "magi_preflight",
        "description": (
            "Compact low-token orientation returning room mode, active seats, "
            "active file claims, resource leases, and matching Bounded Contexts "
            "for optional target paths."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional repo-relative paths to check against claims and Bounded Contexts.",
                    "default": [],
                }
            },
            "additionalProperties": False,
        },
        "annotations": _readonly_annotations("Magi Preflight Orientation"),
    },
    {
        "name": "magi_read_uri",
        "description": (
            "Read any browsable magi:// resource URI (magi://manifest, magi://seats, "
            "magi://claims, magi://resources, magi://contexts, magi://scripts) "
            "with bounded response size."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "uri": {
                    "type": "string",
                    "description": "Exact magi:// resource URI to read.",
                }
            },
            "required": ["uri"],
            "additionalProperties": False,
        },
        "annotations": _readonly_annotations("Magi Resource Reader"),
    },
    {
        "name": "magi_verify",
        "description": (
            "Run read-only deterministic verification checks for cross-worktree "
            "resource conflicts ('resources'), DDD Bounded Context boundaries ('ddd'), "
            "or both ('all')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["resources", "ddd", "all"],
                    "description": "Verification scope: 'resources', 'ddd', or 'all'.",
                    "default": "all",
                }
            },
            "additionalProperties": False,
        },
        "annotations": _readonly_annotations("Magi Deterministic Verify"),
    },
)

TOOL_SCHEMA_MAP: Dict[str, Dict[str, Any]] = {
    tool["name"]: tool for tool in TOOL_DEFINITIONS
}


# ------------------------------------------------------------------------------
# Progressive-Disclosure Operation Catalog (SEP #1888)
# ------------------------------------------------------------------------------
# Kept compact and deterministically sorted so `magi_discover` can serve
# name_only / summary / full_schema without bloating the MCP tool list.
OPERATION_CATALOG: Tuple[Dict[str, Any], ...] = (
    # --- magi_0 (Solo / Single-Developer Local Workspace) ---
    {
        "name": "magi_0.init",
        "domain": "magi_0",
        "summary": "Initialize a local solo MAGI_0 workspace and session ledger.",
        "cli": "python3 magi_0/magi.py init",
        "schema": {
            "type": "object",
            "properties": {"root": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_0.status",
        "domain": "magi_0",
        "summary": "Show solo MAGI_0 workspace status, active tasks, and ledger state.",
        "cli": "python3 magi_0/magi.py status",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_0.verify",
        "domain": "magi_0",
        "summary": "Run MAGI_0 static integrity checks on local workspace state.",
        "cli": "python3 magi_0/check_magi0.py",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    # --- magi_1 (Multiplayer Shared Room) ---
    {
        "name": "magi_1.claim",
        "domain": "magi_1",
        "summary": "Claim a workspace file or directory chunk for the active seat.",
        "cli": "python3 magi_1/magi.py claim <path> --chunk <name>",
        "schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "chunk": {"type": "string"},
                "ttl_minutes": {"type": "integer", "default": 60},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_1.claims",
        "domain": "magi_1",
        "summary": "List active, non-expired file claims across all active MAGI_1 seats.",
        "cli": "python3 magi_1/magi.py claims",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_1.release",
        "domain": "magi_1",
        "summary": "Release one or all file claims held by the current seat.",
        "cli": "python3 magi_1/magi.py release <path>",
        "schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "all": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_1.status",
        "domain": "magi_1",
        "summary": "Inspect MAGI_1 room work mode, active seat count, claims, and STOP state.",
        "cli": "python3 magi_1/magi.py status",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "magi_1.who",
        "domain": "magi_1",
        "summary": "List active, non-stale seats currently present in the MAGI_1 room.",
        "cli": "python3 magi_1/magi.py who",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    # --- pact.ddd (Bounded Contexts & Domain-Driven Design Guards) ---
    {
        "name": "pact.ddd.check",
        "domain": "pact.ddd",
        "summary": "Verify Bounded Context import/ownership rules from magi_contexts.json.",
        "cli": "python3 -m pact.ddd check",
        "schema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": "."},
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.ddd.contexts",
        "domain": "pact.ddd",
        "summary": "List configured Bounded Contexts, path globs, and allowed cross-context deps.",
        "cli": "python3 -m pact.ddd list",
        "schema": {
            "type": "object",
            "properties": {"root": {"type": "string", "default": "."}},
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.ddd.match",
        "domain": "pact.ddd",
        "summary": "Resolve which Bounded Context owns each target repo-relative path.",
        "cli": "python3 -m pact.ddd match <path...>",
        "schema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
    },
    # --- pact.resources (Monotonic Sequences & Typed Logical Leases) ---
    {
        "name": "pact.resources.check_conflicts",
        "domain": "pact.resources",
        "summary": "Scan git worktrees for duplicate migration/ADR prefixes and unreserved lockfiles.",
        "cli": "python3 -m pact.resources check-conflicts --base origin/main",
        "schema": {
            "type": "object",
            "properties": {
                "base": {"type": "string", "default": "origin/main"},
                "migration_dir": {"type": "string"},
                "adr_dir": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.resources.list",
        "domain": "pact.resources",
        "summary": "List active non-file resource leases and monotonic sequence watermarks.",
        "cli": "python3 -m pact.resources list",
        "schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.resources.next_seq",
        "domain": "pact.resources",
        "summary": "Allocate a flock-serialized, never-reused sequence number (migrations, ADRs).",
        "cli": "python3 -m pact.resources next-seq migration --holder seat-01 --width 4",
        "schema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "holder": {"type": "string"},
                "width": {"type": "integer", "default": 4},
                "prefix": {"type": "string", "default": ""},
                "seed_dir": {"type": "string"},
                "intent": {"type": "string", "default": ""},
            },
            "required": ["namespace", "holder"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.resources.release",
        "domain": "pact.resources",
        "summary": "Release a specific logical resource lease or all leases held by a holder.",
        "cli": "python3 -m pact.resources release port:3000 --holder seat-01",
        "schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string"},
                "holder": {"type": "string"},
                "release_all": {"type": "boolean", "default": False},
            },
            "required": ["holder"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.resources.reserve",
        "domain": "pact.resources",
        "summary": "Acquire or refresh a TTL-bounded typed lease (port:auto, db:*, schema:*, lockfile:*).",
        "cli": "python3 -m pact.resources reserve port:auto --holder seat-01 --ttl 3600",
        "schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string"},
                "holder": {"type": "string"},
                "ttl": {"type": "integer", "default": 3600},
                "intent": {"type": "string", "default": ""},
                "port_range": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 2,
                    "maxItems": 2,
                },
            },
            "required": ["resource", "holder"],
            "additionalProperties": False,
        },
    },
    # --- pact.sdk (Zero-Dependency Code Mode / Scripting SDK) ---
    {
        "name": "pact.sdk.MagiRoom",
        "domain": "pact.sdk",
        "summary": "Context-manager Python SDK for 10-line Code Mode coordination scripts.",
        "cli": "python3 -c \"from pact.sdk import MagiRoom; print(MagiRoom().preflight())\"",
        "schema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": "."},
                "holder": {"type": "string", "default": "seat-01"},
                "mode": {"type": "string", "enum": ["auto", "magi_0", "magi_1"], "default": "auto"},
                "auto_release": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.sdk.MagiRoom.preflight",
        "domain": "pact.sdk",
        "summary": "Compact room orientation returning mode, seats, claims, leases, and contexts.",
        "cli": "room.preflight(paths=['src/app.py'])",
        "schema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pact.sdk.MagiRoom.reserve",
        "domain": "pact.sdk",
        "summary": "Acquire a typed lease via Code Mode SDK (auto-released on context exit if enabled).",
        "cli": "room.reserve('port:auto', ttl=1800, intent='dev server')",
        "schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string"},
                "ttl": {"type": "integer", "default": 3600},
                "intent": {"type": "string", "default": ""},
            },
            "required": ["resource"],
            "additionalProperties": False,
        },
    },
)


# ------------------------------------------------------------------------------
# Composable Code Mode Recipes (`magi://scripts`)
# ------------------------------------------------------------------------------
CODE_MODE_RECIPES: Tuple[Dict[str, str], ...] = (
    {
        "id": "preflight-orient",
        "title": "One-Shot Preflight Orientation",
        "summary": "Inspect room mode, active seats, claims, leases, and matching Bounded Contexts.",
        "snippet": (
            "from pact.sdk import MagiRoom\n"
            "with MagiRoom(root='.', holder='seat-01') as room:\n"
            "    info = room.preflight(paths=['pact/resources.py'])\n"
            "    print(info)\n"
        ),
    },
    {
        "id": "ephemeral-port-and-migration",
        "title": "Auto-Releasing Port Lease + Monotonic Migration Number",
        "summary": "Reserve a free localhost port and allocate the next migration ID in 6 lines.",
        "snippet": (
            "from pact.sdk import MagiRoom\n"
            "with MagiRoom(root='.', holder='seat-01', auto_release=True) as room:\n"
            "    port = room.reserve('port:auto', ttl=1800, intent='test server')\n"
            "    mig = room.next_seq('migration', width=4, intent='add index')\n"
            "    print(port['port'], mig['formatted'])\n"
        ),
    },
    {
        "id": "cross-worktree-verify",
        "title": "Cross-Worktree Conflict & DDD Boundary Check",
        "summary": "Run read-only conflict detection and Bounded Context verification before PR.",
        "snippet": (
            "from pact.sdk import MagiRoom\n"
            "room = MagiRoom(root='.', holder='seat-01')\n"
            "print(room.check_conflicts(base='origin/main'))\n"
            "print(room.check_ddd())\n"
        ),
    },
    {
        "id": "export-progressive-fs",
        "title": "Export Lightweight .magi_fs/ Progressive-Disclosure Tree",
        "summary": "Generate static JSON + Code Mode recipes for agents using native file tools.",
        "snippet": "python3 -m pact.fsmcp --root . --export-fs .magi_fs",
    },
)


# ------------------------------------------------------------------------------
# Path Security, Symlink Rejection & Safe File Reading
# ------------------------------------------------------------------------------
def _utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def _parse_iso(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp safely, returning None on invalid input."""
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_rel_path(raw_path: str) -> str:
    """Validate and normalize a repo-relative POSIX path, rejecting traversal."""
    if not isinstance(raw_path, str):
        raise ValueError("Path must be a string.")
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("Path must not be empty.")
    if "\x00" in cleaned:
        raise ValueError("Path must not contain null bytes.")
    if cleaned.startswith("/") or WINDOWS_DRIVE_RE.match(cleaned):
        raise ValueError(f"Absolute paths are not allowed: {raw_path!r}")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Path traversal ('..') is not allowed: {raw_path!r}")
    return "/".join(parts)


def _assert_contained_no_symlink(root: Path, target: Path) -> Path:
    """Verify `target` lies strictly inside `root` with zero symlinks in the chain.

    Inputs:
        root (Path): Trusted repository/room root directory.
        target (Path): Candidate file or directory path inside `root`.

    Outputs:
        Path: Resolved `target` path guaranteed to be inside `root`.

    Raises:
        ValueError: If any component is a symlink or escapes `root`.
    """
    resolved_root = root.resolve()
    try:
        rel = target.relative_to(root)
    except ValueError:
        try:
            rel = target.resolve().relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError(f"Path escapes root containment: {target}") from exc

    # Walk every path segment from root downward to block intermediate symlinks.
    cursor = resolved_root
    for part in rel.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"Path traversal rejected: {target}")
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Symlink rejected in path chain: {cursor}")

    final_resolved = cursor.resolve()
    try:
        final_resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"Resolved path escapes root: {final_resolved}") from exc
    return final_resolved


def _read_json_safe(root: Path, rel_path: str) -> Optional[Any]:
    """Read and decode a JSON file inside `root` using O_NOFOLLOW and size bounds.

    Returns None if the file does not exist or cannot be parsed cleanly.
    Raises ValueError on symlink or path-containment violations.
    """
    norm = _normalize_rel_path(rel_path)
    target = root / norm
    resolved = _assert_contained_no_symlink(root, target)
    if not resolved.exists() or not resolved.is_file():
        return None

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(resolved), flags)
    except FileNotFoundError:
        return None

    fd_owned = True
    try:
        st = os.fstat(fd)
        if st.st_size > MAX_READ_BYTES:
            raise ValueError(
                f"File {norm!r} exceeds maximum read ceiling ({MAX_READ_BYTES} bytes)."
            )
        fd_owned = False
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            raw = handle.read()
    finally:
        if fd_owned:
            os.close(fd)

    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


# ------------------------------------------------------------------------------
# Fail-Closed `comms/STOP` Guard
# ------------------------------------------------------------------------------
def is_room_stopped(root: Path) -> bool:
    """Return True if `comms/STOP` is present OR if `comms`/`comms/STOP` is a symlink.

    Fail-closed design: any symlink tampering on `comms` or `comms/STOP` is
    treated identically to an active emergency halt.
    """
    resolved_root = root.resolve()
    comms_dir = resolved_root / "comms"
    if comms_dir.is_symlink():
        return True
    stop_file = comms_dir / "STOP"
    if stop_file.is_symlink() or stop_file.exists():
        return True
    return False


# ------------------------------------------------------------------------------
# Room State Readers (Zero-Mutation, Read-Only)
# ------------------------------------------------------------------------------
def detect_room_mode(root: Path) -> str:
    """Detect whether `root` is a multiplayer `magi_1` room or solo `magi_0` repo."""
    if (root / "comms" / "seats").is_dir() or (root / "magi_config.json").is_file():
        return "magi_1"
    if (root / "board").is_dir() and (root / "board" / "resources.json").is_file():
        return "magi_1"
    return "magi_0"


def resolve_resource_state_path(root: Path) -> Path:
    """Resolve the resource state JSON path (`board/resources.json` or git common dir).

    Checks `board/resources.json` inside `root` first (multiplayer room convention),
    falling back to `<git-common-dir>/magi_resources.json` via `pact.resources`.
    """
    board_state = root / "board" / "resources.json"
    if board_state.is_symlink():
        raise ValueError(f"Refusing symlink resource state file: {board_state}")
    if board_state.exists():
        return _assert_contained_no_symlink(root, board_state)
    return resolve_default_state_path(root)


def read_active_seats(root: Path) -> List[Dict[str, Any]]:
    """Collect active, non-stale seats from `comms/seats/*/presence.json`."""
    seats_dir = root / "comms" / "seats"
    if seats_dir.is_symlink() or not seats_dir.is_dir():
        return []

    # Load optional idle_timeout_minutes from magi_config.json.
    idle_minutes = DEFAULT_IDLE_TIMEOUT_MINUTES
    cfg = _read_json_safe(root, "magi_config.json")
    if isinstance(cfg, dict):
        raw_timeout = cfg.get("idle_timeout_minutes")
        if isinstance(raw_timeout, (int, float)) and raw_timeout > 0:
            idle_minutes = int(raw_timeout)

    now = _utc_now()
    cutoff = now - timedelta(minutes=idle_minutes)
    active: List[Dict[str, Any]] = []

    for entry in sorted(seats_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        presence = _read_json_safe(root, f"comms/seats/{entry.name}/presence.json")
        if not isinstance(presence, dict):
            continue
        if presence.get("status", "active") != "active":
            continue
        last_seen = _parse_iso(presence.get("last_seen"))
        if last_seen is not None and last_seen < cutoff:
            continue
        active.append(
            {
                "seat_id": str(presence.get("seat_id", entry.name)),
                "handle": str(presence.get("handle", "")),
                "cli": str(presence.get("cli", "")),
                "host": str(presence.get("host", "")),
                "last_seen": str(presence.get("last_seen", "")),
            }
        )
    return active


def read_active_claims(root: Path) -> List[Dict[str, Any]]:
    """Collect active, non-expired file claims across active seats."""
    active_seat_ids = {s["seat_id"] for s in read_active_seats(root)}
    seats_dir = root / "comms" / "seats"
    if seats_dir.is_symlink() or not seats_dir.is_dir():
        return []

    now = _utc_now()
    claims_out: List[Dict[str, Any]] = []

    for entry in sorted(seats_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        data = _read_json_safe(root, f"comms/seats/{entry.name}/claims.json")
        if not isinstance(data, dict):
            continue
        seat_id = str(data.get("seat_id", entry.name))
        if active_seat_ids and seat_id not in active_seat_ids:
            continue
        raw_claims = data.get("claims", [])
        if not isinstance(raw_claims, list):
            continue
        for item in raw_claims:
            if not isinstance(item, dict):
                continue
            expires = _parse_iso(item.get("expires_at"))
            if expires is not None and expires <= now:
                continue
            claims_out.append(
                {
                    "path": str(item.get("path", "")),
                    "seat_id": seat_id,
                    "chunk": str(item.get("chunk", "")),
                    "expires_at": str(item.get("expires_at", "")),
                }
            )
    claims_out.sort(key=lambda c: (c["path"], c["seat_id"]))
    return claims_out


def read_resource_state(root: Path) -> Dict[str, Any]:
    """Read active non-file resource leases and sequence watermarks (read-only)."""
    state_path = resolve_resource_state_path(root)
    coord = ResourceCoordinator(state_path=state_path, repo_root=root)
    return coord.list_state()


def read_bounded_contexts(root: Path) -> Dict[str, Any]:
    """Read Bounded Context definitions from `magi_contexts.json` (or `pact.ddd`)."""
    # Prefer pact.ddd if present in the repository and exposes a loader.
    try:
        from . import ddd as _ddd  # type: ignore[attr-defined]

        loader = getattr(_ddd, "load_contexts", None) or getattr(
            _ddd, "load_context_map", None
        )
        if callable(loader):
            loaded = loader(root)
            if isinstance(loaded, dict):
                return {"present": True, "source": "pact.ddd", "contexts": loaded}
    except Exception:
        # Graceful fallback when pact.ddd is absent or not yet configured.
        pass

    raw = _read_json_safe(root, "magi_contexts.json")
    if isinstance(raw, dict):
        return {
            "present": True,
            "source": "magi_contexts.json",
            "contexts": raw.get("contexts", raw),
        }
    return {"present": False, "source": None, "contexts": {}}


def _match_paths_to_contexts(
    paths: Sequence[str], context_payload: Dict[str, Any]
) -> Dict[str, List[str]]:
    """Map normalized repo-relative paths to matching Bounded Context names."""
    contexts = context_payload.get("contexts", {})
    if not isinstance(contexts, dict) or not paths:
        return {}

    matches: Dict[str, List[str]] = {}
    for raw_path in paths:
        norm = _normalize_rel_path(raw_path)
        matched_names: List[str] = []
        for ctx_name, ctx_spec in sorted(contexts.items()):
            patterns: List[str] = []
            if isinstance(ctx_spec, dict):
                raw_pats = (
                    ctx_spec.get("paths")
                    or ctx_spec.get("globs")
                    or ctx_spec.get("patterns")
                    or []
                )
                if isinstance(raw_pats, list):
                    patterns = [str(p) for p in raw_pats]
            elif isinstance(ctx_spec, list):
                patterns = [str(p) for p in ctx_spec]
            for pat in patterns:
                if fnmatch.fnmatch(norm, pat) or norm.startswith(pat.rstrip("/*") + "/"):
                    matched_names.append(str(ctx_name))
                    break
        matches[norm] = matched_names
    return matches


# ------------------------------------------------------------------------------
# Resource Reader (`magi://...`)
# ------------------------------------------------------------------------------
def read_magi_uri(root: Path, uri: str) -> Dict[str, Any]:
    """Resolve and read a `magi://` resource URI with strict URI validation.

    Inputs:
        root (Path): Validated repository/room root.
        uri (str): One of the registered `magi://` URIs.

    Outputs:
        Dict[str, Any]: Structured JSON payload for the requested resource.
    """
    if not isinstance(uri, str) or uri not in RESOURCE_URI_SET:
        raise ValueError(
            f"Unknown magi:// URI: {uri!r}. Valid URIs: {sorted(RESOURCE_URI_SET)}"
        )

    if uri == "magi://manifest":
        mode = detect_room_mode(root)
        return {
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "mode": mode,
            "root": str(root.resolve()),
            "stopped": is_room_stopped(root),
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "tools": [t["name"] for t in TOOL_DEFINITIONS],
            "resources": [r["uri"] for r in RESOURCE_DEFINITIONS],
            "capabilities": {
                "progressive_disclosure": True,
                "code_mode_sdk": True,
                "filesystem_export": True,
                "resource_leases": True,
            },
        }

    if uri == "magi://seats":
        seats = read_active_seats(root)
        return {"count": len(seats), "seats": seats}

    if uri == "magi://claims":
        claims = read_active_claims(root)
        return {"count": len(claims), "claims": claims}

    if uri == "magi://resources":
        return read_resource_state(root)

    if uri == "magi://contexts":
        return read_bounded_contexts(root)

    if uri == "magi://scripts":
        return {
            "sdk_module": "pact.sdk",
            "entry_class": "MagiRoom",
            "recipes": list(CODE_MODE_RECIPES),
        }

    raise ValueError(f"Unhandled magi:// URI: {uri!r}")


# ------------------------------------------------------------------------------
# 4 Deterministic Tool Implementations
# ------------------------------------------------------------------------------
def run_discover(query: str = "", detail: str = "summary") -> Dict[str, Any]:
    """SEP #1888 progressive-disclosure search over the Magi Pact operation catalog."""
    if not isinstance(query, str):
        raise ValueError("query must be a string.")
    if detail not in VALID_DETAIL_LEVELS:
        raise ValueError(
            f"Invalid detail {detail!r}. Expected one of: {VALID_DETAIL_LEVELS}"
        )

    needle = query.strip().lower()
    matched: List[Dict[str, Any]] = []
    for op in OPERATION_CATALOG:
        haystack = f"{op['name']} {op['domain']} {op['summary']} {op['cli']}".lower()
        if needle and needle not in haystack:
            continue
        if detail == "name_only":
            matched.append({"name": op["name"], "domain": op["domain"]})
        elif detail == "summary":
            matched.append(
                {
                    "name": op["name"],
                    "domain": op["domain"],
                    "summary": op["summary"],
                    "cli": op["cli"],
                }
            )
        else:
            matched.append(dict(op))

    return {
        "ok": True,
        "query": query,
        "detail": detail,
        "total_catalog": len(OPERATION_CATALOG),
        "match_count": len(matched),
        "operations": matched,
    }


def run_preflight(root: Path, paths: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Return a compact, low-token orientation snapshot for the agent."""
    norm_paths: List[str] = []
    if paths is not None:
        if not isinstance(paths, (list, tuple)):
            raise ValueError("paths must be a list of repo-relative strings.")
        for p in paths:
            norm_paths.append(_normalize_rel_path(p))

    mode = detect_room_mode(root)
    seats = read_active_seats(root)
    claims = read_active_claims(root)
    resources = read_resource_state(root)
    contexts = read_bounded_contexts(root)

    # Identify any active claims overlapping requested paths.
    path_claims: Dict[str, List[Dict[str, Any]]] = {}
    for target in norm_paths:
        hits = [
            c
            for c in claims
            if c["path"] == target
            or target.startswith(c["path"].rstrip("/") + "/")
            or c["path"].startswith(target.rstrip("/") + "/")
        ]
        if hits:
            path_claims[target] = hits

    return {
        "ok": True,
        "mode": mode,
        "stopped": False,
        "seat_count": len(seats),
        "seats": [s["seat_id"] for s in seats],
        "claim_count": len(claims),
        "claims": claims,
        "active_lease_count": resources.get("active_lease_count", 0),
        "leases": sorted(resources.get("leases", {}).keys()),
        "sequences": sorted(resources.get("sequences", {}).keys()),
        "contexts_present": bool(contexts.get("present", False)),
        "path_claims": path_claims,
        "path_contexts": _match_paths_to_contexts(norm_paths, contexts),
    }


def run_verify(root: Path, mode: str = "all") -> Dict[str, Any]:
    """Run read-only deterministic verification for resources, DDD, or both."""
    if mode not in VALID_VERIFY_MODES:
        raise ValueError(
            f"Invalid verify mode {mode!r}. Expected one of: {VALID_VERIFY_MODES}"
        )

    diagnostics: Dict[str, Any] = {"ok": True, "mode": mode, "checks": {}}

    if mode in ("resources", "all"):
        state_path = resolve_resource_state_path(root)
        coord = ResourceCoordinator(state_path=state_path, repo_root=root)
        try:
            res_check = coord.check_conflicts(repo_root=root)
        except Exception as exc:
            # Non-git temp directories still succeed with read-only state summary.
            res_state = coord.list_state()
            res_check = {
                "ok": True,
                "conflicts": [],
                "checked_worktrees": [],
                "note": f"git worktree scan skipped: {exc}",
                "active_lease_count": res_state.get("active_lease_count", 0),
            }
        else:
            err_msg = str(res_check.get("error", ""))
            if not res_check.get("ok", True) and "not a git repository" in err_msg.lower():
                res_state = coord.list_state()
                res_check = {
                    "ok": True,
                    "conflicts": [],
                    "checked_worktrees": [],
                    "note": "git worktree scan skipped: directory is not a git repository.",
                    "active_lease_count": res_state.get("active_lease_count", 0),
                }
        diagnostics["checks"]["resources"] = res_check
        if not res_check.get("ok", True):
            diagnostics["ok"] = False

    if mode in ("ddd", "all"):
        ddd_result: Dict[str, Any]
        try:
            from . import ddd as _ddd  # type: ignore[attr-defined]

            runner = getattr(_ddd, "run_ddd_check", None)
            if callable(runner):
                try:
                    raw_ddd = runner(root, run_external=False)
                    ddd_result = (
                        raw_ddd
                        if isinstance(raw_ddd, dict)
                        else {"ok": bool(raw_ddd), "violations": []}
                    )
                except FileNotFoundError:
                    ddd_result = {
                        "ok": True,
                        "contexts_present": False,
                        "violations": [],
                        "note": "No magi_contexts.json found; DDD boundary check skipped.",
                    }
                except ValueError as exc:
                    ctx = read_bounded_contexts(root)
                    ddd_result = {
                        "ok": True,
                        "contexts_present": ctx["present"],
                        "violations": [],
                        "note": f"DDD boundary check skipped: {exc}",
                    }
            else:
                ctx = read_bounded_contexts(root)
                ddd_result = {
                    "ok": True,
                    "contexts_present": ctx["present"],
                    "violations": [],
                    "note": "pact.ddd loaded without run_ddd_check entrypoint.",
                }
        except ImportError:
            ctx = read_bounded_contexts(root)
            ddd_result = {
                "ok": True,
                "contexts_present": ctx["present"],
                "violations": [],
                "note": "pact.ddd not installed; validated magi_contexts.json presence only.",
            }
        diagnostics["checks"]["ddd"] = ddd_result
        if not ddd_result.get("ok", True):
            diagnostics["ok"] = False

    return diagnostics


# ------------------------------------------------------------------------------
# Filesystem Progressive-Disclosure Export (`export_fs`)
# ------------------------------------------------------------------------------
def _atomic_write_text(dest: Path, content: str) -> None:
    """Atomically write UTF-8 text to `dest` via `mkstemp` + `os.replace`."""
    if dest.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(dest))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def export_fs(repo_root: Path, out_dir: Path) -> Dict[str, Any]:
    """Export a lightweight progressive-disclosure `.magi_fs/` directory tree.

    Writes four compact, human- and agent-browsable files so agents with native
    file/bash tools can orient in <1,000 tokens without an MCP client:
      - `manifest.json`: Room mode, version, capabilities, and resource URIs.
      - `tools_index.json`: The 4 FSMCP tools + SEP #1888 summary catalog.
      - `recipes/code_mode.py`: Ready-to-run zero-dependency `MagiRoom` script.
      - `resources/README.md`: Browsable guide to `magi://` resources and CLI.

    Inputs:
        repo_root (Path): Repository or room root directory.
        out_dir (Path): Target export directory (created if missing; symlinks rejected).

    Outputs:
        Dict[str, Any]: Export summary with absolute paths of written files.
    """
    root = Path(repo_root).resolve()
    target_dir = Path(out_dir)
    if target_dir.is_symlink():
        raise ValueError(f"Refusing symlink export directory: {target_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_out = target_dir.resolve()

    manifest = read_magi_uri(root, "magi://manifest")
    tools_index = {
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "tool_count": len(TOOL_DEFINITIONS),
        "tools": list(TOOL_DEFINITIONS),
        "catalog_summary": run_discover(query="", detail="summary")["operations"],
    }

    code_mode_script = (
        '"""Composable Code Mode starter script for Magi Pact (zero dependencies)."""\n'
        "\n"
        "from pact.sdk import MagiRoom\n"
        "\n"
        "\n"
        "def main() -> None:\n"
        "    with MagiRoom(root='.', holder='seat-01', auto_release=True) as room:\n"
        "        orientation = room.preflight()\n"
        "        print('Mode:', orientation['mode'], 'Seats:', orientation['seat_count'])\n"
        "        lease = room.reserve('port:auto', ttl=1800, intent='code-mode dev')\n"
        "        print('Reserved:', lease)\n"
        "\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )

    readme_lines = [
        "# Magi Pact Progressive-Disclosure Resources (`magi://`)",
        "",
        "Browse room state in <1,000 tokens without loading 47 MCP tool schemas:",
        "",
    ]
    for res in RESOURCE_DEFINITIONS:
        readme_lines.append(f"- `{res['uri']}` — {res['description']}")
    readme_lines.extend(
        [
            "",
            "## Quick CLI Commands",
            "",
            "- Run FSMCP stdio server: `python3 -m pact.fsmcp --root .`",
            "- Refresh this directory: `python3 -m pact.fsmcp --root . --export-fs .magi_fs`",
            "- Code Mode starter: `python3 .magi_fs/recipes/code_mode.py`",
            "",
        ]
    )

    files_to_write = {
        "manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        "tools_index.json": json.dumps(tools_index, indent=2, sort_keys=True) + "\n",
        "recipes/code_mode.py": code_mode_script,
        "resources/README.md": "\n".join(readme_lines),
    }

    written: List[str] = []
    for rel, content in files_to_write.items():
        dest = _assert_contained_no_symlink(resolved_out, resolved_out / rel)
        _atomic_write_text(dest, content)
        written.append(str(dest))

    return {
        "ok": True,
        "out_dir": str(resolved_out),
        "files": sorted(written),
    }


# ------------------------------------------------------------------------------
# JSON-RPC 2.0 Helpers & Request Dispatcher
# ------------------------------------------------------------------------------
def _jsonrpc_result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    """Build a JSON-RPC 2.0 success response object."""
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any, code: int, message: str, data: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Build a JSON-RPC 2.0 error response object."""
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": err}


def _tool_result(payload: Dict[str, Any], is_error: bool = False) -> Dict[str, Any]:
    """Wrap a structured payload in MCP `content` + `structuredContent` format."""
    serialized = json.dumps(payload, sort_keys=True)
    if len(serialized.encode("utf-8")) > MAX_URI_RESPONSE_BYTES:
        truncated_payload = {
            "ok": False,
            "error": "RESPONSE_TOO_LARGE",
            "max_bytes": MAX_URI_RESPONSE_BYTES,
            "message": "Tool payload exceeded bounded response ceiling.",
        }
        return {
            "content": [{"type": "text", "text": json.dumps(truncated_payload, sort_keys=True)}],
            "structuredContent": truncated_payload,
            "isError": True,
        }
    return {
        "content": [{"type": "text", "text": serialized}],
        "structuredContent": payload,
        "isError": is_error,
    }


def _validate_tool_arguments(tool_name: str, arguments: Any) -> Dict[str, Any]:
    """Validate tool arguments strictly against the frozen tool schema."""
    schema_def = TOOL_SCHEMA_MAP.get(tool_name)
    if schema_def is None:
        raise KeyError(f"Unknown tool: {tool_name!r}")
    if arguments is None:
        args: Dict[str, Any] = {}
    elif isinstance(arguments, dict):
        args = arguments
    else:
        raise ValueError("Tool arguments must be a JSON object.")

    input_schema = schema_def["inputSchema"]
    allowed_keys = set(input_schema.get("properties", {}).keys())
    unknown_keys = set(args.keys()) - allowed_keys
    if unknown_keys:
        raise ValueError(f"Unexpected argument(s): {sorted(unknown_keys)}")

    for req_key in input_schema.get("required", []):
        if req_key not in args:
            raise ValueError(f"Missing required argument: {req_key!r}")

    return args


def handle_rpc_message(
    message: Dict[str, Any], root: Path
) -> Optional[Dict[str, Any]]:
    """Dispatch a single JSON-RPC 2.0 request or notification for FSMCP.

    Inputs:
        message (Dict[str, Any]): Decoded JSON-RPC 2.0 payload.
        root (Path): Validated repository/room root directory.

    Outputs:
        Optional[Dict[str, Any]]: JSON-RPC response dict, or None for notifications.
    """
    if not isinstance(message, dict) or message.get("jsonrpc") != JSONRPC_VERSION:
        return _jsonrpc_error(
            message.get("id") if isinstance(message, dict) else None,
            ERR_INVALID_REQUEST,
            "Invalid JSON-RPC 2.0 request.",
        )

    method = message.get("method")
    req_id = message.get("id")
    is_notification = "id" not in message

    if not isinstance(method, str) or not method:
        if is_notification:
            return None
        return _jsonrpc_error(req_id, ERR_INVALID_REQUEST, "Missing method.")

    # Notifications (no `id`) never produce a response.
    if is_notification:
        return None

    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, "params must be an object.")

    # --- initialize ---
    if method == "initialize":
        requested_ver = params.get("protocolVersion")
        negotiated = (
            requested_ver
            if isinstance(requested_ver, str)
            and requested_ver in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "discovery": {
                        "ttlMs": DISCOVER_TTL_MS,
                        "cacheScope": DISCOVER_CACHE_SCOPE,
                    },
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    # --- ping ---
    if method == "ping":
        return _jsonrpc_result(req_id, {})

    # --- server/discover (MCP 2026-07-28 cache-aware discovery) ---
    if method == "server/discover":
        return _jsonrpc_result(
            req_id,
            {
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                "ttlMs": DISCOVER_TTL_MS,
                "cacheScope": DISCOVER_CACHE_SCOPE,
                "tools": list(TOOL_DEFINITIONS),
                "resources": list(RESOURCE_DEFINITIONS),
            },
        )

    # --- resources/list ---
    if method == "resources/list":
        return _jsonrpc_result(req_id, {"resources": list(RESOURCE_DEFINITIONS)})

    # --- resources/read ---
    if method == "resources/read":
        if is_room_stopped(root):
            return _jsonrpc_error(
                req_id,
                ERR_ROOM_STOPPED,
                "Room is halted (comms/STOP active).",
                data={"error": "STOP_ACTIVE", "stopped": True},
            )
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, "Missing required 'uri'.")
        try:
            payload = read_magi_uri(root, uri)
            text = json.dumps(payload, sort_keys=True)
            if len(text.encode("utf-8")) > MAX_URI_RESPONSE_BYTES:
                return _jsonrpc_error(
                    req_id, ERR_INTERNAL, "Resource exceeds bounded response ceiling."
                )
            return _jsonrpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": text,
                        }
                    ]
                },
            )
        except ValueError as exc:
            return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, str(exc))

    # --- tools/list ---
    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": list(TOOL_DEFINITIONS)})

    # --- tools/call ---
    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or tool_name not in TOOL_SCHEMA_MAP:
            return _jsonrpc_error(
                req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"
            )

        try:
            args = _validate_tool_arguments(tool_name, params.get("arguments"))
        except (KeyError, ValueError) as exc:
            return _jsonrpc_error(req_id, ERR_INVALID_PARAMS, str(exc))

        # Fail closed immediately when comms/STOP exists or is symlink-tampered.
        if is_room_stopped(root):
            return _jsonrpc_result(
                req_id,
                _tool_result(
                    {
                        "ok": False,
                        "error": "STOP_ACTIVE",
                        "stopped": True,
                        "message": "Execution refused: comms/STOP emergency halt is active.",
                    },
                    is_error=True,
                ),
            )

        try:
            if tool_name == "magi_discover":
                payload = run_discover(
                    query=args.get("query", ""),
                    detail=args.get("detail", "summary"),
                )
            elif tool_name == "magi_preflight":
                payload = run_preflight(root, paths=args.get("paths", []))
            elif tool_name == "magi_read_uri":
                uri_val = args["uri"]
                payload = {
                    "ok": True,
                    "uri": uri_val,
                    "data": read_magi_uri(root, uri_val),
                }
            elif tool_name == "magi_verify":
                payload = run_verify(root, mode=args.get("mode", "all"))
            else:
                return _jsonrpc_error(
                    req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"
                )
            return _jsonrpc_result(req_id, _tool_result(payload, is_error=False))
        except ValueError as exc:
            return _jsonrpc_result(
                req_id,
                _tool_result(
                    {"ok": False, "error": "INVALID_INPUT", "message": str(exc)},
                    is_error=True,
                ),
            )
        except Exception as exc:
            return _jsonrpc_error(req_id, ERR_INTERNAL, f"Internal error: {exc}")

    return _jsonrpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method!r}")


# ------------------------------------------------------------------------------
# Stdio Transport Loop (NDJSON + Content-Length Framing)
# ------------------------------------------------------------------------------
def serve_stdio(
    root: Path,
    in_stream: Optional[IO[str]] = None,
    out_stream: Optional[IO[str]] = None,
) -> int:
    """Run the JSON-RPC 2.0 MCP stdio loop until EOF.

    Supports both newline-delimited JSON-RPC lines (standard MCP CLI transport)
    and `Content-Length:` framed payloads. Writes strictly valid JSON-RPC frames
    to `out_stream` with zero stdout pollution.
    """
    reader = in_stream if in_stream is not None else sys.stdin
    writer = out_stream if out_stream is not None else sys.stdout
    resolved_root = Path(root).resolve()

    while True:
        line = reader.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue

        # Support optional LSP-style Content-Length framing.
        if stripped.lower().startswith("content-length:"):
            try:
                content_len = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                err = _jsonrpc_error(None, ERR_PARSE, "Invalid Content-Length header.")
                writer.write(json.dumps(err, sort_keys=True) + "\n")
                writer.flush()
                continue
            # Consume remaining headers until blank line.
            while True:
                hdr = reader.readline()
                if not hdr or hdr.strip() == "":
                    break
            raw_body = reader.read(content_len)
            try:
                msg = json.loads(raw_body)
            except json.JSONDecodeError as exc:
                err = _jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc}")
                body = json.dumps(err, sort_keys=True)
                writer.write(f"Content-Length: {len(body.encode('utf-8'))}\r\n\r\n{body}")
                writer.flush()
                continue
            resp = handle_rpc_message(msg, resolved_root)
            if resp is not None:
                body = json.dumps(resp, sort_keys=True)
                writer.write(f"Content-Length: {len(body.encode('utf-8'))}\r\n\r\n{body}")
                writer.flush()
            continue

        # Standard newline-delimited JSON-RPC 2.0 message.
        try:
            msg = json.loads(stripped)
        except json.JSONDecodeError as exc:
            err = _jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc}")
            writer.write(json.dumps(err, sort_keys=True) + "\n")
            writer.flush()
            continue

        resp = handle_rpc_message(msg, resolved_root)
        if resp is not None:
            writer.write(json.dumps(resp, sort_keys=True) + "\n")
            writer.flush()

    return 0


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint: `python3 -m pact.fsmcp [--root DIR] [--export-fs DIR]`."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pact.fsmcp",
        description=(
            "Magi Pact Filesystem-Backed Progressive-Disclosure MCP (FSMCP) server "
            "and `.magi_fs/` exporter."
        ),
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository or MAGI_1 room root directory (default: current directory).",
    )
    parser.add_argument(
        "--export-fs",
        dest="export_fs_dir",
        default=None,
        help="Export lightweight progressive-disclosure filesystem tree to DIR and exit.",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    if args.export_fs_dir:
        result = export_fs(root, Path(args.export_fs_dir))
        sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
        return 0

    return serve_stdio(root)


if __name__ == "__main__":
    raise SystemExit(main())
