#!/usr/bin/env python3
# ==============================================================================
# MAGI_0 - DECLARATIVE SANDBOXED SCRIPTING ENGINE (BWRAP + OSS TOOLS)
# ==============================================================================
# PROGRAM:       magi_0/script_runner.py
# PROGRAMMER:    Magi Pact Open Contributors
# LAST MODIFIED: 2026-12-07
# PURPOSE:       Zero-dependency declarative script runner for MAGI_0 with
#                strict argv-only execution (shell=False), argument allowlists,
#                comms/STOP latch enforcement for mutating recipes, open-source
#                tool discovery (bwrap, rg, uv, git, jq), optional bubblewrap
#                (bwrap) kernel sandboxing, and bounded JSON receipts.
#
# CHANGE HISTORY:
#   2026-12-07  Magi 0  Initial declarative sandboxed script runner & receipts.
# ==============================================================================

"""Declarative sandboxed scripting engine (justfile-style + bwrap OSS sandbox).

Loads named recipes from ``magi_scripts.json``, validates argv lists and
explicitly allowed arguments, enforces the ``comms/STOP`` emergency brake on
mutating recipes, optionally wraps execution in ``bwrap`` (bubblewrap), and
emits tamper-evident bounded JSON execution receipts.

CLI usage:
    python3 script_runner.py init [--repo PATH] [--force]
    python3 script_runner.py list [--repo PATH] [--json]
    python3 script_runner.py run <recipe> [--repo PATH] [--json] [--arg ARG ...]
    python3 script_runner.py tools [--json]
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ------------------------------------------------------------------------------
# Constants & Starter Manifest
# ------------------------------------------------------------------------------
# Default recipe manifest filename at the repository root.
SCRIPTS_CONFIG_FILENAME: str = "magi_scripts.json"

# Maximum config file read size (1 MB) to prevent unbounded memory usage.
MAX_CONFIG_BYTES: int = 1 * 1024 * 1024

# Maximum characters retained per stdout/stderr stream in JSON receipts.
MAX_OUTPUT_CHARS: int = 65536

# Truncation marker appended when stdout or stderr exceeds MAX_OUTPUT_CHARS.
TRUNCATION_MARKER: str = "\n...[TRUNCATED]..."

# Supported sandbox modes for recipes.
VALID_SANDBOX_MODES: Tuple[str, ...] = ("auto", "bwrap", "none")

# Open-source CLI tools inspected by detect_oss_tools().
OSS_TOOL_NAMES: Tuple[str, ...] = ("bwrap", "rg", "uv", "git", "jq")

# Default timeout in seconds when a recipe omits timeout_sec.
DEFAULT_TIMEOUT_SEC: int = 60

# Starter manifest written by `script_runner.py init`.
STARTER_SCRIPTS_CONFIG: Dict[str, Dict[str, Any]] = {
    "test": {
        "cmd": ["python3", "-m", "unittest", "discover", "-s", "tests", "-v"],
        "description": "Run the stdlib unittest discovery suite.",
        "timeout_sec": 60,
        "read_only": True,
        "sandbox": "auto",
        "allowed_args": ["-f", "--failfast", "-v"],
    },
    "lint": {
        "cmd": ["python3", "check_magi0.py", "--skip-tests"],
        "description": "Run Rule 16, PII/secret, and handoff static gates.",
        "timeout_sec": 60,
        "read_only": True,
        "sandbox": "auto",
        "allowed_args": [],
    },
    "status": {
        "cmd": ["git", "status", "--short"],
        "description": "Show concise working tree status.",
        "timeout_sec": 15,
        "read_only": True,
        "sandbox": "auto",
        "allowed_args": ["-b", "--branch"],
    },
}


# ------------------------------------------------------------------------------
# Open-Source Tool Detection & Bubblewrap (bwrap) Probing
# ------------------------------------------------------------------------------
def _read_tool_version(tool_path: str) -> Optional[str]:
    """Return the first line of ``<tool> --version`` safely, or None on failure.

    Args:
        tool_path: Resolved executable path on disk.

    Returns:
        Optional[str]: Version string or None.
    """
    # Step 3: Execute probe with shell=False and short timeout; fail closed on errors.
    try:
        proc = subprocess.run(
            [tool_path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    combined = (proc.stdout or proc.stderr or "").strip()
    if not combined:
        return None
    return combined.splitlines()[0][:120]


def probe_bwrap(bwrap_path: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Verify whether ``bwrap`` is installed and functional in the current kernel.

    Executes a minimal unprivileged ``bwrap --unshare-net ... -- true`` probe
    to confirm user namespaces and bind mounts succeed in this environment.

    Args:
        bwrap_path: Optional explicit path to the ``bwrap`` executable.

    Returns:
        Tuple[bool, Optional[str]]: ``(is_functional, resolved_bwrap_path)``.
    """
    # Step 1: Resolve bwrap from PATH or standard Linux /usr/bin/bwrap location.
    resolved = bwrap_path or shutil.which("bwrap")
    if not resolved:
        fallback = Path("/usr/bin/bwrap")
        if fallback.is_file():
            resolved = str(fallback)
    if not resolved:
        return False, None

    # Step 2: Run a minimal read-only namespace probe to confirm kernel support.
    probe_cmd = [
        resolved,
        "--unshare-net",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind-try",
        "/bin",
        "/bin",
        "--ro-bind-try",
        "/lib",
        "/lib",
        "--ro-bind-try",
        "/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--",
        "true",
    ]
    # Step 3: Execute probe with shell=False and short timeout; fail closed on errors.
    try:
        proc = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            check=False,
        )
        return proc.returncode == 0, resolved
    except (OSError, subprocess.SubprocessError):
        return False, resolved


