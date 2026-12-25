#!/usr/bin/env python3
"""Run the TLC TLA+ model checker in an isolated temp workdir with structured output.

Usage:
    python3 run_tlc.py --check-only [--strict] [--fetch-jar] [--tla-version V]
                       [--jar-sha256 HEX] [--format json|text]
    python3 run_tlc.py path/to/Spec.tla [--config path/to/Spec.cfg]
                       [--strict] [--workers auto|N] [--timeout 60]
                       [--no-deadlock] [--coverage] [--fail-on-dead-actions]
                       [--dump-dot path/to/graph.dot] [--jar path/to/jar]
                       [--tla-version V] [--fetch-jar] [--jar-sha256 HEX]
                       [--allow-unpinned-jar] [--format json|text]
    python3 run_tlc.py --all [--repo DIR] [--strict] [--exclude GLOB]
                       [--lock-file PATH] [--helper-module PATH]
                       [--fetch-jar] [--tla-version V] [--format json|text]

Exit codes:
    0  Model(s) passed with no errors, or --check-only found a working verified backend.
    2  Verification, coverage, dead-action, orphan, or model finding.
    1  Backend unavailable, invalid arguments, integrity failure, syntax/config error,
       timeout, or runtime error.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterator, List, NoReturn, Optional, Sequence, Set, Tuple

MAX_COUNTEREXAMPLE_STATES = 50
MAX_SUMMARY_CHARS = 500
MAX_WORKERS = 32
MAX_TIMEOUT = 600
GIT_TIMEOUT_SECONDS = 15
JAVA_PROBE_TIMEOUT_SECONDS = 10
DOWNLOAD_TIMEOUT_SECONDS = 120

LOCKFILE_PATH = Path(__file__).resolve().parent / "tla2tools.lock.json"

DOWNLOAD_HINT = "Run 'run_tlc.py --check-only --fetch-jar' to download the pinned jar."

STANDARD_JAR_PATHS = (
    Path("/usr/local/share/tlaplus/tla2tools.jar"),
    Path("/opt/homebrew/share/tlaplus/tla2tools.jar"),
)

IGNORED_DIRS = frozenset(
    {".git", ".tmp", "node_modules", ".venv", "venv", "__pycache__", "states"}
)

VERSION_RE = re.compile(r"^TLC2 Version\s+(.+?)\s*$", re.MULTILINE)
STATS_RE = re.compile(
    r"^(\d+(?:,\d+)*)\s+states generated,\s+(\d+(?:,\d+)*)\s+distinct states found",
    re.MULTILINE,
)
DEPTH_RE = re.compile(
    r"^The depth of the complete state graph search is\s+(\d+(?:,\d+)*)\.",
    re.MULTILINE,
)
STATE_HEADER_RE = re.compile(r"^(?:State \d+:|Back to state \d+)")
VIOLATED_INV_RE = re.compile(
    r"^Error:\s+Invariant\s+(\S+)\s+is violated(?:\.| by the initial state:)",
    re.MULTILINE,
)
INITIAL_VIOLATION_RE = re.compile(
    r"^Error:\s+Invariant\s+\S+\s+is violated by the initial state:\s*$"
)
TRACE_STOP_PREFIXES = (
    "Finished in ",
    "The coverage statistics at ",
    "Progress(",
    "State space exploration",
)
TRACE_MARKERS = (
    "The behavior up to this point is:",
    "The following behavior constitutes a counter-example:",
)
SANY_MESSAGE_COUNT_RE = re.compile(r"^\*\*\* (?:Errors|Abort messages): (\d+)$")
SANY_BAD_MODULE_RE = re.compile(r"^Could not parse module (\S+) from file ")
EVAL_POSITION_RE = re.compile(r"^\d+\. Line (\d+, column \d+ to line .+ in \S+)$")
# TLC could not evaluate an expression in the spec. That is no verdict on the rule,
# although TLC prints the states that lead to it like a counterexample.
EVAL_FAILURE_RETURN_CODES = (75, 76, 77)
FAILED_ASSERT = "The first argument of Assert evaluated to FALSE"
UNSUPPORTED_SPEC_TE_RE = re.compile(
    r"unrecognized option:\s*-noGenerateSpecTE\b", re.IGNORECASE
)
SUCCESS_BANNER = "Model checking completed. No error has been found."
COVERAGE_HEADER_PREFIX = "The coverage statistics at "
COVERAGE_END_MARKER = "End of statistics."
# TLC prints this footer instead, wrapped over two lines, once a run passes 300 seconds.
COVERAGE_LONG_RUN_END_PREFIX = "End of statistics ("
COVERAGE_ACTION_RE = re.compile(
    r"^<(?P<name>\S+)\s+line\s+(?P<line>\d+),\s+col\s+(?P<col>\d+)\s+"
    r"to\s+line\s+(?P<end_line>\d+),\s+col\s+(?P<end_col>\d+)\s+"
    r"of\s+module\s+(?P<module>[^\s>(]+)(?:\s+\([^)]*\))?>:\s*"
    r"(?P<distinct>\d+(?:,\d+)*):(?P<total>\d+(?:,\d+)*)\s*$"
)
COVERAGE_HEADER_ONLY_RE = re.compile(
    r"^<\S+\s+line\s+\d+,\s+col\s+\d+\s+to\s+line\s+\d+,\s+col\s+\d+\s+"
    r"of\s+module\s+[^\s>(]+(?:\s+\([^)]*\))?>\s*$"
)
COVERAGE_SINGLE_COUNT_RE = re.compile(
    r"^<\S+\s+line\s+\d+,\s+col\s+\d+\s+to\s+line\s+\d+,\s+col\s+\d+\s+"
    r"of\s+module\s+[^\s>(]+(?:\s+\([^)]*\))?>:\s*\d+(?:,\d+)*\s*$"
)
COVERAGE_SUBEXPR_RE = re.compile(
    r"^\s+[| ]*line\s+\d+,\s+col\s+\d+\s+to\s+line\s+\d+,\s+col\s+\d+\s+"
    r"of\s+module\s+.*$"
)
COVERAGE_DIVIDER_RE = re.compile(r"^\s*[-=*_]+\s*$")
ACTION_SHAPED_LINE_RE = re.compile(r"line\s+\d+,\s+col\s+\d+")
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
# TLC reads a .cfg as tokens. Block comments nest, `/\*` is `/\` and `*`, and `<1>INVARIANT`
# is one word. A string counts only if 1.7.4 reads it the same way: it has these escapes, and
# a backtick may hide the closing quote. Any other character, even an odd space or a stray
# quote, is a token of its own, because TLC may stop reading there.
_CFG_TOKEN_RE = re.compile(
    r'"(?:\\[ntrf\\"]|[^"`\\\r\n])*"'
    r"|/\\|[\\/]/|\\\*[^\r\n]*|\(\*|<-|<[\d*+]+>\w*|\w+|[^ \t\r\n]"
)
_CFG_COMMENT_EDGE_RE = re.compile(r"\(\*|\*\)")
_CFG_STOP_RE = re.compile(r'\(\*|[";?`]|[^!-~]')


class KitArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that normalizes CLI usage errors to exit code 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def sha256_file(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a regular file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def load_tla_lock(lockfile: Optional[Path] = None) -> Dict[str, Any]:
    """Load and validate sibling tla2tools.lock.json."""
    target = LOCKFILE_PATH if lockfile is None else lockfile
    if not target.is_file():
        raise RuntimeError(f"TLC lockfile not found: {target}")
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Failed to read TLC lockfile {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError(f"TLC lockfile must contain a JSON object: {target}")
    version = raw.get("version")
    tested = raw.get("tested_versions")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError(f"TLC lockfile missing valid 'version': {target}")
    if not isinstance(tested, dict) or not tested:
        raise RuntimeError(f"TLC lockfile missing valid 'tested_versions': {target}")
    return raw


def resolve_locked_release(
    version: Optional[str] = None,
    lockfile: Optional[Path] = None,
) -> Tuple[str, str, str]:
    """Resolve (version, url, sha256) from tla2tools.lock.json."""
    data = load_tla_lock(lockfile=lockfile)
    chosen = str(data["version"]).strip() if version is None else version.strip()
    tested = data["tested_versions"]
    if not isinstance(tested, dict) or chosen not in tested:
        supported = (
            ", ".join(sorted(str(k) for k in tested.keys()))
            if isinstance(tested, dict)
            else "(none)"
        )
        raise ValueError(
            f"Unsupported TLC version {chosen!r}; supported versions: {supported}"
        )
    entry = tested[chosen]
    if not isinstance(entry, dict):
        raise RuntimeError(f"Invalid lockfile entry for TLC version {chosen!r}")
    url = entry.get("url")
    sha = entry.get("sha256")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise RuntimeError(f"Invalid HTTPS URL in lockfile for TLC version {chosen!r}")
    if not isinstance(sha, str) or not SHA256_HEX_RE.match(sha.strip()):
        raise RuntimeError(f"Invalid SHA-256 in lockfile for TLC version {chosen!r}")
    return chosen, url.strip(), sha.strip().lower()


def default_cache_jar_path(
    version: str,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Resolve cached tla2tools.jar path for the given TLC version."""
    active_env = os.environ if env is None else env
    active_home = Path.home() if home is None else home
    explicit_cache = active_env.get("TLA_KIT_CACHE_DIR", "").strip()
    if explicit_cache:
        return Path(explicit_cache).expanduser() / version / "tla2tools.jar"
    xdg_cache = active_env.get("XDG_CACHE_HOME", "").strip()
    if xdg_cache:
        return (
            Path(xdg_cache).expanduser() / "tla-agent-kit" / version / "tla2tools.jar"
        )
    return active_home / ".cache" / "tla-agent-kit" / version / "tla2tools.jar"


