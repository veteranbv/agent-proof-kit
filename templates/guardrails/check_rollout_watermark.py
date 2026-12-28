#!/usr/bin/env python3
"""Stdlib-only merged-vs-deployed rollout watermark checker.

Compares first-parent commits (`git log --first-parent -m`) touching
configurable deployable path prefixes against a deploy watermark JSON file so
teams can track undeployed merges separately from Git merges and trigger an
operational pause rule when undeployed debt exceeds a threshold.

Fail-closed evidence separation:
- `in_sync` is reported ONLY when an exact commit boundary is verified as an
  ancestor of the target ref, zero deployable commits follow it, and optional
  live probe statuses (if supplied) have zero incomplete/unavailable entries.
- Missing watermarks, date-only boundaries, `--since-days` fallbacks, shallow
  clones hiding watermark ancestry, non-ancestor watermarks, or unavailable live
  probes set `incomplete = True` and NEVER collapse into `in_sync`.

Exit codes:
    0  `in_sync`, or `pending` at/below `--threshold` with complete evidence
       (unless `--fail-on-pending` is passed).
    2  `pause_recommended` (`pending_count > threshold`), or `--fail-on-pending`
       with `pending_count > 0` and complete evidence.
    1  `incomplete` evidence, usage error, or Git/watermark failure.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import (
    Any,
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

DEFAULT_PAUSE_THRESHOLD = 5
DEFAULT_LIMIT = 50
MAX_WATERMARK_BYTES = 65536
GIT_TIMEOUT_SECONDS = 15

_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_PR_SUFFIX_RE = re.compile(r"\(#(\d+)\)\s*$")
_ISO_DATE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"
    r"(?:[T ](\d{2}:\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:?\d{2})?)?$"
)
_HEALTHY_PROBE_STATES: FrozenSet[str] = frozenset(
    {"ok", "in_sync", "pass", "healthy", "clean"}
)
_INCOMPLETE_PROBE_STATES: FrozenSet[str] = frozenset(
    {"unavailable", "error", "incomplete", "skipped", "unknown"}
)


class _WatermarkArgumentParser(argparse.ArgumentParser):
    """ArgumentParser normalizing usage errors to exit code 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def _run_git(
    repo_root: Path,
    args: Sequence[str],
    *,
    timeout: int = GIT_TIMEOUT_SECONDS,
) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "-c",
                "core.quotepath=false",
                "-c",
                "log.showSignature=false",
                "-C",
                str(repo_root),
                *args,
            ],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git command failed to execute: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _resolve_git_commit(repo_root: Path, ref: str) -> Optional[str]:
    clean = ref.strip()
    if not clean or clean.startswith("-"):
        return None
    rc, out, _ = _run_git(
        repo_root,
        ("rev-parse", "--verify", "--end-of-options", f"{clean}^{{commit}}"),
    )
    sha = out.strip()
    if rc == 0 and _FULL_SHA_RE.fullmatch(sha.lower()):
        return sha
    return None


def _is_shallow_repo(repo_root: Path) -> bool:
    rc, out, _ = _run_git(repo_root, ("rev-parse", "--is-shallow-repository"))
    return rc == 0 and out.strip().lower() == "true"


def _is_ancestor(repo_root: Path, ancestor_sha: str, descendant_sha: str) -> bool:
    rc, _, _ = _run_git(
        repo_root,
        ("merge-base", "--is-ancestor", ancestor_sha, descendant_sha),
    )
    return rc == 0


def _is_valid_iso_date(value: str) -> bool:
    clean = value.strip()
    match = _ISO_DATE_RE.fullmatch(clean)
    if match is None:
        return False
    date_part, hm_part, sec_part, frac_part, tz_part = match.groups()
    normalized = date_part
    if hm_part is not None:
        normalized += f"T{hm_part}"
        if sec_part is not None:
            normalized += f":{sec_part}"
            if frac_part is not None:
                # Normalize fractional seconds to 6 digits for Python 3.9/3.10 fromisoformat.
                normalized += f".{(frac_part + '000000')[:6]}"
        if tz_part is not None:
            if tz_part == "Z":
                normalized += "+00:00"
            elif len(tz_part) == 5:
                normalized += f"{tz_part[:3]}:{tz_part[3:]}"
            else:
                normalized += tz_part
    try:
        datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return True