def detect_oss_tools() -> Dict[str, Dict[str, Any]]:
    """Detect open-source CLI tools on PATH (``bwrap``, ``rg``, ``uv``, ``git``, ``jq``).

    Returns:
        Dict[str, Dict[str, Any]]: Per-tool availability, path, version, and
        (for ``bwrap``) live kernel sandbox probe status.
    """
    report: Dict[str, Dict[str, Any]] = {}
    for tool in OSS_TOOL_NAMES:
        # Resolve executable path on PATH and query its --version banner safely.
        found = shutil.which(tool)
        entry: Dict[str, Any] = {
            "available": found is not None,
            "path": found,
            "version": _read_tool_version(found) if found else None,
        }
        # For bubblewrap, also run a live kernel namespace functionality probe.
        if tool == "bwrap":
            functional, resolved = probe_bwrap(found)
            entry["available"] = resolved is not None
            entry["path"] = resolved
            entry["functional"] = functional
        report[tool] = entry
    return report


# ------------------------------------------------------------------------------
# Manifest Loading, Validation & Scaffolding
# ------------------------------------------------------------------------------
def validate_recipe(name: str, recipe: Any) -> Dict[str, Any]:
    """Validate and normalize a single declarative recipe definition.

    Strictly rejects raw shell strings (``cmd`` must be a non-empty list of
    non-empty strings with no NUL bytes) and validates ``sandbox``,
    ``timeout_sec``, ``read_only``, and ``allowed_args``.

    Args:
        name: Recipe name.
        recipe: Raw recipe mapping from ``magi_scripts.json``.

    Returns:
        Dict[str, Any]: Normalized recipe dictionary.

    Raises:
        ValueError: If any recipe field violates safety or schema constraints.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Recipe name must be a non-empty string")
    if not isinstance(recipe, dict):
        raise ValueError(f"Recipe '{name}' must be a JSON object")

    cmd = recipe.get("cmd")
    # Explicitly reject raw shell strings to guarantee shell=False execution.
    if isinstance(cmd, str):
        raise ValueError(
            f"Recipe '{name}' uses a raw shell string; 'cmd' must be a list of argv strings"
        )
    if not isinstance(cmd, list) or not cmd:
        raise ValueError(f"Recipe '{name}' must define a non-empty 'cmd' list")
    for idx, token in enumerate(cmd):
        if not isinstance(token, str) or not token or "\x00" in token:
            raise ValueError(
                f"Recipe '{name}' has invalid argv element at index {idx}"
            )

    # Validate human-readable description string.
    description = recipe.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"Recipe '{name}' description must be a string")

    # Validate positive numeric timeout (rejecting booleans which subclass int).
    timeout_sec = recipe.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or timeout_sec <= 0:
        raise ValueError(f"Recipe '{name}' timeout_sec must be a positive number")

    # Validate read_only flag (controls comms/STOP gating and bwrap bind mode).
    read_only = recipe.get("read_only", True)
    if not isinstance(read_only, bool):
        raise ValueError(f"Recipe '{name}' read_only must be a boolean")

    # Validate sandbox policy (auto fallback, strict bwrap, or none).
    sandbox = recipe.get("sandbox", "auto")
    if sandbox not in VALID_SANDBOX_MODES:
        raise ValueError(
            f"Recipe '{name}' sandbox must be one of {VALID_SANDBOX_MODES}, got {sandbox!r}"
        )

    # Validate explicit argument allowlist for optional runtime flags.
    allowed_args = recipe.get("allowed_args", [])
    if not isinstance(allowed_args, list) or not all(
        isinstance(a, str) and "\x00" not in a for a in allowed_args
    ):
        raise ValueError(f"Recipe '{name}' allowed_args must be a list of strings")

    return {
        "cmd": list(cmd),
        "description": description,
        "timeout_sec": timeout_sec,
        "read_only": read_only,
        "sandbox": sandbox,
        "allowed_args": list(allowed_args),
    }


def load_scripts_config(repo_root: Path) -> Dict[str, Dict[str, Any]]:
    """Load and validate ``<repo_root>/magi_scripts.json``.

    Returns an empty recipe dict if ``magi_scripts.json`` does not exist yet.
    Fails closed on symlinks, oversized files, invalid JSON, or invalid recipes.

    Args:
        repo_root: Repository root directory.

    Returns:
        Dict[str, Dict[str, Any]]: Validated mapping of recipe names to configs.

    Raises:
        ValueError: If the manifest is symlinked, malformed, or fails validation.
    """
    root = Path(repo_root)
    config_path = root / SCRIPTS_CONFIG_FILENAME

    # Step 1: Fail closed if manifest is a symlink or absent.
    if config_path.is_symlink():
        raise ValueError(f"Refusing to load symlinked scripts manifest: {config_path}")

    if not config_path.exists():
        return {}

    # Step 2: Enforce bounded file size before reading JSON into memory.
    try:
        size = config_path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Cannot stat scripts manifest: {exc}") from exc
    if size > MAX_CONFIG_BYTES:
        raise ValueError(f"Scripts manifest exceeds {MAX_CONFIG_BYTES} byte cap")

    # Step 3: Parse JSON and validate every recipe entry.
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid scripts manifest JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError("Scripts manifest root must be a JSON object")

    # Support either top-level recipe map or {"recipes": {...}} wrapper.
    recipes_raw = raw.get("recipes", raw) if "recipes" in raw and isinstance(raw["recipes"], dict) else raw
    validated: Dict[str, Dict[str, Any]] = {}
    for name, recipe in recipes_raw.items():
        validated[name] = validate_recipe(name, recipe)
    return validated


def init_scripts_config(repo_root: Path, force: bool = False) -> Path:
    """Scaffold a starter ``magi_scripts.json`` with ``test``, ``lint``, ``status``.

    Args:
        repo_root: Repository root directory.
        force: Overwrite existing manifest when True.

    Returns:
        Path: Path to the written manifest file.

    Raises:
        FileExistsError: If manifest exists and ``force`` is False.
        ValueError: If the target path is a symlink.
    """
    root = Path(repo_root)
    config_path = root / SCRIPTS_CONFIG_FILENAME
    if config_path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {config_path}")
    if config_path.exists() and not force:
        raise FileExistsError(f"{config_path} already exists (use --force to overwrite)")

    root.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(copy.deepcopy(STARTER_SCRIPTS_CONFIG), indent=2) + "\n"
    config_path.write_text(rendered, encoding="utf-8")
    return config_path


# ------------------------------------------------------------------------------
# Sandboxed Execution, STOP Latch & Receipt Generation
# ------------------------------------------------------------------------------
def stop_latch_active(repo_root: Path) -> bool:
    """Check whether the MAGI_0 emergency brake (``comms/STOP``) is engaged.

    Treats a symlinked ``comms/STOP`` as active (fail-closed).

    Args:
        repo_root: Repository root directory.

    Returns:
        bool: True if ``comms/STOP`` exists or is a symlink.
    """
    stop_path = Path(repo_root) / "comms" / "STOP"
    return stop_path.exists() or stop_path.is_symlink()


def _truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    """Bound stdout/stderr strings to ``max_chars`` to keep receipts compact.

    Args:
        text: Raw captured output text.
        max_chars: Maximum allowed character count.

    Returns:
        str: Original or truncated string with marker.
    """
    if len(text) <= max_chars:
        return text
    keep = max(0, max_chars - len(TRUNCATION_MARKER))
    return text[:keep] + TRUNCATION_MARKER


def _compute_command_sha256(argv: Sequence[str]) -> str:
    """Compute a deterministic SHA-256 hex digest over the canonical argv list.

    Args:
        argv: Exact command argument vector.

    Returns:
        str: Lowercase 64-character SHA-256 hex digest.
    """
    canonical = json.dumps(list(argv), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_bwrap_command(
    bwrap_path: str,
    repo_root: Path,
    cmd: Sequence[str],
    read_only: bool,
) -> List[str]:
    """Construct a network-isolated ``bwrap`` invocation wrapping ``cmd``.

    Mounts system read-only directories, a fresh ``/tmp``, and binds
    ``repo_root`` either read-only (``--ro-bind``) or read-write (``--bind``)
    depending on the recipe's ``read_only`` flag.

    Args:
        bwrap_path: Resolved path to ``bwrap``.
        repo_root: Resolved repository root directory.
        cmd: Target command argv list.
        read_only: Whether ``repo_root`` should be mounted read-only.

    Returns:
        List[str]: Complete ``bwrap`` argv list.
    """
    # Normalize repository root and select read-only vs read-write bind flag.
    root_str = str(repo_root.resolve())
    repo_bind_flag = "--ro-bind" if read_only else "--bind"

    # Build network-isolated (--unshare-net) namespace with read-only system trees.
    wrapped: List[str] = [
        bwrap_path,
        "--unshare-net",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind-try",
        "/bin",
        "/bin",
        "--ro-bind-try",
        "/lib",
        "/lib",
        "--ro-bind-try",
        "/lib64",
        "/lib64",
        "--ro-bind-try",
        "/etc",
        "/etc",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]

    # If the target executable or active Python runtime lives outside standard
    # system roots (e.g., GitHub Actions /opt/hostedtoolcache, uv, mise, venv),
    # bind its prefix directory read-only so shared libraries (libpython) resolve.
    standard_prefixes = ("/usr", "/bin", "/lib", "/lib64", "/etc", root_str)
    extra_ro_dirs: List[str] = []
    exe_path = shutil.which(cmd[0]) if cmd else None
    if exe_path:
        resolved_exe = Path(exe_path).resolve()
        exe_parent = resolved_exe.parent
        # When an executable sits in a .../bin directory, bind its prefix root.
        prefix_dir = exe_parent.parent if exe_parent.name == "bin" else exe_parent
        extra_ro_dirs.append(str(prefix_dir))
    for runtime_prefix in (sys.base_prefix, sys.prefix):
        if runtime_prefix:
            extra_ro_dirs.append(str(Path(runtime_prefix).resolve()))

    seen_ro: set[str] = set()
    for candidate in extra_ro_dirs:
        if candidate in seen_ro or candidate == "/":
            continue
        if any(candidate == p or candidate.startswith(p + "/") for p in standard_prefixes):
            continue
        seen_ro.add(candidate)
        wrapped.extend(["--ro-bind-try", candidate, candidate])

    # Bind repository root at its canonical path and chdir into it before exec.
    wrapped.extend(
        [
            repo_bind_flag,
            root_str,
            root_str,
            "--chdir",
            root_str,
            "--",
            *cmd,
        ]
    )
    return wrapped


def _make_receipt(
    recipe_name: str,
    exit_code: int,
    duration_ms: int,
    sandbox_used: bool,
    stdout: str,
    stderr: str,
    argv: Sequence[str],
    ok: bool,
) -> Dict[str, Any]:
    """Assemble a canonical bounded JSON execution receipt.

    Args:
        recipe_name: Name of the executed recipe.
        exit_code: Process return code (or -1 on preflight refusal/timeout).
        duration_ms: Elapsed execution time in milliseconds.
        sandbox_used: True if executed inside ``bwrap``.
        stdout: Captured standard output.
        stderr: Captured standard error or refusal message.
        argv: Command argv vector hashed for ``command_sha256``.
        ok: Overall success boolean.

    Returns:
        Dict[str, Any]: Structured execution receipt.
    """
    return {
        "recipe": recipe_name,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "sandbox_used": sandbox_used,
        "stdout": _truncate_output(stdout),
        "stderr": _truncate_output(stderr),
        "command_sha256": _compute_command_sha256(argv),
        "ok": ok,
    }


def run_recipe(
    recipe_name: str,
    repo_root: Path,
    recipes: Optional[Dict[str, Dict[str, Any]]] = None,
    extra_args: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Execute a declarative recipe with security checks and return a receipt.

    Enforces:
      - Recipe existence and argv-only validation (no raw shell strings).
      - Strict ``allowed_args`` allowlist for any ``extra_args``.
      - ``comms/STOP`` emergency latch refusal for non-read-only recipes.
      - ``bwrap`` sandboxing according to ``sandbox`` (``auto``, ``bwrap``, ``none``).
      - Process timeout and bounded stdout/stderr caps.

    Args:
        recipe_name: Name of the recipe to run.
        repo_root: Repository root working directory.
        recipes: Optional pre-loaded recipe map (loaded from disk if omitted).
        extra_args: Optional extra CLI arguments validated against ``allowed_args``.

    Returns:
        Dict[str, Any]: Structured JSON-serializable execution receipt.
    """
    root = Path(repo_root).resolve()
    start_ns = time.monotonic_ns()

    # Step 0: Load manifest on demand and look up the requested recipe.
    if recipes is None:
        try:
            recipes = load_scripts_config(root)
        except ValueError as exc:
            return _make_receipt(
                recipe_name=recipe_name,
                exit_code=-1,
                duration_ms=0,
                sandbox_used=False,
                stdout="",
                stderr=f"Manifest error: {exc}",
                argv=[recipe_name],
                ok=False,
            )

    # Reject unknown recipe names immediately with a structured failure receipt.
    if recipe_name not in recipes:
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=-1,
            duration_ms=0,
            sandbox_used=False,
            stdout="",
            stderr=f"Unknown recipe: '{recipe_name}'",
            argv=[recipe_name],
            ok=False,
        )

    # Re-validate recipe even when passed programmatically to guarantee safety.
    try:
        recipe = validate_recipe(recipe_name, recipes[recipe_name])
    except ValueError as exc:
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=-1,
            duration_ms=0,
            sandbox_used=False,
            stdout="",
            stderr=f"Invalid recipe: {exc}",
            argv=[recipe_name],
            ok=False,
        )

    # Step 1: Validate every extra argument against the recipe's allowlist.
    supplied_args = list(extra_args or [])
    allowed_set = set(recipe["allowed_args"])
    for arg in supplied_args:
        if not isinstance(arg, str) or "\x00" in arg or arg not in allowed_set:
            return _make_receipt(
                recipe_name=recipe_name,
                exit_code=-1,
                duration_ms=0,
                sandbox_used=False,
                stdout="",
                stderr=f"Denied: unapproved argument {arg!r} for recipe '{recipe_name}'",
                argv=recipe["cmd"] + supplied_args,
                ok=False,
            )

    full_cmd = list(recipe["cmd"]) + supplied_args

    # Step 2: Honor comms/STOP latch before executing any non-read-only recipe.
    if not recipe["read_only"] and stop_latch_active(root):
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=-1,
            duration_ms=0,
            sandbox_used=False,
            stdout="",
            stderr=(
                f"Denied: comms/STOP emergency latch is active; refusing to run "
                f"mutating recipe '{recipe_name}'"
            ),
            argv=full_cmd,
            ok=False,
        )

    # Step 3: Resolve bubblewrap sandbox mode (auto | bwrap | none).
    sandbox_mode = recipe["sandbox"]
    sandbox_used = False
    exec_argv = list(full_cmd)

    if sandbox_mode in ("auto", "bwrap"):
        bwrap_ok, bwrap_path = probe_bwrap()
        if bwrap_ok and bwrap_path:
            exec_argv = build_bwrap_command(
                bwrap_path=bwrap_path,
                repo_root=root,
                cmd=full_cmd,
                read_only=recipe["read_only"],
            )
            sandbox_used = True
        elif sandbox_mode == "bwrap":
            # Fail closed when bwrap is explicitly required but unavailable.
            return _make_receipt(
                recipe_name=recipe_name,
                exit_code=-1,
                duration_ms=0,
                sandbox_used=False,
                stdout="",
                stderr=(
                    f"Denied: recipe '{recipe_name}' requires sandbox='bwrap', "
                    f"but bwrap is unavailable or blocked by the current kernel"
                ),
                argv=full_cmd,
                ok=False,
            )

    # Step 4: Execute with shell=False and enforce timeout_sec.
    # Step 3: Execute probe with shell=False and short timeout; fail closed on errors.
    try:
        proc = subprocess.run(
            exec_argv,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=recipe["timeout_sec"],
            shell=False,
            check=False,
        )
        duration_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=proc.returncode,
            duration_ms=duration_ms,
            sandbox_used=sandbox_used,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            argv=full_cmd,
            ok=(proc.returncode == 0),
        )
    # Capture timing and handle TimeoutExpired / OSError with structured receipts.
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
        # Normalize partial stdout/stderr buffers from TimeoutExpired.
        out_str = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err_str = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        timeout_note = f"TimeoutExpired after {recipe['timeout_sec']}s"
        combined_err = f"{err_str}\n{timeout_note}".strip()
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=-1,
            duration_ms=duration_ms,
            sandbox_used=sandbox_used,
            stdout=out_str,
            stderr=combined_err,
            argv=full_cmd,
            ok=False,
        )
    except OSError as exc:
        # Handle missing executable or permission denied cleanly without crashing.
        duration_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
        return _make_receipt(
            recipe_name=recipe_name,
            exit_code=-1,
            duration_ms=duration_ms,
            sandbox_used=sandbox_used,
            stdout="",
            stderr=f"Execution failed: {exc}",
            argv=full_cmd,
            ok=False,
        )


