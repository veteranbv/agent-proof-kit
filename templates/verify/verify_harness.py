#!/usr/bin/env python3
"""Reusable stdlib-only empirical verification harness template.

Copy into `.agents/skills/verify-<app>/scripts/` (or import directly) to build
an isolated, fail-closed verification runner that codifies six invariants:

1. Immutable `--evidence-dir`: rejects non-empty or non-directory paths with
   exit code 2 before creating any scratch state; writes logs and summary.json
   exclusively via open(..., "x").
2. Fail-closed scratch cleanup: never swallows rmtree errors
   (ignore_errors=True is forbidden); records cleanup_error and requires
   scratch_cleaned in summary["ok"].
3. Optimize-safe probe assertions: provides require(cond, msg) raising
   AssertionError even under python3 -O / PYTHONOPTIMIZE=1, and strips
   PYTHONOPTIMIZE from child process environments.
4. Pre-chdir path normalization: uses .expanduser().resolve() for jars,
   evidence dirs, and files (exit 2 if an explicit jar is missing), uses
   os.path.abspath (not .resolve()) for Python interpreters so .venv/bin/python
   symlinks preserve pyvenv.cfg, and resolves tempfile.mkdtemp(...) for macOS
   /var -> /private/var O_NOFOLLOW compatibility.
5. Isolated PATH and external CLI blockers: preserves runtime parent dirs
   (such as node and venv python) while prepending blocker shims (exit 97 plus
   log file) and stripping sensitive credential environment variables.
6. Bounded process-group execution: runs every child command in its own process
   group with an explicit timeout and kills strictly by process group ID.

Exit codes:
    0  All probes passed, zero blockers triggered, scratch cleaned.
    1  Probe failure, external CLI blocker triggered, or cleanup failure.
    2  Pre-flight input/path error (rejected before creating scratch state).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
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

DEFAULT_BLOCKED_CLIS: Tuple[str, ...] = (
    "gh",
    "op",
    "aws",
    "kubectl",
    "ssh",
    "scp",
    "rsync",
    "curl",
    "wget",
)

DEFAULT_PRESERVED_ENV_KEYS: Tuple[str, ...] = (
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "USER",
    "LOGNAME",
)

SENSITIVE_ENV_EXACT: FrozenSet[str] = frozenset(
    {
        "PYTHONOPTIMIZE",
        "PYTHONINSPECT",
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "NPM_TOKEN",
        "PYPI_API_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OP_SERVICE_ACCOUNT_TOKEN",
        "VAULT_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
    }
)

SENSITIVE_ENV_PREFIXES: Tuple[str, ...] = (
    "AWS_",
    "OP_",
    "VAULT_",
    "GITHUB_",
    "GH_",
)

SENSITIVE_ENV_SUFFIXES: Tuple[str, ...] = (
    "_TOKEN",
    "_SECRET",
    "_API_KEY",
    "_PASSWORD",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_PRIVATE_KEY",
)

BLOCKER_EXIT_CODE = 97
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class HarnessUsageError(ValueError):
    """Pre-flight validation error mapped to exit code 2 before scratch creation."""


class ProbeLaunchError(OSError):
    """Raised when a probe executable cannot be spawned by subprocess.Popen."""


class _HarnessArgumentParser(argparse.ArgumentParser):
    """ArgumentParser normalizing CLI usage failures to exit code 2."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")


def require(condition: object, message: str) -> None:
    """Assert a probe invariant safely even under `python3 -O` / `PYTHONOPTIMIZE=1`."""
    if not condition:
        raise AssertionError(message)


def is_sensitive_env_var(name: str) -> bool:
    """Return True if an environment variable name is sensitive or unsafe for probes."""
    upper = name.upper()
    if upper in SENSITIVE_ENV_EXACT:
        return True
    if any(upper.startswith(prefix) for prefix in SENSITIVE_ENV_PREFIXES):
        return True
    if any(upper.endswith(suffix) for suffix in SENSITIVE_ENV_SUFFIXES):
        return True
    return False


