#!/usr/bin/env python3
# ==============================================================================
# Program: sdk.py
# Programmer: Ethan-da-Tech-Wizard
# Last Modified: December 7, 2026
# Purpose: Zero-dependency Scripting / Code Mode Python SDK for Magi Pact.
#          Provides the typed `MagiRoom` context manager so AI agents and
#          developers can execute multi-step coordination workflows (preflight,
#          monotonic sequence allocation, typed logical leases, conflict checks,
#          DDD boundary verification, and progressive discovery) in 5-10 lines
#          of Python without paying per-tool MCP round-trip overhead.
# ==============================================================================

"""Zero-Dependency Scripting / Code Mode SDK for Magi Pact.

================================================================================
CODE MODE / PROGRAMMATIC TOOL CALLING (PTC) DESIGN
================================================================================
When an AI coding agent has a Python execution environment, calling 6 separate
MCP tools burns 6 inference turns and copies intermediate JSON back and forth
through the context window. `MagiRoom` collapses that entire workflow into a
single, deterministic, zero-dependency Python block:

    from pact.sdk import MagiRoom

    with MagiRoom(root=".", holder="seat-01", auto_release=True) as room:
        info = room.preflight(paths=["pact/resources.py"])
        port = room.reserve("port:auto", ttl=1800, intent="integration test")
        mig = room.next_seq("migration", width=4, intent="add audit table")
        print(info["mode"], port["port"], mig["formatted"])
    # Temporary lease `port:<N>` is automatically released on context exit.

Security & Containment
----------------------
- Pure Python 3.9+ stdlib only; zero third-party dependencies.
- Delegates all locking/atomic state I/O directly to `pact.resources.ResourceCoordinator`.
- Enforces fail-closed `comms/STOP` guard before every mutating operation.
- Rejects symlinks and path traversal on `root`, `state_path`, and `seed_dir`.
"""

from __future__ import annotations

# ------------------------------------------------------------------------------
# Standard Library Imports
# ------------------------------------------------------------------------------
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from .fsmcp import (
    _assert_contained_no_symlink,
    detect_room_mode,
    is_room_stopped,
    resolve_resource_state_path,
    run_discover,
    run_preflight,
    run_verify,
)
from .resources import (
    DEFAULT_LEASE_TTL_SECONDS,
    DEFAULT_PORT_RANGE,
    ResourceCoordinator,
)

# Valid room mode overrides accepted by `MagiRoom(..., mode=...)`.
VALID_ROOM_MODES: Tuple[str, ...] = ("auto", "magi_0", "magi_1")