def fetch_tlc_jar(
    version: Optional[str] = None,
    force: bool = False,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    lockfile: Optional[Path] = None,
    timeout: int = DOWNLOAD_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Download and SHA-256-verify tla2tools.jar atomically into the cache."""
    resolved_version, url, expected_sha = resolve_locked_release(
        version=version, lockfile=lockfile
    )
    dest = default_cache_jar_path(resolved_version, env=env, home=home)

    if dest.is_file() and not force:
        actual_sha = sha256_file(dest)
        if hmac.compare_digest(actual_sha, expected_sha):
            return {
                "status": "cached",
                "version": resolved_version,
                "path": str(dest),
                "sha256": actual_sha,
                "url": url,
            }
        raise RuntimeError(
            f"Cached tla2tools.jar at {dest} failed SHA-256 verification "
            f"(expected {expected_sha}, got {actual_sha}); "
            "re-run fetch-tlc with --force to replace it."
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dest.parent),
            prefix=".tla2tools-",
            suffix=".tmp",
            delete=False,
        ) as tmp_handle:
            tmp_path = Path(tmp_handle.name)
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "tla-agent-kit"},
            )
            hasher = hashlib.sha256()
            with urllib.request.urlopen(request, timeout=timeout) as response:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    tmp_handle.write(chunk)
                    hasher.update(chunk)
            tmp_handle.flush()
            os.fsync(tmp_handle.fileno())

        actual_sha = hasher.hexdigest()
        if not hmac.compare_digest(actual_sha, expected_sha):
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except FileNotFoundError:
                    pass
                tmp_path = None
            raise RuntimeError(
                f"Downloaded tla2tools.jar SHA-256 mismatch for v{resolved_version}: "
                f"expected {expected_sha}, got {actual_sha}. Upstream rebuilds the "
                "1.8.0 jar in place. Use 1.7.4 for a file that does not change."
            )

        assert tmp_path is not None
        os.chmod(tmp_path, 0o644)
        os.replace(str(tmp_path), str(dest))
        tmp_path = None
    except urllib.error.URLError as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
        raise RuntimeError(
            f"Failed to download tla2tools.jar v{resolved_version} from {url}: {exc}"
        ) from exc
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
        raise

    return {
        "status": "downloaded",
        "version": resolved_version,
        "path": str(dest),
        "sha256": actual_sha,
        "url": url,
    }


def probe_java(
    java_bin: str,
    env: Optional[Dict[str, str]] = None,
    timeout: int = JAVA_PROBE_TIMEOUT_SECONDS,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """Run 'java -version' to verify a working JVM (catches macOS /usr/bin/java stub)."""
    try:
        proc = subprocess.run(
            [java_bin, "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, None, f"Failed to execute {java_bin} -version: {exc}"

    combined = "\n".join(part for part in (proc.stderr, proc.stdout) if part).strip()
    first_line = next(
        (line.strip() for line in combined.splitlines() if line.strip()), ""
    )
    if proc.returncode != 0:
        detail = first_line or f"exit code {proc.returncode}"
        return False, None, f"Java executable {java_bin} is not usable: {detail}"
    return True, first_line or "java", None


def _candidate_java_paths(env: Dict[str, str], home: Path) -> List[str]:
    """Return candidate Java executables in priority order (deduplicated)."""
    candidates: List[str] = []
    seen: Set[str] = set()

    def _add(path_str: str) -> None:
        abspath = os.path.abspath(path_str)
        if (
            abspath not in seen
            and os.path.isfile(abspath)
            and os.access(abspath, os.X_OK)
        ):
            seen.add(abspath)
            candidates.append(abspath)

    java_home = env.get("JAVA_HOME", "").strip()
    if java_home:
        candidate = Path(java_home).expanduser() / "bin" / "java"
        _add(str(candidate))
        return candidates

    on_path = shutil.which("java", path=env.get("PATH"))
    if on_path:
        _add(on_path)

    for fallback in (
        home / ".sdkman" / "candidates" / "java" / "current" / "bin" / "java",
        Path("/opt/homebrew/opt/openjdk/bin/java"),
        Path("/usr/local/opt/openjdk/bin/java"),
    ):
        _add(str(fallback))

    return candidates


def find_java(
    env: Dict[str, str],
    home: Path,
    verify: bool = False,
) -> Optional[str]:
    """Locate a Java executable from JAVA_HOME, PATH, or standard macOS/Linux paths."""
    candidates = _candidate_java_paths(env, home)
    if not candidates:
        return None
    if not verify:
        return candidates[0]
    for candidate in candidates:
        ok, _, _ = probe_java(candidate, env=env)
        if ok:
            return candidate
    return None


def find_working_java(
    env: Dict[str, str],
    home: Path,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Locate a Java binary that passes 'java -version'.

    Returns (java_bin, java_version, error_message).
    """
    candidates = _candidate_java_paths(env, home)
    if not candidates:
        return None, None, "java executable was not found."
    last_err: Optional[str] = None
    for candidate in candidates:
        ok, ver, err = probe_java(candidate, env=env)
        if ok:
            return candidate, ver, None
        last_err = err
    return None, None, last_err or "No working java runtime was found."


def find_backend(
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    jar_paths: Optional[Tuple[Path, ...]] = None,
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    lockfile: Optional[Path] = None,
    verify_java: bool = False,
) -> Tuple[Optional[str], Optional[List[str]], Optional[str]]:
    """Resolve TLC invocation prefix.

    Returns (kind, command_prefix, error_message).
    """
    active_env = dict(os.environ) if env is None else env
    active_home = Path.home() if home is None else home

    cached_jar: Optional[Path] = None
    try:
        resolved_ver, _, _ = resolve_locked_release(
            version=tla_version, lockfile=lockfile
        )
        cached_jar = default_cache_jar_path(
            resolved_ver, env=active_env, home=active_home
        )
    except (RuntimeError, ValueError) as exc:
        if tla_version is not None:
            return None, None, str(exc)

    default_jars: List[Path] = []
    if jar_paths is None:
        if cached_jar is not None:
            default_jars.append(cached_jar)
        default_jars.extend(STANDARD_JAR_PATHS)
        default_jars.append(
            active_home / ".local" / "share" / "tlaplus" / "tla2tools.jar"
        )
    else:
        default_jars.extend(jar_paths)

    def _resolve_java_bin() -> Tuple[Optional[str], Optional[str]]:
        if verify_java:
            jbin, _, jerr = find_working_java(active_env, active_home)
            return jbin, jerr
        jbin = find_java(active_env, active_home, verify=False)
        return jbin, None if jbin else "java was not found."

    if jar is not None:
        jar_path = jar.expanduser().resolve()
        if not jar_path.is_file() or jar_path.suffix != ".jar":
            return (
                None,
                None,
                f"--jar does not point to an existing .jar file: {jar}",
            )
        java_bin, java_err = _resolve_java_bin()
        if not java_bin:
            return (
                None,
                None,
                f"--jar was specified, but {java_err or 'java was not found.'}",
            )
        return (
            "jar",
            [java_bin, "-XX:+UseParallelGC", "-cp", str(jar_path), "tlc2.TLC"],
            None,
        )

    explicit_jar = active_env.get("TLA2TOOLS_JAR", "").strip()
    if explicit_jar:
        jar_path = Path(explicit_jar).expanduser().resolve()
        if not jar_path.is_file() or jar_path.suffix != ".jar":
            return (
                None,
                None,
                f"TLA2TOOLS_JAR does not point to an existing .jar file: {explicit_jar}",
            )
        java_bin, java_err = _resolve_java_bin()
        if not java_bin:
            return (
                None,
                None,
                f"TLA2TOOLS_JAR is set, but {java_err or 'java was not found.'}",
            )
        return (
            "jar",
            [java_bin, "-XX:+UseParallelGC", "-cp", str(jar_path), "tlc2.TLC"],
            None,
        )

    java_bin, java_err = _resolve_java_bin()
    if java_bin:
        for candidate in default_jars:
            resolved_candidate = candidate.expanduser().resolve()
            if resolved_candidate.is_file():
                return (
                    "jar",
                    [
                        java_bin,
                        "-XX:+UseParallelGC",
                        "-cp",
                        str(resolved_candidate),
                        "tlc2.TLC",
                    ],
                    None,
                )

    tlc_bin = shutil.which("tlc", path=active_env.get("PATH"))
    if tlc_bin:
        return "tlc", [os.path.abspath(tlc_bin)], None

    if not java_bin:
        return (
            None,
            None,
            java_err
            or "Neither tlc nor a working java + tla2tools.jar is available on this machine.",
        )
    return (
        None,
        None,
        (
            "java is available, but tla2tools.jar was not found in cache or standard paths "
            f"and tlc is not on PATH. {DOWNLOAD_HINT}"
        ),
    )


def _extract_jar_from_prefix(prefix: List[str]) -> Optional[Path]:
    for idx, token in enumerate(prefix):
        if token == "-cp" and idx + 1 < len(prefix):
            return Path(prefix[idx + 1])
    return None


def _resolve_expected_sha256(
    jar_sha256: Optional[str],
    strict: bool,
    verify_jar: bool,
    allow_unpinned_jar: bool,
    tla_version: Optional[str],
    lockfile: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Determine (expected_sha256, resolved_version, error_message)."""
    if jar_sha256 is not None:
        cleaned = jar_sha256.strip().lower()
        if not SHA256_HEX_RE.match(cleaned):
            return (
                None,
                tla_version,
                "jar_sha256 must be a 64-character hexadecimal SHA-256 digest.",
            )
        return cleaned, tla_version, None

    need_lock_pin = not allow_unpinned_jar
    if not need_lock_pin:
        return None, tla_version, None

    try:
        resolved_ver, _, locked_sha = resolve_locked_release(
            version=tla_version, lockfile=lockfile
        )
    except (RuntimeError, ValueError) as exc:
        return None, tla_version, str(exc)
    return locked_sha, resolved_ver, None


def _prepare_backend(
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    jar_sha256: Optional[str] = None,
    strict: bool = False,
    verify_jar: bool = False,
    fetch_jar: bool = False,
    allow_unpinned_jar: bool = False,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    jar_paths: Optional[Tuple[Path, ...]] = None,
    lockfile: Optional[Path] = None,
) -> Dict[str, Any]:
    """Resolve Java + TLC backend, optionally fetch cached jar, and verify SHA-256."""
    active_env = dict(os.environ) if env is None else env
    active_home = Path.home() if home is None else home

    expected_sha, resolved_ver, pin_err = _resolve_expected_sha256(
        jar_sha256=jar_sha256,
        strict=strict,
        verify_jar=verify_jar,
        allow_unpinned_jar=allow_unpinned_jar,
        tla_version=tla_version,
        lockfile=lockfile,
    )
    if pin_err is not None:
        return {
            "ok": False,
            "status": "error",
            "backend": None,
            "prefix": None,
            "jar_path": None,
            "jar_sha256": None,
            "expected_sha256": None,
            "jar_verified": False,
            "tla_version": resolved_ver,
            "java_bin": None,
            "java_version": None,
            "error_summary": pin_err,
        }

    explicit_env_jar = active_env.get("TLA2TOOLS_JAR", "").strip()
    if fetch_jar and jar is None and not explicit_env_jar:
        try:
            fetch_tlc_jar(
                version=tla_version,
                force=False,
                env=active_env,
                home=active_home,
                lockfile=lockfile,
            )
        except (RuntimeError, ValueError) as exc:
            return {
                "ok": False,
                "status": "error",
                "backend": None,
                "prefix": None,
                "jar_path": None,
                "jar_sha256": None,
                "expected_sha256": expected_sha,
                "jar_verified": False,
                "tla_version": resolved_ver,
                "java_bin": None,
                "java_version": None,
                "error_summary": str(exc),
            }

    backend_kind, prefix, backend_error = find_backend(
        env=active_env,
        home=active_home,
        jar_paths=jar_paths,
        jar=jar,
        tla_version=tla_version,
        lockfile=lockfile,
        verify_java=True,
    )
    if prefix is None:
        return {
            "ok": False,
            "status": "unavailable",
            "backend": backend_kind,
            "prefix": None,
            "jar_path": None,
            "jar_sha256": None,
            "expected_sha256": expected_sha,
            "jar_verified": False,
            "tla_version": resolved_ver,
            "java_bin": None,
            "java_version": None,
            "error_summary": backend_error or "TLC unavailable.",
        }

    java_bin: Optional[str] = None
    java_version: Optional[str] = None
    if backend_kind == "jar":
        java_bin = prefix[0]
        java_ok, java_version, java_err = probe_java(java_bin, env=active_env)
        if not java_ok:
            return {
                "ok": False,
                "status": "unavailable",
                "backend": backend_kind,
                "prefix": None,
                "jar_path": None,
                "jar_sha256": None,
                "expected_sha256": expected_sha,
                "jar_verified": False,
                "tla_version": resolved_ver,
                "java_bin": java_bin,
                "java_version": None,
                "error_summary": java_err or "Java runtime check failed.",
            }
    else:
        java_bin, java_version, java_err = find_working_java(active_env, active_home)
        if java_bin is None:
            return {
                "ok": False,
                "status": "unavailable",
                "backend": backend_kind,
                "prefix": None,
                "jar_path": None,
                "jar_sha256": None,
                "expected_sha256": expected_sha,
                "jar_verified": False,
                "tla_version": resolved_ver,
                "java_bin": None,
                "java_version": None,
                "error_summary": java_err
                or "tlc found on PATH, but java is not usable.",
            }

    jar_file = _extract_jar_from_prefix(prefix) if backend_kind == "jar" else None
    actual_sha: Optional[str] = None
    jar_verified = False

    if jar_file is not None and jar_file.is_file():
        actual_sha = sha256_file(jar_file)

    if expected_sha is not None:
        if jar_file is None or actual_sha is None:
            return {
                "ok": False,
                "status": "error",
                "backend": backend_kind,
                "prefix": None,
                "jar_path": str(jar_file) if jar_file else None,
                "jar_sha256": actual_sha,
                "expected_sha256": expected_sha,
                "jar_verified": False,
                "tla_version": resolved_ver,
                "java_bin": java_bin,
                "java_version": java_version,
                "error_summary": (
                    "SHA-256 verification requires the tla2tools.jar backend. "
                    f"{DOWNLOAD_HINT}"
                ),
            }
        if not hmac.compare_digest(actual_sha, expected_sha):
            # A download does not replace a jar the user chose or a damaged cached one.
            cached = default_cache_jar_path(resolved_ver or "", active_env, active_home)
            chosen = jar is not None or jar_sha256 is not None or explicit_env_jar
            hint = "" if chosen or cached.exists() else f". {DOWNLOAD_HINT}"
            return {
                "ok": False,
                "status": "error",
                "backend": backend_kind,
                "prefix": None,
                "jar_path": str(jar_file),
                "jar_sha256": actual_sha,
                "expected_sha256": expected_sha,
                "jar_verified": False,
                "tla_version": resolved_ver,
                "java_bin": java_bin,
                "java_version": java_version,
                "error_summary": (
                    f"tla2tools.jar SHA-256 mismatch at {jar_file}: "
                    f"expected {expected_sha}, got {actual_sha}{hint}"
                ),
            }
        jar_verified = True

    return {
        "ok": True,
        "status": "available",
        "backend": backend_kind,
        "prefix": prefix,
        "jar_path": str(jar_file) if jar_file else None,
        "jar_sha256": actual_sha,
        "expected_sha256": expected_sha,
        "jar_verified": jar_verified,
        "tla_version": resolved_ver,
        "java_bin": java_bin,
        "java_version": java_version,
        "error_summary": None,
    }


def check_backend(
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    jar_sha256: Optional[str] = None,
    strict: bool = False,
    fetch_jar: bool = False,
    allow_unpinned_jar: bool = False,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    jar_paths: Optional[Tuple[Path, ...]] = None,
    lockfile: Optional[Path] = None,
) -> Dict[str, Any]:
    """Check whether Java + TLC are usable and (when requested) SHA-256-verified."""
    prepared = _prepare_backend(
        jar=jar,
        tla_version=tla_version,
        jar_sha256=jar_sha256,
        strict=strict,
        verify_jar=False,
        fetch_jar=fetch_jar,
        allow_unpinned_jar=allow_unpinned_jar,
        env=env,
        home=home,
        jar_paths=jar_paths,
        lockfile=lockfile,
    )
    return {
        "status": prepared["status"],
        "backend": prepared["backend"],
        "java_bin": prepared["java_bin"],
        "java_version": prepared["java_version"],
        "jar_path": prepared["jar_path"],
        "jar_sha256": prepared["jar_sha256"],
        "expected_sha256": prepared["expected_sha256"],
        "jar_verified": prepared["jar_verified"],
        "tla_version": prepared["tla_version"],
        "error_summary": prepared["error_summary"],
    }


def parse_counterexample(output: str) -> Tuple[List[str], bool]:
    """Extract state blocks from TLC trace output."""
    lines = output.splitlines()
    marker_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if any(marker in line for marker in TRACE_MARKERS):
            marker_idx = idx + 1
            break
    if marker_idx is None:
        init_idx: Optional[int] = None
        for idx, line in enumerate(lines):
            if INITIAL_VIOLATION_RE.match(line.strip()):
                init_idx = idx + 1
                break
        if init_idx is None:
            return [], False
        body: List[str] = []
        for line in lines[init_idx:]:
            stripped = line.strip()
            if (
                STATS_RE.match(line)
                or line.startswith(TRACE_STOP_PREFIXES)
                or (body and not stripped)
                or (body and line.startswith("Error:"))
            ):
                break
            if stripped:
                body.append(line.rstrip())
        if not body:
            return [], False
        return ["State 1: <Initial predicate>\n" + "\n".join(body).strip()], False

    states: List[str] = []
    current: List[str] = []
    truncated = False

    for line in lines[marker_idx:]:
        stripped = line.strip()
        if (
            STATS_RE.match(line)
            or line.startswith(TRACE_STOP_PREFIXES)
            or ((current or states) and line.startswith("Error:"))
        ):
            break
        if STATE_HEADER_RE.match(stripped):
            if current:
                if len(states) < MAX_COUNTEREXAMPLE_STATES:
                    states.append("\n".join(current).strip())
                else:
                    truncated = True
                    break
            current = [stripped]
        elif current:
            if stripped or current[-1] != "":
                current.append(line.rstrip())

    if current and not truncated:
        if len(states) < MAX_COUNTEREXAMPLE_STATES:
            states.append("\n".join(current).strip())
        else:
            truncated = True

    return states, truncated


def cfg_tokens(text: str) -> Iterator["re.Match[str]"]:
    """Every .cfg token in order, without comments. An unclosed comment yields its `(*`."""
    pos = depth = 0
    opened: Optional["re.Match[str]"] = None
    while True:
        match = (_CFG_COMMENT_EDGE_RE if depth else _CFG_TOKEN_RE).search(text, pos)
        if match is None:
            if depth and opened:
                yield opened
            return
        pos, token = match.end(), match.group()
        if token == "(*":
            opened = opened if depth else match
            depth += 1
        elif depth:
            depth -= 1
        elif not token.startswith("\\*"):
            yield match


def find_cfg_stop(cfg: Path) -> Optional[str]:
    """Describe the first place where TLC 1.7.4 stops reading a .cfg without an error.

    It then ignores every later setting, so a dropped INVARIANT would look like a pass.
    """
    text = cfg.read_text(encoding="utf-8", errors="replace")
    for token in cfg_tokens(text):
        is_string = len(token.group()) > 1 and token.group().startswith('"')
        stop = None if is_string else _CFG_STOP_RE.search(token.group())
        if stop:
            char = stop.group()
            shown = char if "!" <= char[0] <= "~" else f"U+{ord(char):04X}"
            what = "unclosed comment" if char == "(*" else f"unexpected {shown}"
            line = text.count("\n", 0, token.start()) + 1
            return f"{cfg.name} line {line}: {what}. TLC may ignore every setting after it."
    return None


def _joined_message(lines: Sequence[str]) -> str:
    """Join lines up to a blank one or the start of the next message."""
    taken: List[str] = []
    for line in lines:
        if not line or line.startswith(("Error:", *TRACE_STOP_PREFIXES)):
            break
        taken.append(line)
    return " ".join(taken)


def _sany_message(lines: Sequence[str]) -> Optional[str]:
    """Return the first message the TLA+ parser lists, with its place in the spec."""
    for idx, line in enumerate(lines):
        count = SANY_MESSAGE_COUNT_RE.match(line)
        if count is None:
            continue
        # A blank line, the place, a blank line, then the message.
        place = _joined_message(lines[idx + 2 :])
        message = _joined_message(lines[idx + 4 :])
        if place.startswith("line "):
            message = f"Semantic error at {place}: {message}"
        more = f" (first of {count.group(1)})" if count.group(1) != "1" else ""
        return message + more
    return None


def extract_error_summary(output: str) -> Optional[str]:
    """Return TLC's first error on one line, with its reason and its place in the spec."""
    lines = [line.strip() for line in output.splitlines()]
    bad_module = next(filter(None, map(SANY_BAD_MODULE_RE.match, lines)), None)
    in_module = f" in module {bad_module.group(1)}" if bad_module else ""
    for idx, line in enumerate(lines):
        if line == "***Parse Error***":
            return f"Parse error{in_module}: {_joined_message(lines[idx + 1 :])}"
        if line.startswith("Lexical error"):
            return line.replace("Lexical error", f"Lexical error{in_module}", 1)
        if line == "Semantic errors:" or "Parsing or semantic analysis failed" in line:
            return _sany_message(lines) or line
        if not line.startswith("Error:") or any(m in line for m in TRACE_MARKERS):
            continue
        if "is violated by the initial state:" in line:
            return line
        summary = f"{line} {_joined_message(lines[idx + 1 :])}".rstrip()
        if len(summary) > MAX_SUMMARY_CHARS:
            summary = summary[:MAX_SUMMARY_CHARS] + "..."
        positions = [m for m in map(EVAL_POSITION_RE.match, lines) if m]
        if positions:
            # TLC lists the nested expressions from the outside in.
            summary += f" At line {positions[-1].group(1)}."
        return summary
    return None


def parse_tlc_output(stdout: str, stderr: str, returncode: int) -> Dict[str, Any]:
    """Classify TLC exit status and extract metrics and counterexamples."""
    combined = "\n".join(part for part in (stdout, stderr) if part).strip()

    version_match = VERSION_RE.search(combined)
    tlc_version = version_match.group(1) if version_match else None

    stats_matches = STATS_RE.findall(combined)
    states_generated: Optional[int] = None
    distinct_states: Optional[int] = None
    if stats_matches:
        last_gen, last_distinct = stats_matches[-1]
        states_generated = int(last_gen.replace(",", ""))
        distinct_states = int(last_distinct.replace(",", ""))

    depth_match = DEPTH_RE.search(combined)
    depth = int(depth_match.group(1).replace(",", "")) if depth_match else None

    error_summary = extract_error_summary(combined)
    counterexample, counterexample_truncated = parse_counterexample(combined)
    violated_match = VIOLATED_INV_RE.search(combined)
    violated_invariant = violated_match.group(1) if violated_match else None

    if returncode == 0 and SUCCESS_BANNER in combined:
        status = "pass"
    elif (
        returncode in (150, 151)
        or "Parsing or semantic analysis failed" in combined
        or "Semantic errors:" in combined
        or "***Parse Error***" in combined
        or "Lexical error" in combined
    ):
        status = "syntax_error"
    elif returncode == 11 or "Error: Deadlock reached." in combined:
        status = "deadlock"
    elif returncode in EVAL_FAILURE_RETURN_CODES and FAILED_ASSERT not in combined:
        status = "error"
    elif (
        returncode in (10, 12, 13, 14)
        or violated_invariant is not None
        or any(marker in combined for marker in TRACE_MARKERS)
        or "Temporal properties were violated." in combined
        or "is violated." in combined
        or "is violated by the initial state:" in combined
    ):
        status = "violation"
    else:
        status = "error"

    return {
        "status": status,
        "returncode": returncode,
        "tlc_version": tlc_version,
        "states_generated": states_generated,
        "distinct_states": distinct_states,
        "depth": depth,
        "error_summary": error_summary,
        "violated_invariant": violated_invariant,
        "counterexample": counterexample,
        "counterexample_truncated": counterexample_truncated,
    }


def parse_coverage_output(
    output: str,
) -> Tuple[bool, List[Dict[str, Any]], List[str], List[str]]:
    """Extract action-level coverage rows from the final TLC coverage block.

    Returns (complete, actions, dead_actions, unrecognized_rows) where:
    - complete is True only when both 'The coverage statistics at ...' and an
      'End of statistics' footer appear for the final block. After a completed
      run that is the block below the completion banner. The blocks above it are
      periodic snapshots and never count.
    - actions records module, action name, source location (line/col), distinct,
      and total hit counts.
    - dead_actions lists names with total == 0.
    - unrecognized_rows captures any action-shaped line (starts with '<' or
      contains 'line N, col M') inside the block that failed to parse as a
      known coverage row, header, single-count entry, or subexpression row.
    """
    lines = output.splitlines()
    start_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if SUCCESS_BANNER in line:
            start_idx = None
        elif line.startswith(COVERAGE_HEADER_PREFIX):
            start_idx = idx + 1
    if start_idx is None:
        return False, [], [], []

    actions: List[Dict[str, Any]] = []
    unrecognized_rows: List[str] = []
    complete = False

    for line in lines[start_idx:]:
        stripped = line.strip()
        if stripped == COVERAGE_END_MARKER or stripped.startswith(
            COVERAGE_LONG_RUN_END_PREFIX
        ):
            complete = True
            break
        if not stripped or COVERAGE_DIVIDER_RE.match(line):
            continue
        if COVERAGE_SUBEXPR_RE.match(line):
            continue

        match = COVERAGE_ACTION_RE.match(line)
        if match is not None:
            actions.append(
                {
                    "name": match.group("name"),
                    "module": match.group("module").strip(),
                    "line": int(match.group("line")),
                    "col": int(match.group("col")),
                    "end_line": int(match.group("end_line")),
                    "end_col": int(match.group("end_col")),
                    "distinct": int(match.group("distinct").replace(",", "")),
                    "total": int(match.group("total").replace(",", "")),
                }
            )
            continue

        if COVERAGE_HEADER_ONLY_RE.match(line) or COVERAGE_SINGLE_COUNT_RE.match(line):
            continue

        if stripped.startswith("<") or ACTION_SHAPED_LINE_RE.search(line):
            unrecognized_rows.append(line.rstrip())

    dead_actions = [str(row["name"]) for row in actions if row["total"] == 0]
    return complete, actions, dead_actions, unrecognized_rows


def validate_workers(value: str) -> str:
    if value == "auto":
        return value
    try:
        count = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"workers must be 'auto' or an integer between 1 and {MAX_WORKERS}"
        ) from exc
    if not 1 <= count <= MAX_WORKERS:
        raise argparse.ArgumentTypeError(
            f"workers must be between 1 and {MAX_WORKERS}, got {count}"
        )
    return str(count)


def validate_timeout(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"timeout must be an integer between 1 and {MAX_TIMEOUT}"
        ) from exc
    if not 1 <= seconds <= MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(
            f"timeout must be between 1 and {MAX_TIMEOUT}, got {seconds}"
        )
    return seconds


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate the backend and every descendant in its process group."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError:
        proc.terminate()

    try:
        proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            proc.kill()
        proc.communicate()
        return

    try:
        os.killpg(proc.pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def _error_result(
    message: str,
    status: str = "error",
    backend: Optional[str] = None,
    spec: Optional[Path] = None,
    config: Optional[Path] = None,
    coverage_finding: bool = False,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "status": status,
        "returncode": None,
        "error_summary": message,
        "counterexample": [],
        "counterexample_truncated": False,
    }
    if coverage_finding:
        payload["coverage_finding"] = True
    if backend is not None or status == "unavailable":
        payload["backend"] = backend
    if spec is not None:
        payload["spec"] = str(spec)
        payload["config"] = str(config) if config else None
    return payload


def run_model_check(
    spec: Path,
    config: Optional[Path] = None,
    workers: Optional[str] = None,
    timeout: int = 60,
    check_deadlock: bool = True,
    coverage: bool = False,
    fail_on_dead_actions: bool = False,
    strict: bool = False,
    verify_jar: bool = False,
    dump_dot: Optional[Path] = None,
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    jar_sha256: Optional[str] = None,
    fetch_jar: bool = False,
    allow_unpinned_jar: bool = False,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    jar_paths: Optional[Tuple[Path, ...]] = None,
    lockfile: Optional[Path] = None,
    prepared_backend: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run TLC against spec in an isolated temporary working directory."""
    if strict:
        coverage = True
        fail_on_dead_actions = True
        if workers is None:
            workers = "1"
        elif workers != "1":
            return _error_result(
                f"--strict requires --workers 1 for determinism, got {workers!r}."
            )
    else:
        if workers is None:
            workers = "auto"

    if fail_on_dead_actions and not coverage:
        raise ValueError("fail_on_dead_actions requires coverage=True")

    resolved_spec = spec.resolve()
    if not resolved_spec.is_file() or resolved_spec.suffix != ".tla":
        return _error_result(f"Spec must be an existing .tla file: {spec}")

    resolved_cfg: Optional[Path] = None
    if config is not None:
        resolved_cfg = config.resolve()
        if not resolved_cfg.is_file():
            return _error_result(f"Config file not found: {config}")
    else:
        sibling_cfg = resolved_spec.with_suffix(".cfg")
        if sibling_cfg.is_file():
            resolved_cfg = sibling_cfg
    cfg_stop = find_cfg_stop(resolved_cfg) if resolved_cfg else None
    if cfg_stop:
        return _error_result(
            cfg_stop, status="syntax_error", spec=resolved_spec, config=resolved_cfg
        )

    resolved_dot: Optional[Path] = None
    if dump_dot is not None:
        if not dump_dot.name or dump_dot.name in (".", ".."):
            return _error_result(f"dump_dot must name a file: {dump_dot}")
        if not dump_dot.name.endswith(".dot") and dump_dot.is_dir():
            return _error_result(f"dump_dot points to a directory: {dump_dot}")
        normalized_dot = (
            dump_dot
            if dump_dot.name.endswith(".dot")
            else dump_dot.with_name(f"{dump_dot.name}.dot")
        )
        if not normalized_dot.parent.is_dir():
            return _error_result(
                f"dump_dot parent directory does not exist: {normalized_dot.parent}"
            )
        resolved_dot = normalized_dot.parent.resolve() / normalized_dot.name
        if normalized_dot.is_symlink() or resolved_dot.is_symlink():
            return _error_result(f"dump_dot must not be a symlink: {normalized_dot}")
        if resolved_dot.exists() and resolved_dot.is_dir():
            return _error_result(f"dump_dot points to a directory: {normalized_dot}")

    backend_info = (
        prepared_backend
        if prepared_backend is not None
        else _prepare_backend(
            jar=jar,
            tla_version=tla_version,
            jar_sha256=jar_sha256,
            strict=strict,
            verify_jar=verify_jar,
            fetch_jar=fetch_jar,
            allow_unpinned_jar=allow_unpinned_jar,
            env=env,
            home=home,
            jar_paths=jar_paths,
            lockfile=lockfile,
        )
    )
    if not backend_info.get("ok"):
        return _error_result(
            str(backend_info.get("error_summary") or "TLC unavailable."),
            status=str(backend_info.get("status") or "error"),
            backend=backend_info.get("backend"),
            spec=resolved_spec,
            config=resolved_cfg,
        )

    backend_kind: Optional[str] = backend_info.get("backend")
    prefix: List[str] = list(backend_info["prefix"])
    resolved_ver: Optional[str] = backend_info.get("tla_version")

    deadline = time.monotonic() + timeout
    stdout = ""
    stderr = ""
    returncode = 1
    retried_without_spec_te = False

    skip_no_spec_te_first = resolved_ver == "1.7.4"
    attempts: Tuple[bool, ...] = (False,) if skip_no_spec_te_first else (True, False)

    with tempfile.TemporaryDirectory(prefix="tla-kit-tlc-") as tmp_root:
        workdir = Path(tmp_root)
        metadir = workdir / "states"
        metadir.mkdir()
        java_tmp = workdir / "java-tmp"
        java_tmp.mkdir()
        if "tlc2.TLC" in prefix:
            # TLC 1.7.4 unpacks Naturals.tla and the like into this folder. In the
            # shared one, runs at the same time read each other's half-written files.
            prefix.insert(prefix.index("tlc2.TLC"), f"-Djava.io.tmpdir={java_tmp}")

        # Copy sibling .tla and .cfg modules into the isolated temp workdir so
        # local EXTENDS work and TLC never writes states/ or *_TTrace_* into
        # the repository working tree.
        spec_dir = resolved_spec.parent
        for src in (*spec_dir.glob("*.tla"), *spec_dir.glob("*.cfg")):
            if src.is_file():
                shutil.copy2(src, workdir / src.name)

        staged_cfg_name: Optional[str] = None
        if resolved_cfg is not None:
            if resolved_cfg.parent == spec_dir:
                staged_cfg_name = resolved_cfg.name
            else:
                staged_cfg_name = "__tla_kit_active.cfg"
                shutil.copy2(resolved_cfg, workdir / staged_cfg_name)

        def _build_cmd(include_no_spec_te: bool) -> List[str]:
            cmd = [*prefix, "-cleanup"]
            if include_no_spec_te:
                cmd.append("-noGenerateSpecTE")
            cmd.extend(["-metadir", str(metadir), "-workers", workers])
            if not check_deadlock:
                cmd.append("-deadlock")
            if coverage:
                cmd.extend(["-coverage", "1"])
            if resolved_dot is not None:
                cmd.extend(["-dump", "dot,actionlabels", str(resolved_dot)])
            if staged_cfg_name is not None:
                cmd.extend(["-config", staged_cfg_name])
            cmd.append(resolved_spec.name)
            return cmd

        timed_out = (
            f"TLC timed out after {timeout}s. Pass a longer --timeout (up to "
            f"{MAX_TIMEOUT} seconds) or use smaller constants in the .cfg."
        )
        for include_no_spec_te in attempts:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _error_result(
                    timed_out,
                    status="timeout",
                    backend=backend_kind,
                    spec=resolved_spec,
                    config=resolved_cfg,
                )
            cmd = _build_cmd(include_no_spec_te)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(workdir),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    start_new_session=True,
                )
            except OSError as exc:
                return _error_result(
                    f"Failed to execute TLC: {exc}",
                    backend=backend_kind,
                    spec=resolved_spec,
                    config=resolved_cfg,
                )

            try:
                stdout, stderr = proc.communicate(timeout=remaining)
            except subprocess.TimeoutExpired:
                _terminate_process_group(proc)
                return _error_result(
                    timed_out,
                    status="timeout",
                    backend=backend_kind,
                    spec=resolved_spec,
                    config=resolved_cfg,
                )
            except BaseException:
                if proc.poll() is None:
                    _terminate_process_group(proc)
                raise

            returncode = proc.returncode
            combined_attempt = f"{stdout}\n{stderr}"
            if (
                include_no_spec_te
                and returncode != 0
                and UNSUPPORTED_SPEC_TE_RE.search(combined_attempt)
            ):
                retried_without_spec_te = True
                continue
            break

    result = parse_tlc_output(stdout, stderr, returncode)
    result["backend"] = backend_kind
    result["spec"] = str(resolved_spec)
    result["config"] = str(resolved_cfg) if resolved_cfg else None
    result["jar_verified"] = bool(backend_info.get("jar_verified"))
    if backend_info.get("jar_path"):
        result["jar_path"] = backend_info["jar_path"]
    if retried_without_spec_te:
        result["no_generate_spec_te_supported"] = False

    strict_cov_mode = strict or fail_on_dead_actions
    if coverage:
        combined_full = "\n".join(part for part in (stdout, stderr) if part)
        complete, actions, dead_actions, unrecognized_rows = parse_coverage_output(
            combined_full
        )
        result["coverage_complete"] = complete
        result["actions"] = actions
        result["dead_actions"] = dead_actions
        result["unrecognized_coverage_rows"] = unrecognized_rows
        if result["status"] == "pass":
            if not complete:
                result["status"] = "error"
                result["coverage_finding"] = strict_cov_mode
                result["error_summary"] = (
                    "Incomplete or missing TLC coverage statistics block"
                )
            elif unrecognized_rows:
                result["status"] = "error"
                result["coverage_finding"] = strict_cov_mode
                result["error_summary"] = (
                    f"Unrecognized TLC coverage row(s) ({len(unrecognized_rows)}): "
                    f"{unrecognized_rows[0]}"
                )
            elif not actions:
                result["status"] = "error"
                result["coverage_finding"] = strict_cov_mode
                result["error_summary"] = "TLC coverage block reported zero actions"
            elif fail_on_dead_actions and dead_actions:
                result["status"] = "dead_actions"
                result["error_summary"] = (
                    f"Dead actions never fired (0 hits): {', '.join(dead_actions)}"
                )

    if strict and result["status"] == "pass":
        missing_metrics = [
            name
            for name in ("states_generated", "distinct_states", "depth")
            if result.get(name) is None
        ]
        if missing_metrics:
            result["status"] = "error"
            result["coverage_finding"] = True
            result["error_summary"] = (
                "Strict mode requires parsed TLC state metrics; missing: "
                + ", ".join(missing_metrics)
            )

    if resolved_dot is not None:
        result["dot_path"] = str(resolved_dot)
    if result["status"] in ("syntax_error", "error") and not result["error_summary"]:
        tail = "\n".join(
            line.strip() for line in (stderr or stdout).splitlines() if line.strip()
        )[-400:]
        result["error_summary"] = tail or f"TLC exited with code {returncode}"
    return result


def _normalize_rel_posix(path_str: str) -> str:
    cleaned = PurePosixPath(path_str.replace("\\", "/")).as_posix()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _matches_exclude(rel_posix: str, patterns: Sequence[str]) -> bool:
    norm = _normalize_rel_posix(rel_posix)
    for raw_pat in patterns:
        pat = _normalize_rel_posix(raw_pat)
        if not pat:
            continue
        if fnmatch.fnmatch(norm, pat):
            return True
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        if pat.startswith("**/") and fnmatch.fnmatch(norm, pat[3:]):
            return True
        if not any(ch in pat for ch in "*?["):
            trimmed = pat.rstrip("/")
            if norm == trimmed or norm.startswith(trimmed + "/"):
                return True
    return False


def _list_repo_files(repo: Path) -> Tuple[List[str], bool]:
    """List repo-relative POSIX file paths via git ls-files (or walk if not a git repo).

    Returns (rel_paths, used_git). Raises RuntimeError on git execution errors.
    """
    try:
        probe = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Failed to invoke git in {repo}: {exc}") from exc

    if probe.returncode == 0 and probe.stdout.strip() == "true":
        try:
            proc = subprocess.run(
                ["git", "--literal-pathspecs", "-C", str(repo), "ls-files", "-z"],
                capture_output=True,
                # A file name on Linux can hold any byte.
                encoding=sys.getfilesystemencoding(),
                errors="surrogateescape",
                timeout=GIT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"git ls-files failed in {repo}: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"git ls-files failed in {repo}: {detail}")
        files = [
            _normalize_rel_posix(item)
            for item in proc.stdout.split("\0")
            if item and (repo / item).is_file()
        ]
        return sorted(set(files)), True

    stderr_lower = probe.stderr.lower()
    if "not a git repository" not in stderr_lower:
        detail = probe.stderr.strip() or f"exit code {probe.returncode}"
        raise RuntimeError(f"git rev-parse failed in {repo}: {detail}")

    walked: List[str] = []
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in sorted(dirnames) if d not in IGNORED_DIRS]
        for fname in sorted(filenames):
            rel = Path(dirpath, fname).relative_to(repo).as_posix()
            walked.append(_normalize_rel_posix(rel))
    return sorted(set(walked)), False


def load_helper_modules(
    repo: Path,
    lock_file: Optional[Path] = None,
    extra_helpers: Sequence[str] = (),
) -> Set[str]:
    """Load helper_modules from tla.lock.json (if present) plus explicit CLI helpers."""
    helpers: Set[str] = {_normalize_rel_posix(h) for h in extra_helpers if h.strip()}
    resolved_lock: Optional[Path] = None
    if lock_file is not None:
        resolved_lock = lock_file.resolve()
        if not resolved_lock.is_file():
            raise RuntimeError(f"Lock file not found: {lock_file}")
    else:
        default_lock = repo / "tla.lock.json"
        if default_lock.is_file():
            resolved_lock = default_lock

    if resolved_lock is not None:
        try:
            data = json.loads(resolved_lock.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Failed to parse lock file {resolved_lock}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"Lock file must contain a JSON object: {resolved_lock}")
        raw_helpers = data.get("helper_modules", [])
        if not isinstance(raw_helpers, list) or not all(
            isinstance(item, str) for item in raw_helpers
        ):
            raise RuntimeError(
                f"Lock file 'helper_modules' must be a list of strings: {resolved_lock}"
            )
        for item in raw_helpers:
            if item.strip():
                helpers.add(_normalize_rel_posix(item))
    return helpers


def discover_repo_models(
    repo: Path,
    excludes: Sequence[str] = (),
    lock_file: Optional[Path] = None,
    extra_helpers: Sequence[str] = (),
) -> Dict[str, Any]:
    """Discover paired .tla/.cfg models and orphan files in a repository."""
    resolved_repo = repo.resolve()
    if not resolved_repo.is_dir():
        raise RuntimeError(f"Repository directory not found: {repo}")

    helpers = load_helper_modules(
        resolved_repo, lock_file=lock_file, extra_helpers=extra_helpers
    )
    all_files, used_git = _list_repo_files(resolved_repo)

    tla_by_key: Dict[Tuple[str, str], str] = {}
    cfg_by_key: Dict[Tuple[str, str], str] = {}

    for rel in all_files:
        if _matches_exclude(rel, excludes):
            continue
        p = PurePosixPath(rel)
        key = (p.parent.as_posix(), p.stem)
        if p.suffix == ".tla":
            tla_by_key[key] = rel
        elif p.suffix == ".cfg":
            cfg_by_key[key] = rel

    pairs: List[Tuple[str, str]] = []
    orphan_tla: List[str] = []
    orphan_cfg: List[str] = []
    matched_helpers: List[str] = []

    for key in sorted(set(tla_by_key.keys()) | set(cfg_by_key.keys())):
        tla_rel = tla_by_key.get(key)
        cfg_rel = cfg_by_key.get(key)
        if tla_rel is not None and cfg_rel is not None:
            pairs.append((tla_rel, cfg_rel))
        elif tla_rel is not None:
            if tla_rel in helpers:
                matched_helpers.append(tla_rel)
            else:
                orphan_tla.append(tla_rel)
        elif cfg_rel is not None:
            orphan_cfg.append(cfg_rel)

    return {
        "repo": str(resolved_repo),
        "used_git": used_git,
        "pairs": pairs,
        "helper_modules": sorted(matched_helpers),
        "orphans": {
            "tla_without_cfg": sorted(orphan_tla),
            "cfg_without_tla": sorted(orphan_cfg),
        },
    }


def run_all_models(
    repo: Path,
    excludes: Sequence[str] = (),
    lock_file: Optional[Path] = None,
    extra_helpers: Sequence[str] = (),
    workers: Optional[str] = None,
    timeout: int = 60,
    check_deadlock: bool = True,
    coverage: bool = False,
    fail_on_dead_actions: bool = False,
    strict: bool = False,
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    jar_sha256: Optional[str] = None,
    fetch_jar: bool = False,
    allow_unpinned_jar: bool = False,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    jar_paths: Optional[Tuple[Path, ...]] = None,
    lockfile: Optional[Path] = None,
) -> Dict[str, Any]:
    """Discover and model-check every tracked .tla/.cfg pair in repo."""
    if strict:
        coverage = True
        fail_on_dead_actions = True
        if workers is None:
            workers = "1"
        elif workers != "1":
            return {
                "status": "error",
                "repo": str(repo.resolve()),
                "error_summary": f"--strict requires --workers 1, got {workers!r}.",
                "models": [],
                "passed": 0,
                "failed": 0,
                "orphans": {"tla_without_cfg": [], "cfg_without_tla": []},
            }
    else:
        if workers is None:
            workers = "auto"

    try:
        discovered = discover_repo_models(
            repo=repo,
            excludes=excludes,
            lock_file=lock_file,
            extra_helpers=extra_helpers,
        )
    except RuntimeError as exc:
        return {
            "status": "error",
            "repo": str(repo.resolve()),
            "error_summary": str(exc),
            "models": [],
            "passed": 0,
            "failed": 0,
            "orphans": {"tla_without_cfg": [], "cfg_without_tla": []},
        }

    resolved_repo = Path(discovered["repo"])
    pairs: List[Tuple[str, str]] = discovered["pairs"]
    orphans: Dict[str, List[str]] = discovered["orphans"]
    has_orphans = bool(orphans["tla_without_cfg"] or orphans["cfg_without_tla"])

    if not pairs:
        status = "orphans" if has_orphans else "no_models"
        summary_msg = (
            "Orphan .tla/.cfg files found and zero paired models discovered."
            if has_orphans
            else f"No paired .tla/.cfg models found in {resolved_repo}."
        )
        return {
            "status": status,
            "repo": str(resolved_repo),
            "used_git": discovered["used_git"],
            "helper_modules": discovered["helper_modules"],
            "models": [],
            "passed": 0,
            "failed": 0,
            "orphans": orphans,
            "error_summary": summary_msg,
        }

    backend_info = _prepare_backend(
        jar=jar,
        tla_version=tla_version,
        jar_sha256=jar_sha256,
        strict=strict,
        verify_jar=False,
        fetch_jar=fetch_jar,
        allow_unpinned_jar=allow_unpinned_jar,
        env=env,
        home=home,
        jar_paths=jar_paths,
        lockfile=lockfile,
    )
    if not backend_info.get("ok"):
        return {
            "status": str(backend_info.get("status") or "error"),
            "repo": str(resolved_repo),
            "used_git": discovered["used_git"],
            "backend": backend_info.get("backend"),
            "helper_modules": discovered["helper_modules"],
            "models": [],
            "passed": 0,
            "failed": 0,
            "orphans": orphans,
            "error_summary": str(
                backend_info.get("error_summary") or "TLC unavailable."
            ),
        }

    models_out: List[Dict[str, Any]] = []
    passed_count = 0
    failed_count = 0
    has_operational_error = False

    for tla_rel, cfg_rel in pairs:
        res = run_model_check(
            spec=resolved_repo / tla_rel,
            config=resolved_repo / cfg_rel,
            workers=workers,
            timeout=timeout,
            check_deadlock=check_deadlock,
            coverage=coverage,
            fail_on_dead_actions=fail_on_dead_actions,
            strict=strict,
            env=env,
            home=home,
            jar_paths=jar_paths,
            lockfile=lockfile,
            prepared_backend=backend_info,
        )
        res["spec_rel"] = tla_rel
        res["cfg_rel"] = cfg_rel
        models_out.append(res)
        code = exit_code_for(res)
        if code == 0:
            passed_count += 1
        elif code == 2:
            failed_count += 1
        else:
            failed_count += 1
            has_operational_error = True

    overall_status: str
    error_summary: Optional[str] = None
    if has_operational_error:
        overall_status = "error"
        error_summary = f"{failed_count}/{len(pairs)} model(s) encountered errors."
    elif failed_count > 0:
        overall_status = "failed"
        error_summary = f"{failed_count}/{len(pairs)} model(s) failed verification."
    elif has_orphans:
        overall_status = "orphans"
        parts: List[str] = []
        if orphans["tla_without_cfg"]:
            parts.append(
                "unregistered .tla without .cfg: "
                + ", ".join(orphans["tla_without_cfg"])
            )
        if orphans["cfg_without_tla"]:
            parts.append(
                "orphan .cfg without .tla: " + ", ".join(orphans["cfg_without_tla"])
            )
        error_summary = "; ".join(parts)
    else:
        overall_status = "pass"

    return {
        "status": overall_status,
        "repo": str(resolved_repo),
        "used_git": discovered["used_git"],
        "backend": backend_info.get("backend"),
        "jar_path": backend_info.get("jar_path"),
        "jar_verified": bool(backend_info.get("jar_verified")),
        "helper_modules": discovered["helper_modules"],
        "models": models_out,
        "passed": passed_count,
        "failed": failed_count,
        "orphans": orphans,
        "error_summary": error_summary,
    }


def format_text(result: Dict[str, Any]) -> str:
    if "models" in result:
        lines = [
            f"status: {result['status']} "
            f"(passed={result.get('passed', 0)}, failed={result.get('failed', 0)})"
        ]
        if result.get("repo"):
            lines.append(f"repo: {result['repo']}")
        if result.get("jar_path"):
            verified = "verified" if result.get("jar_verified") else "unverified"
            lines.append(f"jar: {result['jar_path']} ({verified})")
        for model in result.get("models") or []:
            spec_label = model.get("spec_rel") or model.get("spec")
            stats = ""
            if model.get("states_generated") is not None:
                stats = (
                    f" states={model['states_generated']}"
                    f" distinct={model.get('distinct_states')}"
                    f" depth={model.get('depth')}"
                )
            if "actions" in model:
                dead = model.get("dead_actions") or []
                stats += f" actions={len(model['actions'])} dead={len(dead)}"
            lines.append(f"  [{model['status']}] {spec_label}{stats}")
            if model.get("error_summary"):
                lines.append(f"    summary: {model['error_summary']}")
        orphans = result.get("orphans") or {}
        if orphans.get("tla_without_cfg"):
            lines.append(
                "orphan .tla without .cfg: " + ", ".join(orphans["tla_without_cfg"])
            )
        if orphans.get("cfg_without_tla"):
            lines.append(
                "orphan .cfg without .tla: " + ", ".join(orphans["cfg_without_tla"])
            )
        if result.get("error_summary"):
            lines.append(f"summary: {result['error_summary']}")
        return "\n".join(lines).rstrip()

    lines = [f"status: {result['status']}"]
    if result.get("backend"):
        lines.append(f"backend: {result['backend']}")
    if result.get("java_version"):
        lines.append(f"java: {result['java_version']}")
    if result.get("jar_path"):
        verified = "verified" if result.get("jar_verified") else "unverified"
        lines.append(f"jar: {result['jar_path']} ({verified})")
    if result.get("tlc_version"):
        lines.append(f"tlc_version: {result['tlc_version']}")
    if result.get("spec"):
        lines.append(f"spec: {result['spec']}")
    if result.get("config"):
        lines.append(f"config: {result['config']}")
    if result.get("states_generated") is not None:
        lines.append(
            f"states: {result['states_generated']} generated, "
            f"{result.get('distinct_states')} distinct, depth {result.get('depth')}"
        )
    if "actions" in result:
        dead = result.get("dead_actions") or []
        unrec = result.get("unrecognized_coverage_rows") or []
        incomplete_suffix = (
            "" if result.get("coverage_complete", True) else " [incomplete]"
        )
        unrec_suffix = f" [unrecognized={len(unrec)}]" if unrec else ""
        lines.append(
            f"coverage: {len(result['actions'])} actions, {len(dead)} dead"
            + (f" ({', '.join(dead)})" if dead else "")
            + incomplete_suffix
            + unrec_suffix
        )
    if result.get("error_summary"):
        lines.append(f"summary: {result['error_summary']}")
    counterexample = result.get("counterexample") or []
    if counterexample:
        lines.append("counterexample:")
        for state in counterexample:
            lines.append(state)
            lines.append("")
        if result.get("counterexample_truncated"):
            lines.append(f"(truncated at {MAX_COUNTEREXAMPLE_STATES} states)")
    return "\n".join(lines).rstrip()


def exit_code_for(result: Dict[str, Any]) -> int:
    status = result.get("status")
    if status in ("pass", "available"):
        return 0
    if status in (
        "violation",
        "deadlock",
        "dead_actions",
        "failed",
        "orphans",
        "no_models",
    ):
        return 2
    if status == "error" and result.get("coverage_finding"):
        return 2
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = KitArgumentParser(
        description="Run TLC model checker cleanly and output structured results."
    )
    parser.add_argument(
        "spec",
        nargs="?",
        type=Path,
        help="Path to the .tla module to model check.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Discover and verify all tracked .tla/.cfg pairs in --repo.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Repository root for --all discovery (defaults to current directory).",
    )
    parser.add_argument(
        "--exclude",
        type=str,
        action="append",
        default=None,
        help="Repo-relative glob pattern to exclude in --all mode (repeatable).",
    )
    parser.add_argument(
        "--lock-file",
        type=Path,
        default=None,
        help="Optional tla.lock.json path supplying helper_modules in --all mode.",
    )
    parser.add_argument(
        "--helper-module",
        type=str,
        action="append",
        default=None,
        help="Repo-relative .tla helper module exempt from requiring a .cfg (repeatable).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional .cfg path (defaults to sibling <Spec>.cfg when present).",
    )
    parser.add_argument(
        "--jar",
        type=Path,
        default=None,
        help="Explicit path to tla2tools.jar.",
    )
    parser.add_argument(
        "--tla-version",
        type=str,
        default=None,
        help="Pinned TLC version from tla2tools.lock.json (for example 1.7.4 or 1.8.0).",
    )
    parser.add_argument(
        "--fetch-jar",
        action="store_true",
        help="Download and SHA-256-verify the locked tla2tools.jar if missing from cache.",
    )
    parser.add_argument(
        "--allow-unpinned-jar",
        action="store_true",
        help="Skip lockfile SHA-256 verification even in --strict mode.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Implies --coverage, --fail-on-dead-actions, --workers 1, lockfile "
            "SHA-256 verification (unless --allow-unpinned-jar), and requires "
            "parsed state/depth counts."
        ),
    )
    parser.add_argument(
        "--workers",
        type=validate_workers,
        default=None,
        help="TLC worker count: 'auto' or 1..32 (default: '1' with --strict, else 'auto').",
    )
    parser.add_argument(
        "--timeout",
        type=validate_timeout,
        default=60,
        help="Timeout in seconds, 1..600 (default: 60).",
    )
    parser.add_argument(
        "--no-deadlock",
        action="store_true",
        help="Disable TLC deadlock checking (-deadlock).",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="Collect TLC action coverage (-coverage 1) and report zero-hit dead actions.",
    )
    parser.add_argument(
        "--fail-on-dead-actions",
        action="store_true",
        help="Return exit code 2 when --coverage finds actions with zero total hits.",
    )
    parser.add_argument(
        "--dump-dot",
        type=Path,
        default=None,
        help=(
            "Write the TLC reachable state graph in DOT format "
            "(-dump dot,actionlabels; appends .dot if omitted)."
        ),
    )
    parser.add_argument(
        "--jar-sha256",
        type=str,
        default=None,
        help="Require the resolved tla2tools.jar to match this 64-hex SHA-256 digest.",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Check whether Java and TLC are available (and verified if pinned).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check_only:
        result = check_backend(
            jar=args.jar,
            tla_version=args.tla_version,
            jar_sha256=args.jar_sha256,
            strict=args.strict,
            fetch_jar=args.fetch_jar,
            allow_unpinned_jar=args.allow_unpinned_jar,
        )
    elif args.all:
        if args.spec is not None:
            parser.error("positional spec cannot be combined with --all")
        if args.dump_dot is not None:
            parser.error("--dump-dot cannot be combined with --all")
        if args.fail_on_dead_actions and not (args.coverage or args.strict):
            result = _error_result("--fail-on-dead-actions requires --coverage.")
        else:
            result = run_all_models(
                repo=args.repo if args.repo is not None else Path("."),
                excludes=args.exclude or [],
                lock_file=args.lock_file,
                extra_helpers=args.helper_module or [],
                workers=args.workers,
                timeout=args.timeout,
                check_deadlock=not args.no_deadlock,
                coverage=args.coverage,
                fail_on_dead_actions=args.fail_on_dead_actions,
                strict=args.strict,
                jar=args.jar,
                tla_version=args.tla_version,
                jar_sha256=args.jar_sha256,
                fetch_jar=args.fetch_jar,
                allow_unpinned_jar=args.allow_unpinned_jar,
            )
    else:
        if args.spec is None:
            parser.error("spec is required unless --check-only or --all is set")
        if args.fail_on_dead_actions and not (args.coverage or args.strict):
            result = _error_result("--fail-on-dead-actions requires --coverage.")
        else:
            result = run_model_check(
                spec=args.spec,
                config=args.config,
                workers=args.workers,
                timeout=args.timeout,
                check_deadlock=not args.no_deadlock,
                coverage=args.coverage,
                fail_on_dead_actions=args.fail_on_dead_actions,
                strict=args.strict,
                dump_dot=args.dump_dot,
                jar=args.jar,
                tla_version=args.tla_version,
                jar_sha256=args.jar_sha256,
                fetch_jar=args.fetch_jar,
                allow_unpinned_jar=args.allow_unpinned_jar,
            )

    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(format_text(result))
    return exit_code_for(result)


if __name__ == "__main__":
    raise SystemExit(main())