def _normalize_deployable_paths(raw_paths: Sequence[str]) -> Tuple[str, ...]:
    cleaned: List[str] = []
    seen: Set[str] = set()
    for raw in raw_paths:
        raw_clean = raw.strip().replace("\\", "/")
        if not raw_clean or raw_clean.startswith("/"):
            raise ValueError(
                f"Invalid deployable path prefix {raw!r}: expected repo-relative path"
            )
        trailing_slash = raw_clean.endswith("/")
        parsed = PurePosixPath(raw_clean)
        if ".." in parsed.parts:
            raise ValueError(
                f"Invalid deployable path prefix {raw!r}: expected repo-relative path"
            )
        norm = parsed.as_posix()
        if not norm:
            raise ValueError(
                f"Invalid deployable path prefix {raw!r}: expected repo-relative path"
            )
        if norm != "." and trailing_slash and not norm.endswith("/"):
            norm = norm + "/"
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
    if not cleaned:
        raise ValueError("At least one deployable --path prefix is required")
    return tuple(cleaned)


def _path_matches_prefix(file_path: str, prefix: str) -> bool:
    if prefix == ".":
        return bool(file_path)
    if prefix.endswith("/"):
        return file_path.startswith(prefix)
    return file_path == prefix or file_path.startswith(prefix + "/")


def _matches_any_prefix(file_path: str, prefixes: Sequence[str]) -> bool:
    return any(_path_matches_prefix(file_path, prefix) for prefix in prefixes)


def _resolve_target_ref(
    repo_root: Path,
    requested_ref: Optional[str],
) -> Tuple[str, str]:
    if requested_ref is not None:
        resolved = _resolve_git_commit(repo_root, requested_ref)
        if resolved is None:
            raise ValueError(f"Git ref not found: {requested_ref}")
        return requested_ref, resolved
    for candidate in ("origin/main", "main", "HEAD"):
        resolved = _resolve_git_commit(repo_root, candidate)
        if resolved is not None:
            return candidate, resolved
    raise ValueError("Cannot resolve origin/main, main, or HEAD in repository")


def parse_watermark_json(
    watermark_path: Path,
    repo_root: Path,
) -> Tuple[str, str, Optional[str]]:
    """Parse a JSON deploy watermark file.

    Returns (boundary_type, boundary_value, deployed_at).
    `boundary_type` is either `"watermark_ref"` (exact resolved commit SHA) or
    `"watermark_date"` (ISO date/timestamp only, which marks evidence incomplete).
    """
    stat_info = watermark_path.stat()
    if stat_info.st_size > MAX_WATERMARK_BYTES:
        raise ValueError(
            f"Watermark file exceeds {MAX_WATERMARK_BYTES} bytes: {watermark_path}"
        )
    text = watermark_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Watermark file is empty: {watermark_path}")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in watermark file {watermark_path}: {exc.msg}"
        ) from exc
    if not isinstance(doc, dict):
        raise ValueError(f"Watermark JSON must be an object: {watermark_path}")

    deployed_at_val: Optional[str] = None
    for ts_key in ("deployed_at", "timestamp", "since"):
        raw_ts = doc.get(ts_key)
        if isinstance(raw_ts, str) and raw_ts.strip():
            if not _is_valid_iso_date(raw_ts):
                raise ValueError(
                    f"Watermark {ts_key!r} is not a valid ISO timestamp: {raw_ts!r}"
                )
            deployed_at_val = raw_ts.strip()
            break

    for ref_key in ("commit", "sha", "ref"):
        raw_ref = doc.get(ref_key)
        if isinstance(raw_ref, str) and raw_ref.strip():
            resolved = _resolve_git_commit(repo_root, raw_ref)
            if resolved is None:
                raise ValueError(
                    f"Watermark {ref_key!r} is not a valid commit in repo: {raw_ref!r}"
                )
            return "watermark_ref", resolved, deployed_at_val

    if deployed_at_val is not None:
        return "watermark_date", deployed_at_val, deployed_at_val

    raise ValueError(
        f"Watermark JSON {watermark_path} must define 'commit'/'sha'/'ref' or 'deployed_at'"
    )