def normalize_artifact_path(
    raw_path: Union[str, Path],
    *,
    must_exist: bool = False,
    label: str = "artifact",
) -> Path:
    """Normalize a file or directory path before chdir using expanduser().resolve()."""
    text = str(raw_path).strip()
    if not text:
        raise HarnessUsageError(f"{label} path must not be empty")
    expanded = Path(text).expanduser()
    if expanded.is_symlink() and not expanded.exists():
        raise HarnessUsageError(f"{label} is a broken symlink: {expanded}")
    resolved = expanded.resolve()
    if must_exist and not resolved.is_file():
        raise HarnessUsageError(f"{label} file not found: {resolved}")
    return resolved


def normalize_python_executable(raw_path: Union[str, Path]) -> str:
    """Normalize a Python interpreter with os.path.abspath (never .resolve()).

    Preserving symlinks keeps virtualenvs (.venv/bin/python) anchored to their
    sibling pyvenv.cfg instead of escaping to the base system interpreter.
    """
    text = str(raw_path).strip()
    if not text:
        raise HarnessUsageError("python executable path must not be empty")
    if os.sep not in text and not text.startswith("~"):
        found = shutil.which(text)
        if not found:
            raise HarnessUsageError(f"python executable not found on PATH: {text}")
        abs_path = os.path.abspath(found)
    else:
        abs_path = os.path.abspath(os.path.expanduser(text))
    if not os.path.isfile(abs_path):
        raise HarnessUsageError(f"python executable not found: {abs_path}")
    if not os.access(abs_path, os.X_OK):
        raise HarnessUsageError(f"python executable is not executable: {abs_path}")
    return abs_path


def validate_evidence_dir(raw_path: Union[str, Path]) -> Path:
    """Validate and prepare an empty, immutable evidence directory before scratch creation.

    Raises HarnessUsageError (exit code 2) if the path is a file, broken
    symlink, non-empty directory, or cannot be created.
    """
    text = str(raw_path).strip()
    if not text:
        raise HarnessUsageError("--evidence-dir must not be empty")
    expanded = Path(text).expanduser()
    if expanded.is_symlink() and not expanded.exists():
        raise HarnessUsageError(
            f"--evidence-dir points to a broken symlink: {expanded}"
        )
    if expanded.exists() and not expanded.is_dir():
        raise HarnessUsageError(f"--evidence-dir is not a directory: {expanded}")
    resolved = expanded.resolve()
    if resolved.exists():
        if not resolved.is_dir():
            raise HarnessUsageError(f"--evidence-dir is not a directory: {resolved}")
        try:
            existing_entries = list(resolved.iterdir())
        except OSError as exc:
            raise HarnessUsageError(
                f"Cannot inspect --evidence-dir {resolved}: {exc}"
            ) from exc
        if existing_entries:
            raise HarnessUsageError(
                f"--evidence-dir must be empty (refusing to overwrite existing evidence): {resolved}"
            )
        return resolved

    for ancestor in resolved.parents:
        if ancestor.exists() or ancestor.is_symlink():
            if not ancestor.is_dir():
                raise HarnessUsageError(
                    f"--evidence-dir parent is not a directory: {ancestor}"
                )
            break

    try:
        resolved.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise HarnessUsageError(
            f"Cannot create --evidence-dir {resolved}: {exc}"
        ) from exc
    return resolved


def write_exclusive_text(path: Path, content: str) -> None:
    """Write a text artifact exclusively via open(..., 'x') so evidence is immutable."""
    with open(path, "x", encoding="utf-8") as handle:
        handle.write(content)


def create_scratch_dir(prefix: str = "verify-harness-") -> Path:
    """Create a scratch directory and resolve symlinks (macOS /var -> /private/var)."""
    return Path(tempfile.mkdtemp(prefix=prefix)).resolve()


def cleanup_scratch_dir(scratch_dir: Path) -> Tuple[bool, Optional[str]]:
    """Fail-closed scratch removal without ignore_errors=True."""
    try:
        shutil.rmtree(scratch_dir)
    except OSError as exc:
        return False, str(exc)
    if scratch_dir.exists():
        return False, f"scratch directory still exists after removal: {scratch_dir}"
    return True, None


def _ensure_disjoint_directories(evidence_dir: Path, scratch_dir: Path) -> None:
    ev = evidence_dir.resolve()
    sc = scratch_dir.resolve()
    if ev == sc or ev in sc.parents or sc in ev.parents:
        raise HarnessUsageError(
            f"--evidence-dir ({ev}) and scratch dir ({sc}) must not overlap"
        )


