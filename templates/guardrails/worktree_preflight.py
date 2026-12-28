#!/usr/bin/env python3
"""Stdlib-only worktree and host resource pre-flight guardrail.

Checks three operational budgets before launching parallel coding-agent worktrees:

1. Concurrent secondary Git worktree cap across explicit repos and optional
   scan roots (default cap: 6, excluding primary checkouts and prunable entries,
   deduplicated by shared Git common-dir identity).
2. Free disk floor across configured mount paths (default: 20 GiB on `/`).
3. Swap usage thresholds on macOS (`sysctl vm.swapusage`) and Linux
   (`/proc/meminfo`), with warning and hard-stop limits.

All probes fail closed: unreadable disk paths, failing Git or sysctl calls,
missing `/proc/meminfo` fields, or unsupported swap platforms report probe
errors and exit non-zero rather than silently passing.

Exit codes:
    0  All checks passed (or warn-only without --fail-on-warn).
    2  Guardrail threshold exceeded (worktree cap, disk floor, or swap limit).
    1  Usage error or fail-closed probe error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    NoReturn,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

KIB = 1024
MIB = 1024**2
GIB = 1024**3

DEFAULT_MAX_WORKTREES = 6
DEFAULT_MIN_DISK_FREE_GIB = 20.0
DEFAULT_SWAP_WARN_GIB = 2.0
DEFAULT_SWAP_MAX_GIB = 4.0
DEFAULT_SCAN_DEPTH = 2
GIT_TIMEOUT_SECONDS = 15

SWAP_UNITS: Dict[str, int] = {
    "": 1,
    "K": KIB,
    "M": MIB,
    "G": GIB,
    "T": 1024**4,
    "P": 1024**5,
}

SCAN_SKIP_DIRS: FrozenSet[str] = frozenset(
    {
        ".git",
        ".tmp",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".ruff_cache",
        ".mypy_cache",
        ".pytest_cache",
    }
)


class _PreflightArgumentParser(argparse.ArgumentParser):
    """ArgumentParser normalizing usage errors to exit code 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def _fs_identity(
    path: Union[str, Path], *, follow_symlinks: bool = True
) -> Union[Tuple[int, int], str]:
    try:
        info = os.stat(path) if follow_symlinks else os.lstat(path)
        return (info.st_dev, info.st_ino)
    except OSError:
        return str(path)