# ==============================================================================
# MagiRoom: Code Mode Context Manager SDK
# ==============================================================================
class MagiRoom:
    """Typed, zero-dependency Code Mode interface to a Magi Pact room or repo.

    Attributes:
        root (Path): Resolved repository or MAGI_1 room root directory.
        holder (str): Agent seat ID or developer callsign owning leases/sequences.
        mode (str): Effective room mode (`magi_0` solo or `magi_1` multiplayer).
        auto_release (bool): When True, leases acquired inside a `with` block
            are automatically released on context exit.
        coordinator (ResourceCoordinator): Underlying flock-backed coordinator.
    """

    def __init__(
        self,
        root: Union[str, Path] = ".",
        holder: str = "seat-01",
        mode: str = "auto",
        auto_release: bool = False,
        state_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Initialize a `MagiRoom` handle.

        Inputs:
            root (Union[str, Path]): Repository or MAGI_1 room root directory.
            holder (str): Seat ID or callsign (default: ``seat-01``).
            mode (str): ``auto``, ``magi_0``, or ``magi_1`` (default: ``auto``).
            auto_release (bool): Release temporary leases acquired during a
                `with` block automatically on exit (default: ``False``).
            state_path (Optional[Union[str, Path]]): Explicit resource state
                JSON path override (defaults to `board/resources.json` if
                present, else `<git-common-dir>/magi_resources.json`).
        """
        if mode not in VALID_ROOM_MODES:
            raise ValueError(
                f"Invalid mode {mode!r}. Expected one of: {VALID_ROOM_MODES}"
            )
        if not isinstance(holder, str) or not holder.strip():
            raise ValueError("holder must be a non-empty string.")

        raw_root = Path(root)
        if raw_root.is_symlink():
            raise ValueError(f"Refusing symlink root directory: {raw_root}")
        self.root: Path = raw_root.resolve()
        self.holder: str = holder.strip()
        self.mode: str = (
            detect_room_mode(self.root) if mode == "auto" else mode
        )
        self.auto_release: bool = bool(auto_release)

        # Resolve resource state path (explicit override, board/resources.json, or git common dir).
        if state_path is not None:
            candidate = Path(state_path)
            if candidate.is_symlink():
                raise ValueError(f"Refusing symlink state_path: {candidate}")
            resolved_state = candidate.resolve()
        elif self.mode == "magi_1" and (self.root / "board").is_dir():
            board_candidate = self.root / "board" / "resources.json"
            resolved_state = _assert_contained_no_symlink(self.root, board_candidate)
        else:
            resolved_state = resolve_resource_state_path(self.root)

        self.coordinator: ResourceCoordinator = ResourceCoordinator(
            state_path=resolved_state,
            repo_root=self.root,
        )

        # Track resource keys acquired via `reserve()` during this handle's lifetime
        # so `auto_release=True` only cleans up leases acquired by this context.
        self._acquired_leases: List[str] = []

    # --------------------------------------------------------------------------
    # Context Manager Protocol
    # --------------------------------------------------------------------------
    def __enter__(self) -> "MagiRoom":
        """Enter the Code Mode coordination context."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        """Exit the context, auto-releasing temporary leases if configured."""
        if self.auto_release and self._acquired_leases and not self.is_stopped():
            for res_key in list(self._acquired_leases):
                try:
                    self.coordinator.release(resource=res_key, holder=self.holder)
                except Exception:
                    # Best-effort cleanup on exit; never mask user exceptions.
                    pass
            self._acquired_leases.clear()
        return False

    # --------------------------------------------------------------------------
    # Safety & Orientation Helpers
    # --------------------------------------------------------------------------
    def is_stopped(self) -> bool:
        """Return True if `comms/STOP` is active (or symlink-tampered)."""
        return is_room_stopped(self.root)

    def _stop_refusal(self) -> Dict[str, Any]:
        """Standard fail-closed refusal payload when `comms/STOP` is active."""
        return {
            "ok": False,
            "error": "STOP_ACTIVE",
            "stopped": True,
            "message": "Operation refused: comms/STOP emergency halt is active.",
        }

    def preflight(self, paths: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Return compact room orientation (mode, seats, claims, leases, contexts).

        Reports `stopped: True` fail-closed when `comms/STOP` is present.
        """
        if self.is_stopped():
            return self._stop_refusal()
        result = run_preflight(self.root, paths=paths)
        result["mode"] = self.mode
        result["holder"] = self.holder
        return result

    def discover(self, query: str = "", detail: str = "summary") -> Dict[str, Any]:
        """Run SEP #1888 progressive-disclosure search over Magi Pact operations."""
        return run_discover(query=query, detail=detail)

    # --------------------------------------------------------------------------
    # Monotonic Sequences & Typed Logical Leases
    # --------------------------------------------------------------------------
    def next_seq(
        self,
        namespace: str,
        width: int = 4,
        prefix: str = "",
        seed_dir: Optional[Union[str, Path]] = None,
        intent: str = "",
    ) -> Dict[str, Any]:
        """Allocate the next monotonic, never-reused sequence number in `namespace`.

        Fails closed if `comms/STOP` is active. Validates `seed_dir` containment
        when provided as a relative path inside `self.root`.
        """
        if self.is_stopped():
            return self._stop_refusal()

        resolved_seed: Optional[Path] = None
        if seed_dir is not None:
            seed_candidate = Path(seed_dir)
            if not seed_candidate.is_absolute():
                resolved_seed = _assert_contained_no_symlink(
                    self.root, self.root / seed_candidate
                )
            else:
                if seed_candidate.is_symlink():
                    raise ValueError(f"Refusing symlink seed_dir: {seed_candidate}")
                resolved_seed = seed_candidate.resolve()

        return self.coordinator.next_seq(
            namespace=namespace,
            holder=self.holder,
            width=width,
            prefix=prefix,
            seed_dir=resolved_seed,
            intent=intent,
        )

    def reserve(
        self,
        resource: str,
        ttl: int = DEFAULT_LEASE_TTL_SECONDS,
        intent: str = "",
        port_range: Tuple[int, int] = DEFAULT_PORT_RANGE,
        check_socket: bool = True,
    ) -> Dict[str, Any]:
        """Acquire or refresh a typed logical lease (`port:auto`, `db:*`, etc.).

        Fails closed if `comms/STOP` is active. Tracks newly acquired leases so
        `with MagiRoom(..., auto_release=True)` releases them cleanly on exit.
        """
        if self.is_stopped():
            return self._stop_refusal()

        res = self.coordinator.reserve(
            resource=resource,
            holder=self.holder,
            ttl=ttl,
            intent=intent,
            port_range=port_range,
            check_socket=check_socket,
        )
        if res.get("ok") and isinstance(res.get("resource"), str):
            canonical = res["resource"]
            if canonical not in self._acquired_leases:
                self._acquired_leases.append(canonical)
        return res

    def release(
        self,
        resource: Optional[str] = None,
        release_all: bool = False,
    ) -> Dict[str, Any]:
        """Release a specific lease or all leases held by `self.holder`."""
        if self.is_stopped():
            return self._stop_refusal()

        res = self.coordinator.release(
            resource=resource,
            holder=self.holder,
            release_all=release_all,
        )
        if res.get("ok"):
            released_keys = set(res.get("released", []))
            self._acquired_leases = [
                k for k in self._acquired_leases if k not in released_keys
            ]
        return res

    def resources(self) -> Dict[str, Any]:
        """Return active pruned resource leases and sequence watermarks (read-only)."""
        return self.coordinator.list_state()

    # --------------------------------------------------------------------------
    # Read-Only Verification (Cross-Worktree Conflicts & DDD Boundaries)
    # --------------------------------------------------------------------------
    def check_conflicts(
        self,
        base: str = "origin/main",
        migration_dir: Optional[str] = None,
        adr_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Scan git worktrees for duplicate migration/ADR prefixes & shared lockfiles."""
        return self.coordinator.check_conflicts(
            base=base,
            migration_dir=migration_dir,
            adr_dir=adr_dir,
            repo_root=self.root,
        )

    def check_ddd(self) -> Dict[str, Any]:
        """Verify DDD Bounded Context boundaries (delegates to `pact.ddd` if present)."""
        if self.is_stopped():
            return self._stop_refusal()
        return run_verify(self.root, mode="ddd")["checks"]["ddd"]