# ------------------------------------------------------------------------------
# CLI Entrypoint
# ------------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the declarative sandboxed script runner CLI.

    Args:
        argv: Optional CLI argument list (defaults to ``sys.argv[1:]``).

    Returns:
        int: Process exit code (0 on success, 1 on failure).
    """
    parser = argparse.ArgumentParser(
        description="MAGI_0 declarative sandboxed scripting engine (bwrap + OSS tools)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Subcommand: init
    p_init = sub.add_parser("init", help="Scaffold starter magi_scripts.json manifest.")
    p_init.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing manifest")

    # Subcommand: list
    p_list = sub.add_parser("list", help="List available recipes from magi_scripts.json.")
    p_list.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_list.add_argument("--json", action="store_true", help="Emit JSON output")

    # Subcommand: run
    p_run = sub.add_parser("run", help="Execute a named recipe and emit a receipt.")
    p_run.add_argument("recipe", help="Recipe name to execute")
    p_run.add_argument("--repo", default=".", help="Repository root path (default: .)")
    p_run.add_argument("--json", action="store_true", help="Emit JSON receipt")
    p_run.add_argument(
        "--arg",
        dest="extra_args",
        action="append",
        default=[],
        help="Extra allowlisted argument to append to recipe cmd (repeatable)",
    )

    # Subcommand: tools
    p_tools = sub.add_parser("tools", help="Detect open-source CLI tools on PATH.")
    p_tools.add_argument("--json", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)

    # Step 1: Route `tools` subcommand (does not require a repository manifest).
    if args.command == "tools":
        tools = detect_oss_tools()
        if args.json:
            print(json.dumps(tools, indent=2))
        else:
            for name, info in tools.items():
                status = "OK" if info["available"] else "MISSING"
                extra = ""
                if name == "bwrap" and info["available"]:
                    extra = f" (functional={info.get('functional', False)})"
                ver = f" [{info['version']}]" if info.get("version") else ""
                print(f"{name:6s}  {status:7s}{extra}{ver}")
        return 0

    # Resolve target repository directory for init, list, and run subcommands.
    repo_root = Path(args.repo).resolve()

    # Step 2: Route `init` subcommand to scaffold starter magi_scripts.json.
    if args.command == "init":
        try:
            written = init_scripts_config(repo_root, force=args.force)
        except (FileExistsError, ValueError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        print(f"[OK] Scaffolded scripts manifest at {written}")
        return 0

    # Step 3: Route `list` subcommand to display validated manifest recipes.
    if args.command == "list":
        try:
            recipes = load_scripts_config(repo_root)
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(recipes, indent=2))
        else:
            if not recipes:
                print("No recipes configured (run 'script_runner.py init' to scaffold).")
            else:
                for name in sorted(recipes.keys()):
                    rec = recipes[name]
                    ro_tag = "ro" if rec["read_only"] else "rw"
                    print(
                        f"{name:14s} [{ro_tag}, sandbox={rec['sandbox']}] "
                        f"{rec['description']}"
                    )
        return 0

    # Step 4: Route `run` subcommand and emit human-readable or JSON receipt.
    if args.command == "run":
        receipt = run_recipe(
            recipe_name=args.recipe,
            repo_root=repo_root,
            extra_args=args.extra_args,
        )
        if args.json:
            print(json.dumps(receipt, indent=2))
        else:
            status = "PASS" if receipt["ok"] else "FAIL"
            print(
                f"[{status}] {receipt['recipe']} "
                f"(exit={receipt['exit_code']}, {receipt['duration_ms']}ms, "
                f"sandbox={receipt['sandbox_used']})"
            )
            if receipt["stdout"]:
                print(receipt["stdout"].rstrip())
            if receipt["stderr"]:
                print(receipt["stderr"].rstrip(), file=sys.stderr)
        return 0 if receipt["ok"] else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