def load_live_probe_statuses(path: Path) -> Dict[str, str]:
    """Load optional external live-probe statuses from a JSON object."""
    text = path.read_text(encoding="utf-8")
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError(f"Live status file must be a JSON object: {path}")
    statuses: Dict[str, str] = {}
    for key, value in doc.items():
        if isinstance(value, str) and value.strip():
            statuses[str(key)] = value.strip().lower()
        elif (
            isinstance(value, dict)
            and isinstance(value.get("status"), str)
            and str(value["status"]).strip()
        ):
            statuses[str(key)] = str(value["status"]).strip().lower()
        else:
            raise ValueError(
                f"Live status entry {key!r} must be a non-empty status string or object with 'status'"
            )
    return statuses


def _collect_first_parent_commits(
    repo_root: Path,
    *,
    boundary_type: str,
    boundary_value: str,
    target_sha: str,
    deployable_paths: Sequence[str],
    fetch_limit: int,
) -> List[Dict[str, Any]]:
    git_args: List[str] = [
        "log",
        "-z",
        "--first-parent",
        "-m",
        "--no-renames",
        "--name-only",
        f"--max-count={fetch_limit}",
        "--format=tformat:%x1e%H%x1f%h%x1f%cI%x1f%s",
    ]
    if boundary_type in ("watermark_ref", "git_ref"):
        git_args.append(f"{boundary_value}..{target_sha}")
    else:
        git_args.append(f"--since={boundary_value}")
        git_args.append(target_sha)
    git_args.extend(["--", *deployable_paths])

    rc, out, err = _run_git(repo_root, git_args)
    if rc != 0:
        detail = err.strip() or f"git log exited {rc}"
        raise RuntimeError(f"git log failed: {detail}")

    parsed_records: List[Tuple[str, str, str, str, List[str]]] = []
    current_header: Optional[Tuple[str, str, str, str]] = None
    current_files: List[str] = []
    expect_first_file = False

    def _flush_current() -> None:
        if current_header is not None:
            parsed_records.append((*current_header, list(current_files)))

    for token in out.split("\0"):
        if not token:
            continue
        if token.startswith("\x1e"):
            header = token[1:].split("\x1f", 3)
            if len(header) == 4 and _FULL_SHA_RE.fullmatch(header[0].lower()):
                _flush_current()
                current_header = (header[0], header[1], header[2], header[3])
                current_files = []
                expect_first_file = True
                continue
        if current_header is None:
            continue
        # With `tformat:` + `-z`, Git emits a single leading newline before the
        # first NUL-terminated path of each commit; strip only that separator so
        # filenames containing spaces, tabs, quotes, or backslashes stay verbatim.
        file_name = token[1:] if expect_first_file and token.startswith("\n") else token
        expect_first_file = False
        if file_name:
            current_files.append(file_name)
    _flush_current()

    commits: List[Dict[str, Any]] = []
    seen_shas: Set[str] = set()
    for full_sha, short_sha, merged_at, subject, raw_files in parsed_records:
        if full_sha in seen_shas:
            continue
        touched = sorted(
            {path for path in raw_files if _matches_any_prefix(path, deployable_paths)}
        )
        if not touched:
            continue
        seen_shas.add(full_sha)
        pr_match = _PR_SUFFIX_RE.search(subject)
        pr_number = int(pr_match.group(1)) if pr_match else None
        commits.append(
            {
                "sha": full_sha,
                "short_sha": short_sha,
                "merged_at": merged_at,
                "pr": pr_number,
                "subject": subject,
                "files": touched,
                "files_count": len(touched),
            }
        )
    return commits