def _run_git(
    repo: Path, args: Sequence[str], *, timeout: int = GIT_TIMEOUT_SECONDS
) -> str:
    try:
        proc = subprocess.run(
            ["git", "--literal-pathspecs", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise RuntimeError(f"git unavailable or timed out for {repo}: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"git exited {proc.returncode}"
        raise RuntimeError(f"git {' '.join(args)} failed for {repo}: {detail}")
    return proc.stdout


def parse_worktree_porcelain(raw: str) -> List[Dict[str, Any]]:
    """Parse `git worktree list --porcelain -z` into ordered worktree records."""
    records: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for token in raw.split("\0"):
        if not token:
            continue
        if token.startswith("worktree "):
            if current is not None:
                records.append(current)
            current = {
                "path": token[len("worktree ") :],
                "branch": None,
                "prunable": False,
                "bare": False,
                "locked": False,
            }
        elif current is not None:
            if token == "bare":
                current["bare"] = True
            elif token == "prunable" or token.startswith("prunable "):
                current["prunable"] = True
            elif token == "locked" or token.startswith("locked "):
                current["locked"] = True
            elif token.startswith("branch refs/heads/"):
                current["branch"] = token[len("branch refs/heads/") :]
    if current is not None:
        records.append(current)
    return records


def _is_git_checkout_marker(git_entry: Path) -> bool:
    if git_entry.is_symlink():
        return False
    if git_entry.is_dir():
        return (git_entry / "HEAD").is_file()
    if git_entry.is_file():
        try:
            with open(git_entry, "rb") as handle:
                return handle.read(7) == b"gitdir:"
        except OSError:
            return False
    return False


def discover_repos_under(
    roots: Sequence[Union[str, Path]],
    *,
    max_depth: int = DEFAULT_SCAN_DEPTH,
) -> Tuple[List[Path], List[str]]:
    """Discover Git checkouts (including --separate-git-dir gitfiles) without crossing symlinks."""
    if max_depth < 0:
        raise ValueError(f"max_depth must be >= 0, got {max_depth}")

    repos: List[Path] = []
    errors: List[str] = []
    repo_keys: Set[Union[Tuple[int, int], str]] = set()
    seen_depth: Dict[Union[Tuple[int, int], str], int] = {}

    def walk(path: Path, depth: int) -> None:
        key = _fs_identity(path, follow_symlinks=False)
        prev = seen_depth.get(key)
        if prev is not None and prev <= depth:
            return
        seen_depth[key] = depth

        git_entry = path / ".git"
        if _is_git_checkout_marker(git_entry):
            if key not in repo_keys:
                repo_keys.add(key)
                repos.append(path)
            return

        if depth >= max_depth:
            return

        try:
            with os.scandir(path) as entries:
                children = sorted(entries, key=lambda item: item.name)
        except OSError as exc:
            errors.append(f"cannot scan directory {path}: {exc}")
            return

        for entry in children:
            if entry.name in SCAN_SKIP_DIRS or entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError as exc:
                errors.append(f"cannot inspect {entry.path}: {exc}")
                continue
            walk(Path(entry.path), depth + 1)

    for raw_root in roots:
        root_path = Path(raw_root).expanduser()
        if not root_path.is_dir():
            errors.append(f"scan root is not an existing directory: {root_path}")
            continue
        walk(root_path.resolve(), 0)

    return repos, errors


def count_secondary_worktrees(
    repos: Sequence[Union[str, Path]] = (),
    *,
    scan_roots: Sequence[Union[str, Path]] = (),
    scan_depth: int = DEFAULT_SCAN_DEPTH,
) -> Dict[str, Any]:
    """Count active secondary Git worktrees across repos and scan roots.

    Excludes each repository's primary checkout (first porcelain record) and
    any prunable entries. Deduplicates repositories by `--git-common-dir`.
    Fails closed by recording probe errors for inaccessible or broken repos.
    """
    candidates: List[Path] = []
    errors: List[str] = []

    for raw_repo in repos:
        repo_path = Path(raw_repo).expanduser()
        if not repo_path.is_dir():
            errors.append(f"repository directory not found: {repo_path}")
            continue
        candidates.append(repo_path.resolve())

    discovered, scan_errors = discover_repos_under(scan_roots, max_depth=scan_depth)
    errors.extend(scan_errors)
    candidates.extend(discovered)

    seen_common: Dict[Union[Tuple[int, int], str], Dict[str, Any]] = {}
    for repo_path in candidates:
        try:
            common_dir = _run_git(
                repo_path,
                ("rev-parse", "--path-format=absolute", "--git-common-dir"),
            ).strip()
            if not common_dir:
                raise RuntimeError("empty --git-common-dir result")
            common_key = _fs_identity(common_dir)
            if common_key in seen_common:
                continue
            porcelain = _run_git(repo_path, ("worktree", "list", "--porcelain", "-z"))
        except RuntimeError as exc:
            errors.append(str(exc))
            continue

        records = parse_worktree_porcelain(porcelain)
        primary_path = records[0]["path"] if records else str(repo_path)
        active_secondary = [rec["path"] for rec in records[1:] if not rec["prunable"]]
        prunable_count = sum(1 for rec in records[1:] if rec["prunable"])
        seen_common[common_key] = {
            "primary": primary_path,
            "common_dir": common_dir,
            "secondary_active": active_secondary,
            "secondary_active_count": len(active_secondary),
            "prunable_excluded": prunable_count,
        }

    repo_reports = sorted(seen_common.values(), key=lambda row: str(row["primary"]))
    total_active = sum(int(row["secondary_active_count"]) for row in repo_reports)
    total_prunable = sum(int(row["prunable_excluded"]) for row in repo_reports)
    return {
        "existing_active": total_active,
        "prunable_excluded": total_prunable,
        "repos_checked": len(repo_reports),
        "repos": repo_reports,
        "errors": errors,
    }


def parse_macos_swapusage(raw: str) -> int:
    """Parse `sysctl vm.swapusage` output and return used swap in bytes."""
    match = re.search(
        r"\bused\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)(?:i?B)?\b",
        raw,
        re.IGNORECASE,
    )
    if match is None:
        raise ValueError("could not parse sysctl vm.swapusage output")
    amount = float(match.group(1))
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("invalid swap amount in sysctl vm.swapusage output")
    unit = match.group(2).upper()
    return int(round(amount * SWAP_UNITS[unit]))


def parse_linux_meminfo_swap(raw: str) -> int:
    """Parse `/proc/meminfo` SwapTotal and SwapFree and return used swap in bytes."""
    total_match = re.search(r"^SwapTotal:\s*([0-9]+)\s*kB\s*$", raw, re.MULTILINE)
    free_match = re.search(r"^SwapFree:\s*([0-9]+)\s*kB\s*$", raw, re.MULTILINE)
    if total_match is None or free_match is None:
        raise ValueError("could not parse SwapTotal and SwapFree from /proc/meminfo")
    total_kib = int(total_match.group(1))
    free_kib = int(free_match.group(1))
    return max(0, total_kib - free_kib) * KIB


def probe_swap_used_bytes(*, platform: Optional[str] = None) -> int:
    """Probe used swap in bytes on macOS or Linux; raise on failure (fail closed)."""
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "vm.swapusage"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise RuntimeError(f"sysctl vm.swapusage unavailable: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            raise RuntimeError(f"sysctl vm.swapusage failed: {detail}")
        return parse_macos_swapusage(proc.stdout)

    if plat.startswith("linux"):
        try:
            raw = Path("/proc/meminfo").read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"could not read /proc/meminfo: {exc}") from exc
        return parse_linux_meminfo_swap(raw)

    raise RuntimeError(f"unsupported platform for swap probe: {plat!r}")


def probe_disk_free_bytes(
    paths: Sequence[str],
) -> List[Tuple[str, Optional[int], Optional[str]]]:
    """Probe free bytes for each configured path; report errors fail-closed."""
    results: List[Tuple[str, Optional[int], Optional[str]]] = []
    for raw_path in paths:
        target = str(Path(raw_path).expanduser())
        try:
            usage = shutil.disk_usage(target)
        except OSError as exc:
            results.append((target, None, str(exc)))
        else:
            results.append((target, int(usage.free), None))
    return results


def _validate_positive_float(
    value: float, label: str, *, allow_zero: bool = False
) -> float:
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if allow_zero:
        if value < 0:
            raise ValueError(f"{label} must be >= 0")
    elif value <= 0:
        raise ValueError(f"{label} must be > 0")
    return float(value)


def run_preflight(
    *,
    repos: Sequence[Union[str, Path]] = (),
    scan_roots: Sequence[Union[str, Path]] = (),
    scan_depth: int = DEFAULT_SCAN_DEPTH,
    planned: int = 0,
    max_worktrees: int = DEFAULT_MAX_WORKTREES,
    disk_paths: Sequence[str] = ("/",),
    min_disk_free_gib: float = DEFAULT_MIN_DISK_FREE_GIB,
    swap_warn_gib: float = DEFAULT_SWAP_WARN_GIB,
    swap_max_gib: float = DEFAULT_SWAP_MAX_GIB,
    fail_on_warn: bool = False,
    platform: Optional[str] = None,
    disk_probe_fn: Callable[
        [Sequence[str]], List[Tuple[str, Optional[int], Optional[str]]]
    ] = probe_disk_free_bytes,
    swap_probe_fn: Optional[Callable[[], int]] = None,
) -> Tuple[Dict[str, Any], int]:
    """Run worktree, disk, and swap pre-flight checks with fail-closed semantics."""
    if isinstance(max_worktrees, bool) or max_worktrees < 1:
        raise ValueError(f"max_worktrees must be >= 1, got {max_worktrees}")
    if isinstance(planned, bool) or planned < 0:
        raise ValueError(f"planned must be >= 0, got {planned}")
    if isinstance(scan_depth, bool) or scan_depth < 0:
        raise ValueError(f"scan_depth must be >= 0, got {scan_depth}")
    if not disk_paths:
        raise ValueError("at least one disk path is required")
    min_disk_free_gib = _validate_positive_float(min_disk_free_gib, "min_disk_free_gib")
    swap_warn_gib = _validate_positive_float(
        swap_warn_gib, "swap_warn_gib", allow_zero=True
    )
    swap_max_gib = _validate_positive_float(
        swap_max_gib, "swap_max_gib", allow_zero=True
    )
    if swap_warn_gib > swap_max_gib:
        raise ValueError(
            f"swap_warn_gib ({swap_warn_gib}) must not exceed swap_max_gib ({swap_max_gib})"
        )

    probe_errors: List[str] = []
    threshold_failures: List[str] = []
    warnings: List[str] = []

    # 1. Secondary worktree cap check
    wt_report = count_secondary_worktrees(
        repos,
        scan_roots=scan_roots,
        scan_depth=scan_depth,
    )
    existing_active = int(wt_report["existing_active"])
    total_worktrees = existing_active + planned
    wt_errors = list(wt_report["errors"])
    probe_errors.extend(wt_errors)

    if wt_errors:
        wt_status = "error"
    elif total_worktrees > max_worktrees:
        wt_status = "fail"
        threshold_failures.append(
            f"concurrent secondary worktrees {total_worktrees} "
            f"(existing={existing_active} + planned={planned}) exceeds cap {max_worktrees}"
        )
    else:
        wt_status = "ok"

    worktrees_section: Dict[str, Any] = {
        "status": wt_status,
        "existing_active": existing_active,
        "planned": planned,
        "total": total_worktrees,
        "max_concurrent_worktrees": max_worktrees,
        "prunable_excluded": wt_report["prunable_excluded"],
        "repos_checked": wt_report["repos_checked"],
        "repos": wt_report["repos"],
        "errors": wt_errors,
    }

    # 2. Free disk floor check
    disk_rows: List[Dict[str, Any]] = []
    for mount, free_bytes, err in disk_probe_fn(disk_paths):
        if err is not None or free_bytes is None:
            probe_errors.append(
                f"disk free probe failed for {mount}: {err or 'unknown error'}"
            )
            disk_rows.append(
                {
                    "path": mount,
                    "free_gib": None,
                    "min_gib": min_disk_free_gib,
                    "status": "error",
                    "error": err or "unknown error",
                }
            )
            continue
        free_gib = round(free_bytes / GIB, 2)
        if free_bytes < min_disk_free_gib * GIB:
            disk_status = "fail"
            threshold_failures.append(
                f"free disk on {mount} is {free_gib:.2f} GiB (< {min_disk_free_gib:g} GiB minimum)"
            )
        else:
            disk_status = "ok"
        disk_rows.append(
            {
                "path": mount,
                "free_gib": free_gib,
                "min_gib": min_disk_free_gib,
                "status": disk_status,
            }
        )

    # 3. Swap usage threshold check
    try:
        swap_bytes = (
            swap_probe_fn()
            if swap_probe_fn is not None
            else probe_swap_used_bytes(platform=platform)
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        probe_errors.append(f"swap usage probe failed: {exc}")
        swap_section: Dict[str, Any] = {
            "status": "error",
            "used_gib": None,
            "warn_gib": swap_warn_gib,
            "max_gib": swap_max_gib,
            "error": str(exc),
        }
    else:
        used_gib = round(swap_bytes / GIB, 2)
        if swap_bytes > swap_max_gib * GIB:
            swap_status = "fail"
            threshold_failures.append(
                f"swap usage is {used_gib:.2f} GiB (> {swap_max_gib:g} GiB limit)"
            )
        elif swap_bytes > swap_warn_gib * GIB:
            swap_status = "warn"
            warnings.append(
                f"swap usage is {used_gib:.2f} GiB (> {swap_warn_gib:g} GiB warning threshold)"
            )
        else:
            swap_status = "ok"
        swap_section = {
            "status": swap_status,
            "used_gib": used_gib,
            "warn_gib": swap_warn_gib,
            "max_gib": swap_max_gib,
        }

    if probe_errors:
        overall_status = "error"
        exit_code = 1
    elif threshold_failures or (fail_on_warn and warnings):
        overall_status = "fail"
        exit_code = 2
    elif warnings:
        overall_status = "warn"
        exit_code = 0
    else:
        overall_status = "ok"
        exit_code = 0

    payload: Dict[str, Any] = {
        "ok": exit_code == 0,
        "status": overall_status,
        "worktrees": worktrees_section,
        "disk": disk_rows,
        "swap": swap_section,
        "warnings": warnings,
        "failures": threshold_failures,
        "probe_errors": probe_errors,
    }
    return payload, exit_code


def _format_text(payload: Dict[str, Any]) -> str:
    wt = payload["worktrees"]
    swap = payload["swap"]
    lines = [
        f"worktree-preflight: {str(payload['status']).upper()}",
        (
            f"  [{str(wt['status']).upper()}] worktrees: "
            f"existing={wt['existing_active']} + planned={wt['planned']} = {wt['total']} "
            f"(cap={wt['max_concurrent_worktrees']}, repos={wt['repos_checked']}, "
            f"prunable_excluded={wt['prunable_excluded']})"
        ),
    ]
    for row in payload["disk"]:
        if row["free_gib"] is None:
            lines.append(
                f"  [ERROR] disk {row['path']}: {row.get('error', 'probe failed')}"
            )
        else:
            lines.append(
                f"  [{str(row['status']).upper()}] disk {row['path']}: "
                f"{row['free_gib']:.2f} GiB free (min={row['min_gib']:g} GiB)"
            )
    if swap["used_gib"] is None:
        lines.append(f"  [ERROR] swap: {swap.get('error', 'probe failed')}")
    else:
        lines.append(
            f"  [{str(swap['status']).upper()}] swap: {swap['used_gib']:.2f} GiB used "
            f"(warn={swap['warn_gib']:g} GiB, max={swap['max_gib']:g} GiB)"
        )
    for warn in payload["warnings"]:
        lines.append(f"  warning: {warn}")
    for fail in payload["failures"]:
        lines.append(f"  failure: {fail}")
    for err in payload["probe_errors"]:
        lines.append(f"  probe error: {err}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = _PreflightArgumentParser(
        prog="worktree_preflight.py",
        description="Check secondary worktree cap, free disk floor, and swap usage.",
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        help="Git repository path to inspect (repeatable).",
    )
    parser.add_argument(
        "--scan-root",
        action="append",
        default=[],
        help="Parent directory to scan for Git repositories (repeatable).",
    )
    parser.add_argument(
        "--scan-depth",
        type=int,
        default=DEFAULT_SCAN_DEPTH,
        help=f"Maximum directory depth under --scan-root (default: {DEFAULT_SCAN_DEPTH}).",
    )
    parser.add_argument(
        "--planned",
        type=int,
        default=0,
        help="Number of new secondary worktrees planned for this wave (default: 0).",
    )
    parser.add_argument(
        "--max-worktrees",
        type=int,
        default=DEFAULT_MAX_WORKTREES,
        help=f"Maximum concurrent secondary worktrees (default: {DEFAULT_MAX_WORKTREES}).",
    )
    parser.add_argument(
        "--disk-path",
        action="append",
        default=None,
        help="Filesystem path to check for free disk space (repeatable; default: /).",
    )
    parser.add_argument(
        "--min-disk-free-gib",
        type=float,
        default=DEFAULT_MIN_DISK_FREE_GIB,
        help=f"Minimum free disk space in GiB (default: {DEFAULT_MIN_DISK_FREE_GIB:g}).",
    )
    parser.add_argument(
        "--swap-warn-gib",
        type=float,
        default=DEFAULT_SWAP_WARN_GIB,
        help=f"Swap warning threshold in GiB (default: {DEFAULT_SWAP_WARN_GIB:g}).",
    )
    parser.add_argument(
        "--swap-max-gib",
        type=float,
        default=DEFAULT_SWAP_MAX_GIB,
        help=f"Swap hard limit in GiB (default: {DEFAULT_SWAP_MAX_GIB:g}).",
    )
    parser.add_argument(
        "--fail-on-warn",
        action="store_true",
        help="Exit 2 when warnings (such as swap warning threshold) are present.",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    disk_paths = args.disk_path if args.disk_path else ["/"]
    try:
        payload, code = run_preflight(
            repos=args.repo,
            scan_roots=args.scan_root,
            scan_depth=args.scan_depth,
            planned=args.planned,
            max_worktrees=args.max_worktrees,
            disk_paths=disk_paths,
            min_disk_free_gib=args.min_disk_free_gib,
            swap_warn_gib=args.swap_warn_gib,
            swap_max_gib=args.swap_max_gib,
            fail_on_warn=args.fail_on_warn,
        )
    except ValueError as exc:
        if args.format == "json":
            print(
                json.dumps(
                    {"ok": False, "status": "error", "error": str(exc)}, indent=2
                )
            )
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        print(_format_text(payload))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