def install_cli_blockers(
    blocker_dir: Path,
    blocked_commands: Sequence[str],
    log_file: Path,
    *,
    exit_code: int = BLOCKER_EXIT_CODE,
) -> List[Path]:
    """Create executable blocker shims that log every call and exit non-zero (default 97)."""
    blocker_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_file.resolve()
    quoted_log = shlex.quote(str(log_path))
    created: List[Path] = []
    seen: Set[str] = set()
    for raw_cmd in blocked_commands:
        cmd = raw_cmd.strip()
        if not cmd or cmd in (".", "..") or not _SAFE_NAME_RE.fullmatch(cmd):
            raise HarnessUsageError(f"Invalid blocked CLI name: {raw_cmd!r}")
        if cmd in seen:
            continue
        seen.add(cmd)
        shim = blocker_dir / cmd
        script = (
            "#!/bin/sh\n"
            f"printf '%s\\n' \"{cmd} $*\" >> {quoted_log}\n"
            f"exit {int(exit_code)}\n"
        )
        write_exclusive_text(shim, script)
        shim.chmod(0o755)
        created.append(shim)
    return created


def read_blocker_log(log_file: Path) -> List[str]:
    """Read triggered external CLI blocker records, if any."""
    if not log_file.is_file():
        return []
    return [
        line.strip()
        for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]