def check_rollout_watermark(
    repo_root: Union[str, Path],
    *,
    deployable_paths: Sequence[str],
    watermark_file: Optional[Union[str, Path]] = None,
    since: Optional[str] = None,
    since_days: Optional[int] = None,
    ref: Optional[str] = None,
    threshold: int = DEFAULT_PAUSE_THRESHOLD,
    limit: int = DEFAULT_LIMIT,
    fail_on_pending: bool = False,
    live_probe_statuses: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], int]:
    """Compare first-parent merged deployable commits against a rollout watermark."""
    if isinstance(threshold, bool) or threshold < 0:
        raise ValueError(f"threshold must be >= 0, got {threshold}")
    if isinstance(limit, bool) or limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
    if since_days is not None and (isinstance(since_days, bool) or since_days < 1):
        raise ValueError(f"since_days must be >= 1, got {since_days}")

    repo = Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise ValueError(f"Repository directory not found: {repo}")
    prefixes = _normalize_deployable_paths(deployable_paths)
    target_ref, target_sha = _resolve_target_ref(repo, ref)

    incomplete_reasons: List[str] = []
    live_drift_reasons: List[str] = []
    boundary_type: Optional[str] = None
    boundary_value: Optional[str] = None
    deployed_at: Optional[str] = None
    watermark_used: Optional[str] = None

    if live_probe_statuses:
        for probe_name, probe_state in sorted(live_probe_statuses.items()):
            norm_state = probe_state.strip().lower()
            if not norm_state or norm_state in _INCOMPLETE_PROBE_STATES:
                incomplete_reasons.append(
                    f"live probe {probe_name!r} reported {norm_state or 'empty'!r}"
                )
            elif norm_state not in _HEALTHY_PROBE_STATES:
                live_drift_reasons.append(
                    f"live probe {probe_name!r} reported {norm_state!r}"
                )

    if since is not None:
        resolved_since = _resolve_git_commit(repo, since)
        if resolved_since is not None:
            boundary_type = "git_ref"
            boundary_value = resolved_since
        elif _is_valid_iso_date(since):
            boundary_type = "date"
            boundary_value = since.strip()
            incomplete_reasons.append(
                "date-only --since boundary cannot prove commit ancestry parity"
            )
        else:
            raise ValueError(
                f"Invalid --since value {since!r}: expected a git commit ref or ISO date"
            )
    elif watermark_file is not None:
        wm_path = Path(watermark_file).expanduser().resolve()
        watermark_used = str(wm_path)
        if wm_path.is_file():
            try:
                boundary_type, boundary_value, deployed_at = parse_watermark_json(
                    wm_path, repo
                )
            except (OSError, ValueError) as exc:
                incomplete_reasons.append(str(exc))
            else:
                if boundary_type == "watermark_date":
                    incomplete_reasons.append(
                        "watermark JSON sets timestamp only without a commit SHA"
                    )
        else:
            incomplete_reasons.append(f"watermark file not found: {wm_path}")
            if since_days is not None:
                cutoff = (
                    (datetime.now(timezone.utc) - timedelta(days=since_days))
                    .replace(microsecond=0)
                    .isoformat()
                    .replace("+00:00", "Z")
                )
                boundary_type = "since_days"
                boundary_value = cutoff
                incomplete_reasons.append(
                    f"fell back to --since-days={since_days} lookback window"
                )
    elif since_days is not None:
        cutoff = (
            (datetime.now(timezone.utc) - timedelta(days=since_days))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        boundary_type = "since_days"
        boundary_value = cutoff
        incomplete_reasons.append(
            f"no commit watermark provided; using --since-days={since_days} lookback window"
        )
    else:
        incomplete_reasons.append(
            "no --watermark, --since, or --since-days boundary provided"
        )

    commits: List[Dict[str, Any]] = []
    truncated = False
    pending_count = 0

    if boundary_type in ("watermark_ref", "git_ref") and boundary_value is not None:
        if boundary_value != target_sha and not _is_ancestor(
            repo, boundary_value, target_sha
        ):
            shallow_note = (
                " (shallow clone may hide history)" if _is_shallow_repo(repo) else ""
            )
            incomplete_reasons.append(
                f"boundary commit {boundary_value[:12]} is not an ancestor of "
                f"{target_ref} ({target_sha[:12]}){shallow_note}"
            )
        else:
            fetch_limit = max(limit, threshold) + 1
            all_commits = _collect_first_parent_commits(
                repo,
                boundary_type=boundary_type,
                boundary_value=boundary_value,
                target_sha=target_sha,
                deployable_paths=prefixes,
                fetch_limit=fetch_limit,
            )
            pending_count = len(all_commits)
            truncated = pending_count > limit
            commits = all_commits[:limit]
    elif (
        boundary_type in ("watermark_date", "date", "since_days")
        and boundary_value is not None
    ):
        fetch_limit = max(limit, threshold) + 1
        all_commits = _collect_first_parent_commits(
            repo,
            boundary_type=boundary_type,
            boundary_value=boundary_value,
            target_sha=target_sha,
            deployable_paths=prefixes,
            fetch_limit=fetch_limit,
        )
        pending_count = len(all_commits)
        truncated = pending_count > limit
        commits = all_commits[:limit]

    incomplete = len(incomplete_reasons) > 0
    has_live_drift = len(live_drift_reasons) > 0
    pause_recommended = pending_count > threshold

    if pending_count > 0 or has_live_drift:
        status = "pending"
    elif incomplete:
        status = "incomplete"
    else:
        status = "in_sync"

    if pause_recommended or has_live_drift:
        exit_code = 2
    elif incomplete:
        exit_code = 1
    elif pending_count > 0 and fail_on_pending:
        exit_code = 2
    else:
        exit_code = 0

    payload: Dict[str, Any] = {
        "ok": exit_code == 0,
        "status": status,
        "incomplete": incomplete,
        "incomplete_reasons": incomplete_reasons,
        "live_drift_reasons": live_drift_reasons,
        "ref": target_ref,
        "ref_sha": target_sha,
        "boundary_type": boundary_type,
        "boundary": boundary_value,
        "deployed_at": deployed_at,
        "watermark_file": watermark_used,
        "deployable_paths": list(prefixes),
        "pending_count": pending_count,
        "pause_threshold": threshold,
        "pause_recommended": pause_recommended,
        "truncated": truncated,
        "commits": commits,
    }
    return payload, exit_code


def _format_text(payload: Dict[str, Any]) -> str:
    lines = [
        (
            f"rollout-watermark: {str(payload['status']).upper()} "
            f"(pending={payload['pending_count']}, threshold={payload['pause_threshold']}, "
            f"incomplete={payload['incomplete']})"
        )
    ]
    if payload["pause_recommended"]:
        lines.append(
            "  PAUSE RECOMMENDED: pending undeployed commits exceed threshold; "
            "drain live deploys and advance the watermark before launching more fixers."
        )
    for reason in payload.get("live_drift_reasons", []):
        lines.append(f"  live drift: {reason}")
    for reason in payload["incomplete_reasons"]:
        lines.append(f"  incomplete: {reason}")
    for commit in payload["commits"]:
        pr_str = f" (#{commit['pr']})" if commit["pr"] is not None else ""
        lines.append(
            f"  - {commit['short_sha']}{pr_str} {commit['subject']} "
            f"[{commit['files_count']} file(s)]"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = _WatermarkArgumentParser(
        prog="check_rollout_watermark.py",
        description="Compare merged deployable commits against a deploy watermark JSON.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path("."),
        help="Git repository root (default: .).",
    )
    parser.add_argument(
        "--path",
        dest="paths",
        action="append",
        required=True,
        help="Repo-relative deployable path prefix to watch (repeatable).",
    )
    parser.add_argument(
        "--watermark",
        type=Path,
        default=None,
        help="Path to rollout watermark JSON file.",
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        help="Explicit Git commit ref or ISO date boundary (overrides --watermark).",
    )
    parser.add_argument(
        "--since-days",
        type=int,
        default=None,
        help="Lookback window in days when no commit watermark is present (marks incomplete).",
    )
    parser.add_argument(
        "--ref",
        type=str,
        default=None,
        help="Target Git ref to inspect (default: origin/main, main, then HEAD).",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_PAUSE_THRESHOLD,
        help=f"Pending commit count above which pause_recommended is true (default: {DEFAULT_PAUSE_THRESHOLD}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum commits to list in output (default: {DEFAULT_LIMIT}).",
    )
    parser.add_argument(
        "--live-status-file",
        type=Path,
        default=None,
        help="Optional JSON file mapping live probe names to status strings.",
    )
    parser.add_argument(
        "--fail-on-pending",
        action="store_true",
        help="Exit 2 whenever any pending deployable commits exist, even at/below threshold.",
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
    try:
        live_statuses = (
            load_live_probe_statuses(args.live_status_file)
            if args.live_status_file is not None
            else None
        )
        payload, code = check_rollout_watermark(
            args.repo,
            deployable_paths=args.paths,
            watermark_file=args.watermark,
            since=args.since,
            since_days=args.since_days,
            ref=args.ref,
            threshold=args.threshold,
            limit=args.limit,
            fail_on_pending=args.fail_on_pending,
            live_probe_statuses=live_statuses,
        )
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "ok": False,
                        "status": "incomplete",
                        "incomplete": True,
                        "error": str(exc),
                    },
                    indent=2,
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