def build_isolated_env(
    *,
    scratch_dir: Path,
    blocker_dir: Path,
    python_executable: Optional[str] = None,
    preserve_tools: Sequence[str] = ("node",),
    extra_path_dirs: Sequence[Union[str, Path]] = (),
    extra_env: Optional[Dict[str, str]] = None,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Construct an isolated child environment with blockers first on PATH.

    Strips PYTHONOPTIMIZE and sensitive credentials, isolates HOME/TMPDIR/XDG
    under scratch_dir, and preserves explicit runtime parent directories
    (non-resolved venv python dir plus resolved external tool dirs like node).
    """
    source = dict(os.environ if base_env is None else base_env)
    source_path = source.get("PATH", os.defpath)

    env: Dict[str, str] = {}
    for key in DEFAULT_PRESERVED_ENV_KEYS:
        if key in source and not is_sensitive_env_var(key):
            env[key] = source[key]

    home_dir = scratch_dir / "home"
    tmp_dir = scratch_dir / "tmp"
    xdg_config = scratch_dir / "xdg-config"
    xdg_cache = scratch_dir / "xdg-cache"
    xdg_state = scratch_dir / "xdg-state"
    for folder in (home_dir, tmp_dir, xdg_config, xdg_cache, xdg_state):
        folder.mkdir(parents=True, exist_ok=True)

    path_entries: List[str] = [str(blocker_dir.resolve())]
    if python_executable is not None:
        norm_py = normalize_python_executable(python_executable)
        path_entries.append(os.path.dirname(norm_py))

    for tool_name in preserve_tools:
        found = shutil.which(tool_name, path=source_path)
        if not found:
            continue
        found_path = Path(found)
        resolved_parent = str(found_path.resolve().parent)
        raw_parent = str(Path(os.path.abspath(found)).parent)
        path_entries.append(raw_parent)
        path_entries.append(resolved_parent)

    for extra_dir in extra_path_dirs:
        path_entries.append(str(Path(extra_dir).expanduser().resolve()))

    path_entries.extend(("/usr/bin", "/bin"))

    deduped_path: List[str] = []
    seen_dirs: Set[str] = set()
    for entry in path_entries:
        if entry and entry not in seen_dirs:
            seen_dirs.add(entry)
            deduped_path.append(entry)

    env["PATH"] = os.pathsep.join(deduped_path)
    env["HOME"] = str(home_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["XDG_CONFIG_HOME"] = str(xdg_config)
    env["XDG_CACHE_HOME"] = str(xdg_cache)
    env["XDG_STATE_HOME"] = str(xdg_state)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull

    if extra_env:
        for key, value in extra_env.items():
            if key == "PYTHONOPTIMIZE":
                continue
            env[key] = value

    env.pop("PYTHONOPTIMIZE", None)
    return env


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _decode_partial_output(raw: object) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return ""


def _terminate_process_group(
    proc: subprocess.Popen[str],
    *,
    grace_seconds: float = 3.0,
    drain_output: bool = True,
    fallback_output: str = "",
) -> str:
    pgid = proc.pid
    # Reap an already-exited leader before signaling so macOS does not return
    # EPERM for a zombie-only process group.
    proc.poll()
    group_alive = _pgid_alive(pgid)
    if group_alive:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            group_alive = False
    if proc.poll() is None and not group_alive:
        try:
            proc.terminate()
        except OSError:
            pass

    deadline = time.monotonic() + grace_seconds
    output = fallback_output
    drained = not drain_output
    if drain_output and (group_alive or proc.poll() is None):
        remaining = max(0.0, deadline - time.monotonic())
        try:
            output, _ = proc.communicate(timeout=remaining)
            drained = True
        except subprocess.TimeoutExpired as exc:
            captured = _decode_partial_output(exc.output)
            if captured:
                output = captured

    while group_alive and _pgid_alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)

    if _pgid_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass

    final_timeout = max(0.1, min(0.5, grace_seconds))
    if not drained:
        try:
            output, _ = proc.communicate(timeout=final_timeout)
        except subprocess.TimeoutExpired as exc:
            captured = _decode_partial_output(exc.output)
            if captured:
                output = captured
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=final_timeout)
            except subprocess.TimeoutExpired:
                pass
            output = (
                f"{output}\n"
                "[OUTPUT TRUNCATED: pipe remained open after process-group termination]\n"
            )
    elif proc.poll() is None:
        try:
            proc.wait(timeout=final_timeout)
        except subprocess.TimeoutExpired:
            pass
    return output


@dataclass(frozen=True)
class ProcessResult:
    """Captured result from a bounded process-group execution."""

    returncode: int
    output: str
    elapsed_ms: int
    timed_out: bool = False


def run_bounded(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Dict[str, str],
    timeout_seconds: float,
    grace_seconds: float = 3.0,
) -> ProcessResult:
    """Execute a command in its own process group with bounded timeout teardown."""
    if timeout_seconds <= 0:
        raise HarnessUsageError(f"timeout_seconds must be > 0, got {timeout_seconds}")
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        raise ProbeLaunchError(exc.errno, exc.strerror or str(exc)) from exc
    timed_out = False
    try:
        output, _ = proc.communicate(timeout=timeout_seconds)
        rc = proc.returncode if proc.returncode is not None else 1
        if _pgid_alive(proc.pid):
            _terminate_process_group(
                proc, grace_seconds=grace_seconds, drain_output=False
            )
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        output = _terminate_process_group(
            proc,
            grace_seconds=grace_seconds,
            drain_output=True,
            fallback_output=_decode_partial_output(exc.output),
        )
        output = (
            f"{output}\n"
            f"[TIMEOUT after {timeout_seconds:g}s; terminated process group {proc.pid}]\n"
        )
        rc = 124
    except BaseException:
        _terminate_process_group(proc, grace_seconds=grace_seconds, drain_output=False)
        raise
    elapsed_ms = int((time.monotonic() - start) * 1000)
    return ProcessResult(
        returncode=rc,
        output=output,
        elapsed_ms=elapsed_ms,
        timed_out=timed_out,
    )


@dataclass(frozen=True)
class ProbeContext:
    """Normalized execution context passed to probe builders and validators."""

    cwd: Path
    evidence_dir: Path
    scratch_dir: Path
    blocker_dir: Path
    blocker_log: Path
    python_executable: str
    jar_path: Optional[Path]
    env: Dict[str, str]


ProbeValidator = Callable[[ProcessResult, ProbeContext], None]


@dataclass(frozen=True)
class ProbeSpec:
    """Declarative specification for one isolated empirical probe."""

    probe_id: str
    description: str
    argv: Tuple[str, ...]
    expected_exit_code: int = 0
    validator: Optional[ProbeValidator] = None


def _validate_probe_specs(probes: Sequence[ProbeSpec]) -> None:
    if not probes:
        raise HarnessUsageError("At least one ProbeSpec is required")
    seen: Set[str] = set()
    for spec in probes:
        pid = spec.probe_id.strip()
        if (
            not pid
            or pid == "summary"
            or pid in (".", "..")
            or not _SAFE_NAME_RE.fullmatch(pid)
        ):
            raise HarnessUsageError(f"Invalid probe_id: {spec.probe_id!r}")
        if pid in seen:
            raise HarnessUsageError(f"Duplicate probe_id: {pid!r}")
        seen.add(pid)
        if not spec.argv:
            raise HarnessUsageError(f"Probe {pid!r} must define a non-empty argv")


def build_default_probes(python_executable: str) -> List[ProbeSpec]:
    """Default self-check probes showing optimize-safe require() and isolated env."""
    probe_code = (
        "import json, os, sys; "
        "print(json.dumps({"
        "'executable': sys.executable, "
        "'optimize': sys.flags.optimize, "
        "'has_pythonoptimize': 'PYTHONOPTIMIZE' in os.environ, "
        "'home': os.environ.get('HOME', ''), "
        "'cwd': os.getcwd()"
        "}))"
    )

    def _validate_env_isolation(res: ProcessResult, ctx: ProbeContext) -> None:
        payload = json.loads(res.output)
        require(
            payload["optimize"] == 0,
            f"child unexpectedly ran optimized (sys.flags.optimize={payload['optimize']})",
        )
        require(
            payload["has_pythonoptimize"] is False,
            "PYTHONOPTIMIZE leaked into child environment",
        )
        require(
            Path(payload["home"]).resolve() == (ctx.scratch_dir / "home").resolve(),
            f"HOME was not isolated to scratch_dir: {payload['home']!r}",
        )

    return [
        ProbeSpec(
            probe_id="env_isolation",
            description="Verify isolated HOME, stripped PYTHONOPTIMIZE, and runnable Python",
            argv=(python_executable, "-c", probe_code),
            validator=_validate_env_isolation,
        )
    ]


class VerificationHarness:
    """Fail-closed isolated empirical verification harness."""

    def __init__(
        self,
        *,
        evidence_dir: Union[str, Path],
        cwd: Union[str, Path] = ".",
        python_executable: Union[str, Path] = sys.executable,
        jar_path: Optional[Union[str, Path]] = None,
        blocked_clis: Sequence[str] = DEFAULT_BLOCKED_CLIS,
        preserve_tools: Sequence[str] = ("node",),
        extra_path_dirs: Sequence[Union[str, Path]] = (),
        extra_env: Optional[Dict[str, str]] = None,
        timeout_seconds: float = 30.0,
        scratch_prefix: str = "verify-harness-",
        cleanup_fn: Callable[[Path], Tuple[bool, Optional[str]]] = cleanup_scratch_dir,
    ) -> None:
        if timeout_seconds <= 0:
            raise HarnessUsageError(f"--timeout must be > 0, got {timeout_seconds}")
        # Normalize every caller path before any chdir or scratch creation.
        self.cwd = normalize_artifact_path(cwd, must_exist=False, label="cwd")
        if not self.cwd.is_dir():
            raise HarnessUsageError(f"cwd is not a directory: {self.cwd}")
        self.python_executable = normalize_python_executable(python_executable)
        self.jar_path: Optional[Path] = (
            normalize_artifact_path(jar_path, must_exist=True, label="jar")
            if jar_path is not None
            else None
        )
        validated_blockers: List[str] = []
        for raw_cmd in blocked_clis:
            cmd = raw_cmd.strip()
            if not cmd or cmd in (".", "..") or not _SAFE_NAME_RE.fullmatch(cmd):
                raise HarnessUsageError(f"Invalid blocked CLI name: {raw_cmd!r}")
            validated_blockers.append(cmd)
        self.blocked_clis = tuple(validated_blockers)
        self.preserve_tools = tuple(preserve_tools)
        self.extra_path_dirs = tuple(
            normalize_artifact_path(p, must_exist=False, label="extra_path_dir")
            for p in extra_path_dirs
        )
        self.extra_env = dict(extra_env) if extra_env else None
        self.timeout_seconds = float(timeout_seconds)
        self.scratch_prefix = scratch_prefix
        self._cleanup_fn = cleanup_fn
        # Validate and create evidence_dir last so pre-flight errors leave zero dirs behind.
        self.evidence_dir = validate_evidence_dir(evidence_dir)

    def run(
        self,
        probes: Sequence[ProbeSpec],
        *,
        chdir_to_cwd: bool = False,
    ) -> Tuple[Dict[str, Any], int]:
        """Run probes in isolation, clean scratch fail-closed, and persist evidence."""
        _validate_probe_specs(probes)
        scratch_dir = create_scratch_dir(prefix=self.scratch_prefix)
        try:
            _ensure_disjoint_directories(self.evidence_dir, scratch_dir)
        except HarnessUsageError:
            cleanup_scratch_dir(scratch_dir)
            raise

        started_at = datetime.now(timezone.utc).isoformat()
        results: List[Dict[str, Any]] = []
        blocked_invocations: List[str] = []
        scratch_cleaned = False
        cleanup_error: Optional[str] = None
        orig_cwd = os.getcwd()

        try:
            blocker_dir = scratch_dir / "blockers"
            blocker_log = scratch_dir / "blocked_cli.log"
            install_cli_blockers(blocker_dir, self.blocked_clis, blocker_log)

            env = build_isolated_env(
                scratch_dir=scratch_dir,
                blocker_dir=blocker_dir,
                python_executable=self.python_executable,
                preserve_tools=self.preserve_tools,
                extra_path_dirs=self.extra_path_dirs,
                extra_env=self.extra_env,
            )

            ctx = ProbeContext(
                cwd=self.cwd,
                evidence_dir=self.evidence_dir,
                scratch_dir=scratch_dir,
                blocker_dir=blocker_dir,
                blocker_log=blocker_log,
                python_executable=self.python_executable,
                jar_path=self.jar_path,
                env=env,
            )

            if chdir_to_cwd:
                os.chdir(str(self.cwd))

            for spec in probes:
                launch_err: Optional[str] = None
                try:
                    proc_res = run_bounded(
                        spec.argv,
                        cwd=self.cwd,
                        env=env,
                        timeout_seconds=self.timeout_seconds,
                    )
                except ProbeLaunchError as exc:
                    launch_err = f"failed to launch probe: {exc}"
                    launch_rc = (
                        127 if isinstance(exc.__cause__, FileNotFoundError) else 126
                    )
                    proc_res = ProcessResult(
                        returncode=launch_rc,
                        output=f"[LAUNCH ERROR] {exc}\n",
                        elapsed_ms=0,
                        timed_out=False,
                    )
                log_path = self.evidence_dir / f"{spec.probe_id}.log"
                write_exclusive_text(log_path, proc_res.output)

                err_msg: Optional[str] = launch_err
                if err_msg is None and proc_res.timed_out:
                    err_msg = f"probe timed out after {self.timeout_seconds:g}s"
                elif err_msg is None and proc_res.returncode != spec.expected_exit_code:
                    err_msg = (
                        f"expected exit code {spec.expected_exit_code}, "
                        f"got {proc_res.returncode}"
                    )
                elif err_msg is None and spec.validator is not None:
                    try:
                        spec.validator(proc_res, ctx)
                    except AssertionError as exc:
                        err_msg = str(exc) or "probe validation failed"
                    except Exception as exc:  # noqa: BLE001
                        err_msg = f"{exc.__class__.__name__}: {exc}"

                passed_probe = err_msg is None
                entry: Dict[str, Any] = {
                    "probe_id": spec.probe_id,
                    "description": spec.description,
                    "status": "pass" if passed_probe else "fail",
                    "exit_code": proc_res.returncode,
                    "timed_out": proc_res.timed_out,
                    "duration_ms": proc_res.elapsed_ms,
                    "log_file": str(log_path),
                }
                if err_msg is not None:
                    entry["error"] = err_msg
                results.append(entry)

            blocked_invocations = read_blocker_log(blocker_log)
        finally:
            if chdir_to_cwd:
                try:
                    os.chdir(orig_cwd)
                except OSError:
                    pass
            scratch_cleaned, cleanup_error = self._cleanup_fn(scratch_dir)

        passed_count = sum(1 for item in results if item["status"] == "pass")
        failed_count = sum(1 for item in results if item["status"] == "fail")
        ok = (
            failed_count == 0
            and passed_count > 0
            and len(blocked_invocations) == 0
            and scratch_cleaned
            and cleanup_error is None
        )

        summary: Dict[str, Any] = {
            "ok": ok,
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "cwd": str(self.cwd),
            "python_executable": self.python_executable,
            "jar_path": str(self.jar_path) if self.jar_path is not None else None,
            "evidence_dir": str(self.evidence_dir),
            "counts": {
                "pass": passed_count,
                "fail": failed_count,
                "blocked_cli": len(blocked_invocations),
            },
            "scratch_cleaned": scratch_cleaned,
            "cleanup_error": cleanup_error,
            "blocked_cli_invocations": blocked_invocations,
            "probes": results,
        }
        summary_path = self.evidence_dir / "summary.json"
        write_exclusive_text(summary_path, json.dumps(summary, indent=2) + "\n")
        return summary, (0 if ok else 1)


def cmd_doctor(args: argparse.Namespace) -> int:
    """Fast read-only readiness probe verifying normalized paths and scratch cleanup."""
    try:
        py_exec = normalize_python_executable(args.python)
        jar_resolved = (
            normalize_artifact_path(args.jar, must_exist=True, label="jar")
            if args.jar is not None
            else None
        )
    except HarnessUsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    scratch = create_scratch_dir(prefix="verify-harness-doctor-")
    temp_ok = False
    try:
        probe_file = scratch / "probe.txt"
        write_exclusive_text(probe_file, "ok\n")
        temp_ok = probe_file.read_text(encoding="utf-8").strip() == "ok"
    finally:
        cleaned, cleanup_err = cleanup_scratch_dir(scratch)

    payload: Dict[str, Any] = {
        "ok": bool(temp_ok and cleaned and cleanup_err is None),
        "python_executable": py_exec,
        "python_optimize_flag": sys.flags.optimize,
        "jar_path": str(jar_resolved) if jar_resolved is not None else None,
        "isolated_temp_ok": temp_ok,
        "scratch_cleaned": cleaned,
        "cleanup_error": cleanup_err,
    }
    print(json.dumps(payload, indent=2))
    return 0 if payload["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = _HarnessArgumentParser(
        prog="verify_harness.py",
        description="Reusable fail-closed empirical verification harness.",
    )
    sub = parser.add_subparsers(
        dest="command",
        required=True,
        parser_class=_HarnessArgumentParser,
    )

    p_doc = sub.add_parser("doctor", help="Run a fast read-only readiness check.")
    p_doc.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter path (normalized via os.path.abspath).",
    )
    p_doc.add_argument(
        "--jar",
        default=None,
        help="Optional explicit jar/artifact path (exits 2 if missing).",
    )

    p_run = sub.add_parser("run", help="Run isolated verification probes.")
    p_run.add_argument(
        "--evidence-dir",
        required=True,
        help="Empty or new directory for immutable logs and summary.json.",
    )
    p_run.add_argument(
        "--cwd",
        default=".",
        help="Working directory for probes (default: current directory).",
    )
    p_run.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter path (normalized via os.path.abspath).",
    )
    p_run.add_argument(
        "--jar",
        default=None,
        help="Optional explicit jar/artifact path (exits 2 if missing).",
    )
    p_run.add_argument(
        "--block-cli",
        action="append",
        default=None,
        help="Additional external CLI name to block with exit 97 (repeatable).",
    )
    p_run.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-probe timeout in seconds (default: 30).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "doctor":
        return cmd_doctor(args)

    blocked = list(DEFAULT_BLOCKED_CLIS)
    if args.block_cli:
        blocked.extend(args.block_cli)
    try:
        harness = VerificationHarness(
            evidence_dir=args.evidence_dir,
            cwd=args.cwd,
            python_executable=args.python,
            jar_path=args.jar,
            blocked_clis=blocked,
            timeout_seconds=args.timeout,
        )
        probes = build_default_probes(harness.python_executable)
        summary, rc = harness.run(probes, chdir_to_cwd=True)
    except HarnessUsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(summary, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
