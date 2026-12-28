#!/usr/bin/env python3
"""Unified CLI and orchestration engine for agent-proof-kit.

Subcommands:
    doctor          Check Python, git, Java, and SHA-256-verified tla2tools.jar.
    fetch-tlc       Download and verify pinned tla2tools.jar into cache.
    demo            Run bundled TLA+ and PBT examples with mutation verification.
    init            Vendor verification tools, CI workflow, skills, and AGENTS.md block.
    install-skills  Install modular proof skills into project or user skill folders.
    lock            Generate or check canonical tla.lock.json for tracked models.
    verify          Run drift check, strict TLC on all models, and lock reconciliation.
    check           Delegate directly to run_tlc.py.
    drift           Delegate directly to check_spec_drift.py.
    statechart      Delegate directly to statechart.py.
    verify-vendor   Verify .vendor-manifest.json and/or kit vendored file byte-identity.
    sync-skills     Sync canonical tools/tla/ files into skills/*/scripts/.

Exit codes:
    0  Verified pass or action completed cleanly.
    2  Verification, drift, coverage, mutation, lock, or vendor-drift finding.
    1  Operational, usage, prerequisite, integrity, or runtime error.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, NoReturn, Optional, Sequence, Set, Tuple

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import check_spec_drift  # noqa: E402
import run_tlc  # noqa: E402
import statechart  # noqa: E402

KIT_ROOT = _TOOLS_DIR.parent.parent

VENDOR_FILES: Tuple[str, ...] = (
    "check_spec_drift.py",
    "kit.py",
    "run_tlc.py",
    "statechart.py",
    "tla2tools.lock.json",
)

VENDOR_NOTICE_FILES: Tuple[str, ...] = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
)

EXPECTED_VENDOR_MANIFEST_FILES: Tuple[str, ...] = tuple(
    sorted((*VENDOR_FILES, *VENDOR_NOTICE_FILES))
)

SKILL_LAYERS: Dict[str, Tuple[str, ...]] = {
    "tla": (
        "state-machine-audit",
        "statechart",
        "create-formal-verification-skill",
        "maintain-formal-verification-skill",
    ),
    "pbt": ("property-based-testing",),
    "verify": (
        "create-verification-skill",
        "maintain-verification-skill",
    ),
    "guardrails": (
        "correct",
        "blast-radius",
        "hardening-blitz",
    ),
}

NO_SKILLS_NOTE = "Skill bundles: none installed in this repo"

SKILL_HOST_FOLDERS: Tuple[str, ...] = (".agents", ".claude", ".cursor")

ALL_LAYERS: Tuple[str, ...] = ("tla", "pbt", "verify", "guardrails")

SKILL_NAMES: Tuple[str, ...] = (
    "state-machine-audit",
    "statechart",
    "create-formal-verification-skill",
    "maintain-formal-verification-skill",
    "property-based-testing",
    "create-verification-skill",
    "maintain-verification-skill",
    "correct",
    "blast-radius",
    "hardening-blitz",
)

SKILL_SYNC_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("tools/tla/run_tlc.py", "skills/state-machine-audit/scripts/run_tlc.py"),
    (
        "tools/tla/check_spec_drift.py",
        "skills/state-machine-audit/scripts/check_spec_drift.py",
    ),
    (
        "tools/tla/tla2tools.lock.json",
        "skills/state-machine-audit/scripts/tla2tools.lock.json",
    ),
    ("tools/tla/statechart.py", "skills/statechart/scripts/statechart.py"),
    ("tools/tla/run_tlc.py", "skills/statechart/scripts/run_tlc.py"),
    (
        "tools/tla/tla2tools.lock.json",
        "skills/statechart/scripts/tla2tools.lock.json",
    ),
)

DEMO_EXAMPLES: Tuple[str, ...] = (
    "atomic-file-lock",
    "service-reload-rollback",
    "redactor-pbt",
)

AGENTS_BEGIN_MARKER = "<!-- agent-proof-kit:begin -->"
AGENTS_END_MARKER = "<!-- agent-proof-kit:end -->"
AGENTS_LAYERS_RE = re.compile(r"<!--\s*agent-proof-kit:layers=([a-z,]+)\s*-->")
LEGACY_AGENTS_BEGIN_MARKER = "<!-- tla-agent-kit:begin -->"
LEGACY_AGENTS_END_MARKER = "<!-- tla-agent-kit:end -->"


def _parse_layers(raw: str) -> Tuple[str, ...]:
    tokens = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not tokens:
        raise ValueError(
            "Empty --with selection; expected 'all' or comma-separated layers from "
            + ", ".join(ALL_LAYERS)
        )
    if "all" in tokens:
        if len(tokens) > 1:
            raise ValueError(
                "Do not combine 'all' with individual layer names in --with."
            )
        return ALL_LAYERS
    unknown = [tok for tok in tokens if tok not in SKILL_LAYERS]
    if unknown:
        raise ValueError(
            "Unknown layer(s) in --with: "
            + ", ".join(unknown)
            + ". Valid layers: all, "
            + ", ".join(ALL_LAYERS)
        )
    selected = tuple(layer for layer in ALL_LAYERS if layer in tokens)
    return selected


def _skills_for_layers(layers: Sequence[str]) -> Tuple[str, ...]:
    ordered: List[str] = []
    for layer in ALL_LAYERS:
        if layer in layers:
            for name in SKILL_LAYERS[layer]:
                if name not in ordered:
                    ordered.append(name)
    return tuple(ordered)


def _render_agents_guidance_block(
    layers: Sequence[str],
    installed_skills: Optional[Sequence[str]] = None,
) -> str:
    ordered_layers = tuple(layer for layer in ALL_LAYERS if layer in layers)
    skills = (
        _skills_for_layers(ordered_layers)
        if installed_skills is None
        else tuple(name for name in SKILL_NAMES if name in set(installed_skills))
    )
    lines: List[str] = [
        AGENTS_BEGIN_MARKER,
        f"<!-- agent-proof-kit:layers={','.join(ordered_layers)} -->",
        "## Verification Standards (agent-proof-kit)",
        "",
        "Route verification work by failure mode and prove every new check fails",
        "on a real bug or 1-line mutant before merging:",
        "",
    ]
    if "tla" in ordered_layers:
        lines.extend(
            [
                "- **State, concurrency, locks, retries, or signal lifecycles (TLA+):**",
                "  use `state-machine-audit` and `tools/tla/kit.py`.",
                "  - Verify before opening or merging covered code:",
                "    `python3 -I tools/tla/kit.py verify --format text`",
                "  - Refresh `tla.lock.json` after intentional model/action/invariant edits:",
                "    `python3 -I tools/tla/kit.py lock`",
                "  - Compile a Mermaid statechart:",
                "    `python3 -I tools/tla/kit.py statechart path/to/Spec.tla --out /tmp/spec-chart`",
                "  - Omit `@sync-commit:` in in-repo `.tla` specs and use repo-relative",
                "    `file:line` anchors (for example `\\* src/lock.py:42`) so squash-merges stay green.",
            ]
        )
    if "pbt" in ordered_layers:
        lines.extend(
            [
                "- **Parsers, serializers, redactors, validators, merge logic, or policy evaluators (PBT):**",
                "  use `property-based-testing` (`Hypothesis`, `fast-check`, or Go `testing.F`),",
                "  pin shrunk counterexamples permanently, and prove each property kills a 1-line mutant.",
            ]
        )
    if "verify" in ordered_layers:
        lines.extend(
            [
                "- **User-facing CLI, API, daemon, or UI behavior (Empirical):**",
                "  use `create-verification-skill` / `maintain-verification-skill` to keep a",
                "  project-local `.agents/skills/verify-<app>/` feature map with real-code proof artifacts.",
            ]
        )
    if "guardrails" in ordered_layers:
        lines.extend(
            [
                "- **Repeated mistakes (2+ occurrences), risky diffs, and hardening waves (Guardrails):**",
                "  run `correct` to enforce at the highest layer (architecture -> types -> lint/CI -> test -> docs),",
                "  `blast-radius` to prove the core safety assumption by running real code,",
                "  and `hardening-blitz` for multi-role hardening waves with worktree and deploy-wave caps.",
            ]
        )
    if skills:
        lines.append(
            "- Installed skills (`"
            + ", ".join(ordered_layers)
            + "`): "
            + ", ".join(f"`{name}`" for name in skills)
            + "."
        )
    else:
        lines.append(
            f"- {NO_SKILLS_NOTE} (invoke global skills or re-run `init` without `--no-skills`)."
        )
    lines.append(AGENTS_END_MARKER)
    return "\n".join(lines) + "\n"


def _enclosing_git_top(folder: Path) -> Optional[str]:
    """Return the top folder of the Git repository around folder, or None."""
    try:
        rc, out, _ = check_spec_drift._run_git(folder, ["rev-parse", "--show-toplevel"])
    except RuntimeError:
        return None
    return out.rstrip("\n") or None if rc == 0 else None


def _agents_text(target_repo: Path) -> str:
    path = target_repo / "AGENTS.md"
    return path.read_text("utf-8", errors="replace") if path.is_file() else ""


def _existing_skill_roots(target_repo: Path) -> List[Path]:
    """List the skill folders that already hold a kit skill."""
    return [
        root
        for root in (target_repo / name / "skills" for name in SKILL_HOST_FOLDERS)
        if any((root / name / "SKILL.md").is_file() for name in SKILL_NAMES)
    ]


def _detect_existing_layers_and_skills(
    target_repo: Path,
) -> Tuple[Set[str], Set[str]]:
    """Inspect target_repo for previously installed agent-proof-kit layers and skills."""
    found_layers: Set[str] = set()
    found_skills: Set[str] = set()

    if (target_repo / "tools" / "tla" / ".vendor-manifest.json").is_file() or (
        target_repo / "tools" / "tla" / "kit.py"
    ).is_file():
        found_layers.add("tla")

    for skill_root in _existing_skill_roots(target_repo):
        for layer, layer_skills in SKILL_LAYERS.items():
            for skill_name in layer_skills:
                if (skill_root / skill_name / "SKILL.md").is_file():
                    found_layers.add(layer)
                    found_skills.add(skill_name)

    text = _agents_text(target_repo)
    m_layers = AGENTS_LAYERS_RE.search(text)
    if m_layers:
        for tok in m_layers.group(1).split(","):
            tok_clean = tok.strip().lower()
            if tok_clean in SKILL_LAYERS:
                found_layers.add(tok_clean)
    elif LEGACY_AGENTS_BEGIN_MARKER in text:
        found_layers.add("tla")

    return found_layers, found_skills


AGENTS_GUIDANCE_BLOCK = _render_agents_guidance_block(ALL_LAYERS)

_CFG_KEYWORDS = frozenset(
    "INIT NEXT SPECIFICATION INVARIANT INVARIANTS PROPERTY PROPERTIES CONSTANT CONSTANTS "
    "CONSTRAINT CONSTRAINTS ACTION_CONSTRAINT ACTION_CONSTRAINTS SYMMETRY VIEW ALIAS "
    "CHECK_DEADLOCK POSTCONDITION POSTCONDITIONS".split()
)


class KitArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that normalizes CLI usage errors to exit code 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def _cfg_tokens(cfg_path: Path) -> Iterator[str]:
    text = cfg_path.read_text(encoding="utf-8", errors="replace")
    return (token.group() for token in run_tlc.cfg_tokens(text))


def parse_cfg_invariants(cfg_path: Path) -> List[str]:
    """Extract sorted unique invariant names from INVARIANT/INVARIANTS sections."""
    found: Set[str] = set()
    section = ""
    for token in _cfg_tokens(cfg_path):
        if token in _CFG_KEYWORDS:
            section = token
        elif section.startswith("INVARIANT"):
            found.add(token)
    return sorted(found)


def normalized_cfg(cfg_path: Path) -> str:
    """The .cfg as TLC reads it: every token in order, without comments or layout."""
    return " ".join(_cfg_tokens(cfg_path))


def _atomic_write_text(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        mode = stat.S_IMODE(dest.stat().st_mode)
    else:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp_path), mode)
        os.replace(str(tmp_path), str(dest))
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass


def _probe_git() -> Tuple[bool, Optional[str]]:
    try:
        proc = subprocess.run(
            ["git", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or f"exit code {proc.returncode}"
    return True, proc.stdout.strip()


def cmd_doctor(args: argparse.Namespace) -> int:
    py_ver = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )
    py_ok = sys.version_info >= (3, 9)
    git_ok, git_info = _probe_git()

    lock_ok = True
    lock_detail: Dict[str, Any] = {}
    lock_err: Optional[str] = None
    try:
        ver, url, sha = run_tlc.resolve_locked_release(version=args.tla_version)
        lock_detail = {
            "version": ver,
            "url": url,
            "sha256": sha,
            "cache_path": str(run_tlc.default_cache_jar_path(ver)),
        }
    except (RuntimeError, ValueError) as exc:
        lock_ok = False
        lock_err = str(exc)

    backend = run_tlc.check_backend(
        tla_version=args.tla_version,
        strict=True,
        fetch_jar=args.fetch,
    )
    backend_ok = backend.get("status") == "available" and bool(
        backend.get("jar_verified")
    )
    # The backend check stops at its first problem and then says nothing about the other tool.
    java_version: Optional[str] = backend.get("java_version")
    java_err: Optional[str] = None
    if not java_version:
        _, java_version, java_err = run_tlc.find_working_java(
            dict(os.environ), Path.home()
        )
    java_ok = bool(java_version)

    all_ok = py_ok and git_ok and lock_ok and backend_ok
    payload: Dict[str, Any] = {
        "status": "ok" if all_ok else "error",
        "python": {"ok": py_ok, "version": py_ver, "executable": sys.executable},
        "git": {"ok": git_ok, "detail": git_info},
        "lockfile": {
            "ok": lock_ok,
            "path": str(run_tlc.LOCKFILE_PATH),
            "error": lock_err,
            **lock_detail,
        },
        "java": {"ok": java_ok, "version": java_version, "error": java_err},
        "tlc": backend,
    }
    if not backend_ok and not args.fetch:
        payload["hint"] = (
            "Run 'python3 -I tools/tla/kit.py fetch-tlc' or "
            "'python3 -I tools/tla/kit.py doctor --fetch' to download "
            "and verify the pinned tla2tools.jar."
        )

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"doctor: {'OK' if all_ok else 'FAIL'}")
        print(f"  [{'OK' if py_ok else 'FAIL'}] python: {py_ver} ({sys.executable})")
        print(f"  [{'OK' if git_ok else 'FAIL'}] git: {git_info}")
        if lock_ok:
            print(
                f"  [OK] lockfile: v{lock_detail['version']} "
                f"(sha256={lock_detail['sha256'][:12]}...)"
            )
        else:
            print(f"  [FAIL] lockfile: {lock_err}")
        print(f"  [{'OK' if java_ok else 'FAIL'}] java: {java_version or java_err}")
        jar_info = (
            f"{backend.get('jar_path') or 'not found'} "
            f"(verified={bool(backend.get('jar_verified'))})"
        )
        if not java_ok:
            jar_info = "not checked, because java does not work"
        print(f"  [{'OK' if backend_ok else 'FAIL'}] tla2tools.jar: {jar_info}")
        if backend.get("error_summary") and not backend_ok:
            print(f"  detail: {backend['error_summary']}")
        if payload.get("hint"):
            print(f"  hint: {payload['hint']}")
    return 0 if all_ok else 1


def cmd_fetch_tlc(args: argparse.Namespace) -> int:
    try:
        info = run_tlc.fetch_tlc_jar(
            version=args.tla_version,
            force=args.force,
        )
    except (RuntimeError, ValueError) as exc:
        err_payload = {"status": "error", "error": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(
            f"[{info['status']}] tla2tools.jar v{info['version']} -> "
            f"{info['path']} (sha256={info['sha256']})"
        )
    return 0


def _resolve_under_dir(base_dir: Path, rel_path: str) -> Path:
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / rel_path).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise RuntimeError(
            f"Edit path escapes example directory: {rel_path!r}"
        ) from exc
    if not candidate.is_file():
        raise RuntimeError(f"Edit target file not found: {rel_path!r}")
    return candidate


def _apply_exact_edits(base_dir: Path, edits: Sequence[Dict[str, Any]]) -> None:
    """Apply find/replace edits, asserting each find string matches exactly once."""
    for idx, edit in enumerate(edits):
        if not isinstance(edit, dict):
            raise RuntimeError(f"Mutation edit #{idx} must be a JSON object.")
        rel_file = edit.get("file")
        find_str = edit.get("find")
        replace_str = edit.get("replace")
        if (
            not isinstance(rel_file, str)
            or not isinstance(find_str, str)
            or not isinstance(replace_str, str)
        ):
            raise RuntimeError(
                f"Mutation edit #{idx} must define string 'file', 'find', and 'replace'."
            )
        target = _resolve_under_dir(base_dir, rel_file)
        text = target.read_text(encoding="utf-8")
        count = text.count(find_str)
        if count != 1:
            preview = find_str[:80].replace("\n", "\\n")
            raise RuntimeError(
                f"Mutation edit #{idx} on {rel_file!r} expected exactly 1 match "
                f"for {preview!r}, found {count}."
            )
        updated = text.replace(find_str, replace_str, 1)
        target.write_text(updated, encoding="utf-8")


def _normalize_test_cmd(raw_cmd: Any) -> List[str]:
    if isinstance(raw_cmd, str):
        tokens = shlex.split(raw_cmd)
    elif isinstance(raw_cmd, list) and all(isinstance(t, str) for t in raw_cmd):
        tokens = list(raw_cmd)
    else:
        raise RuntimeError(
            "mutations.json 'test_cmd' must be a list of strings or string."
        )
    if not tokens:
        raise RuntimeError("mutations.json 'test_cmd' must not be empty.")
    if tokens[0] in ("python", "python3"):
        tokens[0] = sys.executable
    return tokens


def _run_test_cmd(cmd: Sequence[str], cwd: Path, timeout: int = 120) -> Dict[str, Any]:
    # _parse_test_results reads plain text, and Python 3.14 colors unittest output.
    env = {k: v for k, v in os.environ.items() if k not in COLOR_VARIABLES}
    env["NO_COLOR"] = "1"
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "returncode": None,
            "stdout": "",
            "stderr": str(exc),
            "error": str(exc),
        }
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "error": None,
    }


COLOR_VARIABLES = ("FORCE_COLOR", "PYTHON_COLORS", "CLICOLOR_FORCE")
_UNITTEST_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\b", re.MULTILINE)
_UNITTEST_VERBOSE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)\s+\([^)]+\)(?:\n[^\n]+)?\s+\.\.\.\s+(ok|FAIL|ERROR|skipped\b.*)$",
    re.MULTILINE,
)
_UNITTEST_DETAIL_RE = re.compile(
    r"^(FAIL|ERROR):\s+([A-Za-z_][A-Za-z0-9_]*)\s+\(", re.MULTILINE
)
_UNITTEST_FAILED_SUMMARY_RE = re.compile(r"^FAILED\s+\(([^)]+)\)", re.MULTILINE)
_UNITTEST_OK_SUMMARY_RE = re.compile(r"^OK(?:\s+\(([^)]+)\))?$", re.MULTILINE)
_TAP_CASE_RE = re.compile(r"^(ok|not ok)\s+\d+\s+-\s+(.+?)\s*$", re.MULTILINE)
_TAP_STAT_RE = re.compile(
    r"^#\s+(tests|pass|fail|cancelled|skipped)\s+(\d+)\s*$", re.MULTILINE
)
_NODE_FATAL_ERR_RE = re.compile(
    r"\b(SyntaxError|ERR_MODULE_NOT_FOUND|ERR_INVALID_MODULE_SPECIFIER)\b"
)


def _parse_test_results(
    runner: Optional[str], test_res: Dict[str, Any]
) -> Dict[str, Any]:
    """Parse structured test runner output so syntax/import errors never count as assertion failures."""
    combined = "\n".join(
        part
        for part in (
            str(test_res.get("stdout") or ""),
            str(test_res.get("stderr") or ""),
        )
        if part
    )
    executed: Set[str] = set()
    failed: Set[str] = set()
    errored: Set[str] = set()
    ran_count = 0
    failures = 0
    errors = 0
    skipped = 0
    parse_ok = False

    if runner == "unittest":
        m_ran = _UNITTEST_RAN_RE.search(combined)
        if m_ran:
            ran_count = int(m_ran.group(1))
            parse_ok = True
        for m in _UNITTEST_VERBOSE_RE.finditer(combined):
            name, outcome = m.group(1), m.group(2)
            executed.add(name)
            if outcome == "FAIL":
                failed.add(name)
            elif outcome == "ERROR":
                errored.add(name)
        for m in _UNITTEST_DETAIL_RE.finditer(combined):
            kind_tok, name = m.group(1), m.group(2)
            executed.add(name)
            if kind_tok == "FAIL":
                failed.add(name)
            else:
                errored.add(name)
        m_fail = _UNITTEST_FAILED_SUMMARY_RE.search(combined)
        if m_fail:
            parse_ok = True
            for part in m_fail.group(1).split(","):
                key, _, val = part.strip().partition("=")
                if val.strip().isdigit():
                    num = int(val.strip())
                    if key.strip() == "failures":
                        failures = num
                    elif key.strip() == "errors":
                        errors = num
                    elif key.strip() == "skipped":
                        skipped = num
        else:
            m_ok = _UNITTEST_OK_SUMMARY_RE.search(combined)
            if m_ok and m_ok.group(1):
                for part in m_ok.group(1).split(","):
                    key, _, val = part.strip().partition("=")
                    if key.strip() == "skipped" and val.strip().isdigit():
                        skipped = int(val.strip())
        if "SyntaxError" in combined or "IndentationError" in combined:
            errors = max(errors, 1)
    elif runner == "node-test":
        stats: Dict[str, int] = {}
        for m in _TAP_STAT_RE.finditer(combined):
            stats[m.group(1)] = int(m.group(2))
        if "tests" in stats:
            parse_ok = True
            ran_count = stats["tests"]
            failures = stats.get("fail", 0)
            skipped = stats.get("skipped", 0)
            errors = stats.get("cancelled", 0)
        for m in _TAP_CASE_RE.finditer(combined):
            status_tok, name = m.group(1), m.group(2).strip()
            executed.add(name)
            if status_tok == "not ok":
                failed.add(name)
        if _NODE_FATAL_ERR_RE.search(combined):
            errors = max(errors, 1)
    else:
        parse_ok = True

    return {
        "runner": runner,
        "parse_ok": parse_ok,
        "ran_count": ran_count,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "executed_tests": sorted(executed),
        "failed_tests": sorted(failed),
        "errored_tests": sorted(errored),
        "combined": combined.strip(),
    }


def _validate_baseline_test(
    runner: Optional[str],
    test_res: Dict[str, Any],
    required_tests: Sequence[str],
) -> Tuple[bool, List[str], Dict[str, Any]]:
    parsed = _parse_test_results(runner, test_res)
    issues: List[str] = []
    if test_res.get("returncode") != 0:
        issues.append(f"baseline test_cmd exited {test_res.get('returncode')}")
    if runner in ("unittest", "node-test"):
        if not parsed["parse_ok"] or parsed["ran_count"] <= 0:
            issues.append(f"baseline {runner} output did not report > 0 executed tests")
        if parsed["errors"] > 0 or parsed["failures"] > 0:
            issues.append(
                f"baseline {runner} reported failures={parsed['failures']} errors={parsed['errors']}"
            )
        if parsed["skipped"] > 0:
            issues.append(
                f"baseline {runner} unexpectedly skipped {parsed['skipped']} test(s)"
            )
        executed_set = set(parsed["executed_tests"])
        for req in required_tests:
            if req not in executed_set:
                issues.append(
                    f"required baseline test {req!r} was not executed by {runner}"
                )
    return len(issues) == 0, issues, parsed


def _validate_mutant_test(
    runner: Optional[str],
    test_res: Dict[str, Any],
    expected_failed_tests: Sequence[str],
) -> Tuple[List[str], Dict[str, Any]]:
    parsed = _parse_test_results(runner, test_res)
    issues: List[str] = []
    if test_res.get("returncode") == 0:
        issues.append(
            "mutated code unexpectedly passed test_cmd (expected assertion failure)"
        )
        return issues, parsed
    if runner in ("unittest", "node-test"):
        if not parsed["parse_ok"] or parsed["ran_count"] <= 0:
            issues.append(
                f"mutated {runner} run did not produce valid test execution output "
                "(syntax/import/runner error cannot count as CAUGHT)"
            )
        if parsed["errors"] > 0 or parsed["errored_tests"]:
            issues.append(
                f"mutated {runner} run had test error(s) "
                f"(errors={parsed['errors']}, errored={parsed['errored_tests']}); "
                "syntax/import/runtime errors cannot count as CAUGHT"
            )
        if parsed["failures"] <= 0:
            issues.append(
                f"mutated {runner} run reported 0 assertion failures (failures=0)"
            )
        failed_set = set(parsed["failed_tests"])
        for exp in expected_failed_tests:
            if exp not in failed_set:
                issues.append(
                    f"expected failing test {exp!r} did not fail on mutant "
                    f"(observed failed_tests={parsed['failed_tests']})"
                )
    return issues, parsed


def _copy_example_tree(src: Path, dst: Path) -> None:
    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", ".mypy_cache", ".ruff_cache"
        ),
    )


def _run_single_demo(
    example_name: str,
    offline: bool,
    keep_temp: bool,
    tla_version: Optional[str],
    allow_unpinned_jar: bool,
) -> Tuple[Dict[str, Any], int]:
    example_dir = KIT_ROOT / "examples" / example_name
    mutations_path = example_dir / "mutations.json"
    if not example_dir.is_dir() or not mutations_path.is_file():
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"Example or mutations.json not found at {mutations_path}",
            },
            1,
        )

    try:
        manifest = json.loads(mutations_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"Failed to parse {mutations_path}: {exc}",
            },
            1,
        )

    if not isinstance(manifest, dict):
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"{mutations_path} must contain a JSON object.",
            },
            1,
        )

    kind = str(manifest.get("kind") or "tla").strip().lower()
    if kind not in ("tla", "pbt"):
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"{mutations_path} has unsupported 'kind': {kind!r}.",
            },
            1,
        )

    spec_rel = manifest.get("spec")
    cfg_rel = manifest.get("cfg")
    view_rel = manifest.get("view")
    mutations = manifest.get("mutations")
    raw_runner = manifest.get("test_runner")
    test_runner: Optional[str] = (
        str(raw_runner).strip().lower()
        if isinstance(raw_runner, str) and raw_runner.strip()
        else None
    )
    raw_req_baseline = manifest.get("required_baseline_tests") or []
    if not isinstance(raw_req_baseline, list) or not all(
        isinstance(t, str) and t.strip() for t in raw_req_baseline
    ):
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"{mutations_path} 'required_baseline_tests' must be a list of strings.",
            },
            1,
        )
    required_baseline_tests: List[str] = list(raw_req_baseline)
    if kind == "tla" and (
        not isinstance(spec_rel, str) or not isinstance(cfg_rel, str)
    ):
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"{mutations_path} must define string 'spec' and 'cfg'.",
            },
            1,
        )
    if not isinstance(mutations, list) or not mutations:
        return (
            {
                "example": example_name,
                "status": "error",
                "error": f"{mutations_path} must define a non-empty 'mutations' list.",
            },
            1,
        )

    try:
        test_cmd = _normalize_test_cmd(manifest.get("test_cmd"))
    except RuntimeError as exc:
        return {"example": example_name, "status": "error", "error": str(exc)}, 1

    work_root = Path(tempfile.mkdtemp(prefix=f"proof-kit-demo-{example_name}-"))
    fetch_jar = not offline
    exit_code = 0

    try:
        if kind == "pbt":
            orig_dir = work_root / "original"
            _copy_example_tree(example_dir, orig_dir)
            baseline_test = _run_test_cmd(test_cmd, orig_dir)
            baseline_test_ok, baseline_issues, baseline_parsed = (
                _validate_baseline_test(
                    test_runner, baseline_test, required_baseline_tests
                )
            )
            if not baseline_test_ok:
                exit_code = 2

            pbt_mutations: List[Dict[str, Any]] = []
            for idx, mut in enumerate(mutations):
                if not isinstance(mut, dict):
                    raise RuntimeError(f"Mutation #{idx} must be a JSON object.")
                mut_id = str(mut.get("id") or f"mut-{idx + 1}")
                mut_desc = str(mut.get("description") or "")
                code_edits = mut.get("code_edits") or []
                if not isinstance(code_edits, list) or not code_edits:
                    raise RuntimeError(
                        f"PBT mutation {mut_id!r} must define a non-empty 'code_edits' list."
                    )
                raw_expected_failed = mut.get("expected_failed_tests") or []
                if not isinstance(raw_expected_failed, list) or not all(
                    isinstance(t, str) and t.strip() for t in raw_expected_failed
                ):
                    raise RuntimeError(
                        f"PBT mutation {mut_id!r} 'expected_failed_tests' must be a string list."
                    )
                mut_dir = (
                    work_root
                    / f"mutation-{idx + 1}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', mut_id)}"
                )
                _copy_example_tree(example_dir, mut_dir)
                _apply_exact_edits(mut_dir, code_edits)
                mut_test = _run_test_cmd(test_cmd, mut_dir)
                if mut_test["returncode"] is None:
                    raise RuntimeError(
                        f"Test command failed to execute for mutation {mut_id!r}: "
                        f"{mut_test['error']}"
                    )
                pbt_checks, mut_parsed = _validate_mutant_test(
                    test_runner, mut_test, raw_expected_failed
                )
                mut_ok = len(pbt_checks) == 0
                if not mut_ok:
                    exit_code = 2
                pbt_mutations.append(
                    {
                        "id": mut_id,
                        "description": mut_desc,
                        "ok": mut_ok,
                        "test_returncode": mut_test["returncode"],
                        "test_failures": mut_parsed["failures"],
                        "test_errors": mut_parsed["errors"],
                        "failed_tests": mut_parsed["failed_tests"],
                        "output": mut_parsed["combined"],
                        "failures": pbt_checks,
                    }
                )

            pbt_report: Dict[str, Any] = {
                "example": example_name,
                "kind": "pbt",
                "status": "pass" if exit_code == 0 else "failed",
                "baseline": {
                    "test_ok": baseline_test_ok,
                    "test_returncode": baseline_test["returncode"],
                    "ran_count": baseline_parsed["ran_count"],
                    "executed_tests": baseline_parsed["executed_tests"],
                    "failures": baseline_issues,
                },
                "mutations": pbt_mutations,
            }
            if keep_temp:
                pbt_report["temp_dir"] = str(work_root)
            return pbt_report, exit_code

        assert isinstance(spec_rel, str) and isinstance(cfg_rel, str)
        # (a) Original baseline
        orig_dir = work_root / "original"
        _copy_example_tree(example_dir, orig_dir)
        orig_spec = _resolve_under_dir(orig_dir, spec_rel)
        orig_cfg = _resolve_under_dir(orig_dir, cfg_rel)

        baseline_tlc = run_tlc.run_model_check(
            spec=orig_spec,
            config=orig_cfg,
            strict=True,
            tla_version=tla_version,
            fetch_jar=fetch_jar,
            allow_unpinned_jar=allow_unpinned_jar,
        )
        tlc_code = run_tlc.exit_code_for(baseline_tlc)
        if tlc_code == 1:
            return (
                {
                    "example": example_name,
                    "status": "error",
                    "error": baseline_tlc.get("error_summary")
                    or "TLC failed to run on baseline.",
                    "baseline": {"tlc": baseline_tlc},
                    **({"temp_dir": str(work_root)} if keep_temp else {}),
                },
                1,
            )

        baseline_tlc_ok = (
            baseline_tlc.get("status") == "pass"
            and len(baseline_tlc.get("dead_actions") or []) == 0
        )
        baseline_test = _run_test_cmd(test_cmd, orig_dir)
        baseline_test_ok, baseline_test_issues, baseline_test_parsed = (
            _validate_baseline_test(test_runner, baseline_test, required_baseline_tests)
        )

        if not baseline_tlc_ok or not baseline_test_ok:
            exit_code = 2

        mutation_reports: List[Dict[str, Any]] = []
        for idx, mut in enumerate(mutations):
            if not isinstance(mut, dict):
                raise RuntimeError(f"Mutation #{idx} must be a JSON object.")
            mut_id = str(mut.get("id") or f"mut-{idx + 1}")
            mut_desc = str(mut.get("description") or "")
            expected_status = str(mut.get("expected_status") or "violation")
            expected_inv_raw = mut.get("expected_invariant")
            expected_inv = (
                str(expected_inv_raw).strip()
                if isinstance(expected_inv_raw, str) and expected_inv_raw.strip()
                else None
            )
            spec_edits = mut.get("spec_edits") or []
            code_edits = mut.get("code_edits") or []
            if not isinstance(spec_edits, list) or not isinstance(code_edits, list):
                raise RuntimeError(
                    f"Mutation {mut_id!r} spec_edits and code_edits must be lists."
                )

            mut_dir = (
                work_root
                / f"mutation-{idx + 1}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', mut_id)}"
            )
            _copy_example_tree(example_dir, mut_dir)

            _apply_exact_edits(mut_dir, spec_edits)
            mut_spec = _resolve_under_dir(mut_dir, spec_rel)
            mut_cfg = _resolve_under_dir(mut_dir, cfg_rel)
            mut_view: Dict[str, Any] = {}
            if isinstance(view_rel, str) and view_rel.strip():
                mut_view = statechart.load_view(_resolve_under_dir(mut_dir, view_rel))

            mut_tlc = run_tlc.run_model_check(
                spec=mut_spec,
                config=mut_cfg,
                workers="1",
                coverage=True,
                verify_jar=not allow_unpinned_jar,
                tla_version=tla_version,
                fetch_jar=fetch_jar,
                allow_unpinned_jar=allow_unpinned_jar,
            )
            if run_tlc.exit_code_for(mut_tlc) == 1:
                raise RuntimeError(
                    f"TLC operational error on mutation {mut_id!r}: "
                    f"{mut_tlc.get('error_summary') or mut_tlc.get('status')}"
                )

            chart_dir = mut_dir / "_statechart_out"
            chart_summary = statechart.compile_statechart(
                spec=mut_spec,
                config=mut_cfg,
                out_dir=chart_dir,
                view=mut_view,
                tla_version=tla_version,
                fetch_jar=fetch_jar,
                allow_unpinned_jar=allow_unpinned_jar,
            )
            chart_mmd_path = chart_dir / "chart.mmd"
            chart_mmd = (
                chart_mmd_path.read_text(encoding="utf-8")
                if chart_mmd_path.is_file()
                else None
            )

            _apply_exact_edits(mut_dir, code_edits)
            mut_test = _run_test_cmd(test_cmd, mut_dir)

            violated_rules = [
                str(f.get("rule"))
                for f in (chart_summary.get("findings") or [])
                if f.get("rule")
            ]
            tlc_violated = mut_tlc.get("violated_invariant")
            if isinstance(tlc_violated, str) and tlc_violated not in violated_rules:
                violated_rules.append(tlc_violated)

            checks: List[str] = []
            if mut_tlc.get("status") != expected_status:
                checks.append(
                    f"expected TLC status {expected_status!r}, got {mut_tlc.get('status')!r}"
                )
            if expected_inv is not None:
                if tlc_violated != expected_inv and expected_inv not in violated_rules:
                    checks.append(
                        f"expected violated invariant {expected_inv!r}, "
                        f"got TLC={tlc_violated!r} chart={violated_rules!r}"
                    )
                elif expected_inv not in violated_rules:
                    checks.append(
                        f"statechart did not record violated invariant {expected_inv!r}"
                    )
            if not chart_summary.get("chart_written"):
                checks.append("statechart did not emit chart.mmd for broken model")
            raw_expected_failed = mut.get("expected_failed_tests") or []
            if not isinstance(raw_expected_failed, list) or not all(
                isinstance(t, str) and t.strip() for t in raw_expected_failed
            ):
                raise RuntimeError(
                    f"Mutation {mut_id!r} 'expected_failed_tests' must be a string list."
                )
            if mut_test["returncode"] is None:
                raise RuntimeError(
                    f"Test command failed to execute for mutation {mut_id!r}: "
                    f"{mut_test['error']}"
                )
            test_mut_issues, mut_test_parsed = _validate_mutant_test(
                test_runner, mut_test, raw_expected_failed
            )
            checks.extend(test_mut_issues)

            mut_ok = len(checks) == 0
            if not mut_ok:
                exit_code = 2

            mutation_reports.append(
                {
                    "id": mut_id,
                    "description": mut_desc,
                    "ok": mut_ok,
                    "expected_status": expected_status,
                    "expected_invariant": expected_inv,
                    "actual_status": mut_tlc.get("status"),
                    "violated_invariant": tlc_violated,
                    "violated_rules": violated_rules,
                    "counterexample": mut_tlc.get("counterexample") or [],
                    "chart_written": bool(chart_summary.get("chart_written")),
                    "chart_mode": chart_summary.get("chart_mode"),
                    "mermaid": chart_mmd,
                    "test_returncode": mut_test["returncode"],
                    "test_failures": mut_test_parsed["failures"],
                    "test_errors": mut_test_parsed["errors"],
                    "failed_tests": mut_test_parsed["failed_tests"],
                    "failures": checks,
                }
            )

        report: Dict[str, Any] = {
            "example": example_name,
            "kind": "tla",
            "status": "pass" if exit_code == 0 else "failed",
            "baseline": {
                "tlc_ok": baseline_tlc_ok,
                "states_generated": baseline_tlc.get("states_generated"),
                "distinct_states": baseline_tlc.get("distinct_states"),
                "depth": baseline_tlc.get("depth"),
                "actions_count": len(baseline_tlc.get("actions") or []),
                "dead_actions": baseline_tlc.get("dead_actions") or [],
                "test_ok": baseline_test_ok,
                "test_returncode": baseline_test["returncode"],
                "ran_count": baseline_test_parsed["ran_count"],
                "test_failures": baseline_test_issues,
            },
            "mutations": mutation_reports,
        }
        if keep_temp:
            report["temp_dir"] = str(work_root)
        return report, exit_code
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        err_report: Dict[str, Any] = {
            "example": example_name,
            "status": "error",
            "error": str(exc),
        }
        if keep_temp:
            err_report["temp_dir"] = str(work_root)
        return err_report, 1
    finally:
        if not keep_temp:
            shutil.rmtree(work_root, ignore_errors=True)


def cmd_demo(args: argparse.Namespace) -> int:
    selected = list(DEMO_EXAMPLES) if args.example == "all" else [str(args.example)]
    reports: List[Dict[str, Any]] = []
    overall_code = 0

    for name in selected:
        rep, code = _run_single_demo(
            example_name=name,
            offline=args.offline,
            keep_temp=args.keep_temp,
            tla_version=args.tla_version,
            allow_unpinned_jar=args.allow_unpinned_jar,
        )
        reports.append(rep)
        if code == 1:
            overall_code = 1
        elif code == 2 and overall_code == 0:
            overall_code = 2

    payload = {
        "status": "pass"
        if overall_code == 0
        else ("failed" if overall_code == 2 else "error"),
        "examples": reports,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return overall_code

    for rep in reports:
        print(f"=== Demo: {rep['example']} [{rep['status'].upper()}] ===")
        if rep.get("error"):
            print(f"  error: {rep['error']}")
            if rep.get("temp_dir"):
                print(f"  temp_dir: {rep['temp_dir']}")
            continue
        base = rep["baseline"]
        if rep.get("kind") == "pbt":
            print(
                f"  [baseline] PBT={'PASS' if base['test_ok'] else 'FAIL'} "
                f"(rc={base['test_returncode']})"
            )
            for mut in rep.get("mutations") or []:
                tag = "CAUGHT" if mut["ok"] else "FAILED"
                print(
                    f"  [mutation:{mut['id']}] {tag} - {mut['description']} "
                    f"(test_rc={mut['test_returncode']})"
                )
                for fail in mut.get("failures") or []:
                    print(f"    failure: {fail}")
                if args.broken and mut.get("output"):
                    print("  --- Property test failure & shrunk counterexample ---")
                    for line in str(mut["output"]).splitlines():
                        stripped = line.strip()
                        if any(
                            stripped.startswith(prefix)
                            for prefix in (
                                "FAIL:",
                                "AssertionError:",
                                "Shrunk counterexample:",
                                "Output:",
                                "Violation:",
                            )
                        ):
                            print(f"    {stripped}")
        else:
            print(
                f"  [baseline] TLC={'PASS' if base['tlc_ok'] else 'FAIL'} "
                f"(states={base['states_generated']}, distinct={base['distinct_states']}, "
                f"depth={base['depth']}, actions={base['actions_count']}, "
                f"dead={len(base['dead_actions'])}) | "
                f"tests={'PASS' if base['test_ok'] else 'FAIL'} "
                f"(rc={base['test_returncode']})"
            )
            for mut in rep.get("mutations") or []:
                tag = "CAUGHT" if mut["ok"] else "FAILED"
                print(
                    f"  [mutation:{mut['id']}] {tag} - {mut['description']} "
                    f"(tlc={mut['actual_status']}, invariant={mut['violated_invariant']}, "
                    f"test_rc={mut['test_returncode']})"
                )
                for fail in mut.get("failures") or []:
                    print(f"    failure: {fail}")
                if args.broken:
                    trace = mut.get("counterexample") or []
                    if trace:
                        print("  --- Counterexample trace ---")
                        for state_block in trace:
                            for line in state_block.splitlines():
                                print(f"    {line}")
                            print("")
                    mermaid = mut.get("mermaid")
                    if mermaid:
                        print("  --- Mermaid stateDiagram-v2 ---")
                        print(mermaid.rstrip())
        if rep.get("temp_dir"):
            print(f"  temp_dir: {rep['temp_dir']}")
    print(f"demo summary: {payload['status']} ({len(reports)} example(s))")
    return overall_code


def _resolve_skill_targets(
    host: str,
    user_level: bool,
    project_dir: Optional[Path],
) -> List[Path]:
    if user_level:
        home = Path.home()
        mapping: Dict[str, List[Path]] = {
            "default": [home / ".agents" / "skills", home / ".claude" / "skills"],
            "codex": [home / ".agents" / "skills"],
            "antigravity": [home / ".gemini" / "config" / "skills"],
            "claude": [home / ".claude" / "skills"],
            "cursor": [home / ".cursor" / "skills"],
            "all": [
                home / ".agents" / "skills",
                home / ".claude" / "skills",
                home / ".gemini" / "config" / "skills",
                home / ".cursor" / "skills",
            ],
        }
        return mapping[host]

    base = (project_dir if project_dir is not None else Path.cwd()).resolve()
    proj_mapping: Dict[str, List[Path]] = {
        "default": [base / ".agents" / "skills", base / ".claude" / "skills"],
        "codex": [base / ".agents" / "skills"],
        "antigravity": [base / ".agents" / "skills"],
        "claude": [base / ".claude" / "skills"],
        "cursor": [base / ".cursor" / "skills"],
        "all": [
            base / ".agents" / "skills",
            base / ".claude" / "skills",
            base / ".cursor" / "skills",
        ],
    }
    return proj_mapping[host]


def _not_a_directory(directories: Sequence[Path]) -> List[str]:
    """Report what stops these directories from being created: a file or a broken link."""
    blockers: List[str] = []
    for directory in directories:
        for path in (directory, *directory.parents):
            if path.is_dir():
                break
            if path.exists() or path.is_symlink():
                blockers.append(f"Not a directory: {path}")
                break
    return blockers


def _install_skills_impl(
    target_roots: Sequence[Path],
    symlink: bool,
    force: bool,
    skill_names: Sequence[str] = SKILL_NAMES,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """Validate and install selected kit skills into target_roots.

    Returns (installed_entries, conflicts_or_errors).
    """
    source_skills: Dict[str, Path] = {}
    for name in skill_names:
        src = KIT_ROOT / "skills" / name
        if not src.is_dir():
            return [], [f"Source skill directory not found: {src}"]
        source_skills[name] = src.resolve()

    blockers = _not_a_directory(target_roots)
    if blockers:
        return [], blockers

    plan: List[Tuple[str, Path, Path]] = []
    conflicts: List[str] = []
    for root in target_roots:
        for name in skill_names:
            src = source_skills[name]
            dst = root / name
            if dst.exists() or dst.is_symlink():
                if not force:
                    conflicts.append(str(dst))
                elif not dst.is_symlink() and dst.resolve() == src:
                    return [], [
                        f"Refusing to overwrite source skill directory in place: {dst}"
                    ]
            plan.append((name, src, dst))

    if conflicts:
        return [], [
            "Destination skill path(s) already exist (pass --force to overwrite): "
            + ", ".join(conflicts)
        ]

    installed: List[Dict[str, str]] = []
    for name, src, dst in plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
        if symlink:
            os.symlink(str(src), str(dst))
            mode = "symlink"
        else:
            shutil.copytree(src, dst)
            mode = "copy"
        installed.append({"skill": name, "dest": str(dst), "mode": mode})
    return installed, []


def cmd_install_skills(args: argparse.Namespace) -> int:
    try:
        layers = _parse_layers(getattr(args, "with_layers", "all"))
    except ValueError as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    selected_skills = _skills_for_layers(layers)

    if not args.user and args.project is not None and not args.project.is_dir():
        msg = f"Project directory not found: {args.project}"
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    targets = _resolve_skill_targets(
        host=args.host,
        user_level=args.user,
        project_dir=args.project,
    )
    installed, errors = _install_skills_impl(
        target_roots=targets,
        symlink=args.symlink,
        force=args.force,
        skill_names=selected_skills,
    )
    if errors:
        if args.json:
            print(json.dumps({"status": "error", "errors": errors}, indent=2))
        else:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
        return 1

    payload = {
        "status": "ok",
        "scope": "user" if args.user else "project",
        "host": args.host,
        "layers": list(layers),
        "installed": installed,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Installed {len(installed)} skill target(s) "
            f"(host={args.host}, layers={','.join(layers)}):"
        )
        for item in installed:
            print(f"  [{item['mode']}] {item['skill']} -> {item['dest']}")
    return 0


def _plan_agents_md_update(
    agents_path: Path,
    layers: Sequence[str] = ALL_LAYERS,
    installed_skills: Optional[Sequence[str]] = None,
) -> Tuple[str, str]:
    """Compute new AGENTS.md content and action ('create'|'append'|'update'|'unchanged')."""
    block = _render_agents_guidance_block(layers, installed_skills=installed_skills)
    if not agents_path.exists():
        return block, "create"
    try:
        existing = agents_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Cannot read {agents_path}: {exc}") from exc
    newline = "\r\n" if "\r\n" in existing else "\n"
    block = block.replace("\n", newline)

    marker_pairs = (
        (AGENTS_BEGIN_MARKER, AGENTS_END_MARKER),
        (LEGACY_AGENTS_BEGIN_MARKER, LEGACY_AGENTS_END_MARKER),
    )
    for begin_m, end_m in marker_pairs:
        has_begin = begin_m in existing
        has_end = end_m in existing
        if has_begin != has_end:
            raise RuntimeError(
                f"{agents_path} has an unmatched {begin_m} / {end_m} marker pair."
            )
        if has_begin and has_end:
            start_idx = existing.index(begin_m)
            end_idx = existing.index(end_m) + len(end_m)
            if end_idx < start_idx:
                raise RuntimeError(f"{agents_path} has {end_m} before {begin_m}.")
            replacement = block.rstrip("\r\n")
            updated = existing[:start_idx] + replacement + existing[end_idx:]
            if not updated.endswith("\n"):
                updated += newline
            action = "unchanged" if updated == existing else "update"
            return updated, action

    if not existing:
        sep = ""
    elif existing.endswith("\n"):
        sep = newline
    else:
        sep = newline * 2
    return existing + sep + block, "append"


def cmd_init(args: argparse.Namespace) -> int:
    with_layers: Optional[str] = args.with_layers
    try:
        layers = _parse_layers("all" if with_layers is None else with_layers)
    except ValueError as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    target_repo = args.target_repo.resolve()
    if not target_repo.is_dir():
        msg = f"Target repository directory not found: {args.target_repo}"
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    # An upgrade (--force) without a choice refreshes what is installed, no more.
    # init writes the AGENTS.md block last: without one, an earlier run did not finish.
    existing_layers, existing_skills = _detect_existing_layers_and_skills(target_repo)
    block = _agents_text(target_repo)
    finished = AGENTS_BEGIN_MARKER in block or LEGACY_AGENTS_BEGIN_MARKER in block
    upgrade = args.force and not args.replace and finished and bool(existing_layers)
    no_skills: bool = args.no_skills
    no_workflow: bool = args.no_workflow
    if upgrade and with_layers is None:
        layers = tuple(layer for layer in ALL_LAYERS if layer in existing_layers)
        no_skills = no_skills or (
            args.host is None and not existing_skills and NO_SKILLS_NOTE in block
        )
        workflow = target_repo / ".github" / "workflows" / "tla.yml"
        no_workflow = no_workflow or not (workflow.exists() or workflow.is_symlink())
    include_tla = "tla" in layers
    selected_skills = _skills_for_layers(layers)

    git_top = _enclosing_git_top(target_repo)
    if (
        include_tla
        and git_top is not None
        and not os.path.samefile(git_top, target_repo)
    ):
        msg = (
            f"{target_repo} is inside the Git repository {git_top}. The tla layer "
            f"works from the top folder only. Run init on {git_top}, or leave the "
            "layer out with '--with pbt,verify,guardrails'."
        )
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    # Validate kit sources exist.
    missing_sources: List[str] = []
    if include_tla:
        for fname in VENDOR_FILES:
            if not (_TOOLS_DIR / fname).is_file():
                missing_sources.append(str(_TOOLS_DIR / fname))
        for fname in VENDOR_NOTICE_FILES:
            if not (KIT_ROOT / fname).is_file():
                missing_sources.append(str(KIT_ROOT / fname))
    workflow_src = KIT_ROOT / "templates" / "workflows" / "tla.yml"
    if include_tla and not no_workflow and not workflow_src.is_file():
        missing_sources.append(str(workflow_src))
    if not no_skills:
        for name in selected_skills:
            if not (KIT_ROOT / "skills" / name).is_dir():
                missing_sources.append(str(KIT_ROOT / "skills" / name))
    if missing_sources:
        msg = "Missing kit source asset(s): " + ", ".join(missing_sources)
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    # Pre-flight overwrite checks before touching target_repo.
    conflicts: List[str] = []
    dest_tla_dir = target_repo / "tools" / "tla"
    if include_tla:
        for fname in (*VENDOR_FILES, *VENDOR_NOTICE_FILES, ".vendor-manifest.json"):
            dest = dest_tla_dir / fname
            if dest.exists() or dest.is_symlink():
                if not args.force:
                    conflicts.append(str(dest))
                elif (
                    fname in VENDOR_FILES
                    and dest.resolve() == (_TOOLS_DIR / fname).resolve()
                ):
                    msg = f"Refusing to init kit onto itself: {target_repo}"
                    if args.json:
                        print(json.dumps({"status": "error", "error": msg}, indent=2))
                    else:
                        print(f"error: {msg}", file=sys.stderr)
                    return 1

    workflow_dst = target_repo / ".github" / "workflows" / "tla.yml"
    if (
        include_tla
        and not no_workflow
        and (workflow_dst.exists() or workflow_dst.is_symlink())
    ):
        if not args.force:
            conflicts.append(str(workflow_dst))

    target_dirs: List[Path] = []
    if include_tla:
        target_dirs.append(dest_tla_dir)
        if not no_workflow:
            target_dirs.append(workflow_dst.parent)

    skill_roots: List[Path] = []
    if not no_skills:
        if upgrade and args.host is None and existing_skills:
            skill_roots = _existing_skill_roots(target_repo)
        else:
            skill_roots = _resolve_skill_targets(
                host=args.host or "default", user_level=False, project_dir=target_repo
            )
        for root in skill_roots:
            for name in selected_skills:
                dst = root / name
                if (dst.exists() or dst.is_symlink()) and not args.force:
                    conflicts.append(str(dst))

    agents_link = target_repo / "AGENTS.md"
    # Write through a link such as AGENTS.md -> CLAUDE.md instead of replacing it.
    agents_path = agents_link.resolve()
    replace_layers = bool(getattr(args, "replace", False))
    if replace_layers:
        effective_layers = tuple(layers)
        effective_skills: Tuple[str, ...] = () if no_skills else tuple(selected_skills)
    else:
        merged_layer_set = set(layers) | existing_layers
        effective_layers = tuple(
            layer for layer in ALL_LAYERS if layer in merged_layer_set
        )
        merged_skill_set = set(existing_skills)
        if not no_skills:
            merged_skill_set |= set(selected_skills)
        effective_skills = tuple(s for s in SKILL_NAMES if s in merged_skill_set)

    try:
        blockers = _not_a_directory([*target_dirs, *skill_roots])
        if blockers:
            raise RuntimeError("; ".join(blockers))
        if target_repo not in agents_path.parents:
            raise RuntimeError(
                f"{agents_link} links to {agents_path}, which is outside the repository."
            )
        new_agents_text, agents_action = _plan_agents_md_update(
            agents_path, effective_layers, installed_skills=effective_skills
        )
    except RuntimeError as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    if conflicts:
        msg = "Target path(s) already exist (pass --force to overwrite): " + ", ".join(
            conflicts
        )
        if args.json:
            print(
                json.dumps(
                    {"status": "error", "error": msg, "conflicts": conflicts},
                    indent=2,
                )
            )
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    manifest_files: Dict[str, str] = {}
    manifest_path: Optional[Path] = None
    workflow_written: Optional[str] = None
    if include_tla:
        # Copy canonical tools/tla/ files, license notices, and write .vendor-manifest.json.
        dest_tla_dir.mkdir(parents=True, exist_ok=True)
        for fname in sorted(VENDOR_FILES):
            src = _TOOLS_DIR / fname
            dst = dest_tla_dir / fname
            if dst.is_symlink():
                dst.unlink()
            shutil.copy2(src, dst)
            manifest_files[fname] = run_tlc.sha256_file(dst)
        for fname in sorted(VENDOR_NOTICE_FILES):
            src = KIT_ROOT / fname
            dst = dest_tla_dir / fname
            if dst.is_symlink():
                dst.unlink()
            shutil.copy2(src, dst)
            manifest_files[fname] = run_tlc.sha256_file(dst)
        manifest_files = dict(sorted(manifest_files.items()))

        manifest_data = {
            "schema_version": 1,
            "source": "agent-proof-kit",
            "files": manifest_files,
        }
        manifest_path = dest_tla_dir / ".vendor-manifest.json"
        _atomic_write_text(manifest_path, json.dumps(manifest_data, indent=2) + "\n")

        if not no_workflow:
            workflow_dst.parent.mkdir(parents=True, exist_ok=True)
            if workflow_dst.is_symlink():
                workflow_dst.unlink()
            shutil.copy2(workflow_src, workflow_dst)
            workflow_written = str(workflow_dst)

    installed_skills: List[Dict[str, str]] = []
    if not no_skills:
        installed_skills, skill_errors = _install_skills_impl(
            target_roots=skill_roots,
            symlink=False,
            force=args.force,
            skill_names=selected_skills,
        )
        if skill_errors:
            if args.json:
                print(json.dumps({"status": "error", "errors": skill_errors}, indent=2))
            else:
                for err in skill_errors:
                    print(f"error: {err}", file=sys.stderr)
            return 1

    if agents_action != "unchanged":
        _atomic_write_text(agents_path, new_agents_text)

    has_tla_specs = any(
        p.is_file() and ".git" not in p.parts for p in target_repo.rglob("*.tla")
    )
    next_steps: List[str] = []
    if include_tla and git_top is None:
        next_steps.append(
            "This folder is not a Git repository yet: run 'git init' and commit, "
            "because 'kit.py verify' and 'kit.py drift' read Git history."
        )
    if include_tla and not has_tla_specs:
        next_steps.append(
            "No .tla specs found yet: .github/workflows/tla.yml fails closed until you "
            "add your first .tla/.cfg pair, run 'python3 -I tools/tla/kit.py lock', and "
            "commit tla.lock.json (or omit TLA+ with '--with pbt,verify,guardrails --replace')."
        )

    payload = {
        "status": "ok",
        "target_repo": str(target_repo),
        "layers": list(layers),
        "effective_layers": list(effective_layers),
        "vendored_dir": str(dest_tla_dir) if include_tla else None,
        "manifest": str(manifest_path) if manifest_path is not None else None,
        "vendored_files": manifest_files,
        "workflow": workflow_written,
        "skills": installed_skills,
        "agents_md": {"path": str(agents_path), "action": agents_action},
        "next_steps": next_steps,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Initialized agent-proof-kit in {target_repo} "
            f"(requested={','.join(layers)}, active={','.join(effective_layers)})"
        )
        if include_tla:
            print(f"  vendored tools: {dest_tla_dir} ({len(manifest_files)} files)")
            print(f"  manifest: {manifest_path}")
        if workflow_written:
            print(f"  workflow: {workflow_written}")
        if installed_skills:
            print(f"  skills installed: {len(installed_skills)}")
            for root in skill_roots:
                print(f"    {root}")
        print(f"  AGENTS.md: {agents_action} ({agents_path})")
        for step in next_steps:
            print(f"  next step: {step}")
    return 0


def _build_lock_from_tlc_run(
    repo: Path,
    tlc_result: Dict[str, Any],
    existing_helpers: Sequence[str],
) -> Dict[str, Any]:
    models_map: Dict[str, Dict[str, Any]] = {}
    for model in sorted(
        tlc_result.get("models") or [],
        key=lambda item: str(item.get("spec_rel") or ""),
    ):
        spec_rel = str(model["spec_rel"])
        cfg_rel = str(model["cfg_rel"])
        invariants = parse_cfg_invariants(repo / cfg_rel)
        actions = sorted(
            {f"{row['module']}.{row['name']}" for row in (model.get("actions") or [])}
        )
        models_map[spec_rel] = {
            "cfg": cfg_rel,
            "invariants": invariants,
            "actions": actions,
            "cfg_text": normalized_cfg(repo / cfg_rel),
        }

    helpers_sorted = sorted(
        {
            run_tlc._normalize_rel_posix(h)
            for h in existing_helpers
            if isinstance(h, str) and h.strip()
        }
    )
    return {
        "schema_version": 1,
        "helper_modules": helpers_sorted,
        "models": models_map,
    }


def _diff_lock_dicts(
    expected: Dict[str, Any],
    actual: Dict[str, Any],
) -> List[str]:
    diffs: List[str] = []
    if expected.get("helper_modules") != actual.get("helper_modules"):
        diffs.append(
            f"helper_modules differ: locked={actual.get('helper_modules')} "
            f"live={expected.get('helper_modules')}"
        )
    exp_models = expected.get("models") or {}
    act_models = actual.get("models") or {}
    if not isinstance(act_models, dict):
        return ["existing tla.lock.json 'models' must be a JSON object"]

    for spec in sorted(set(exp_models.keys()) - set(act_models.keys())):
        diffs.append(f"unregistered model in repo: {spec}")
    for spec in sorted(set(act_models.keys()) - set(exp_models.keys())):
        diffs.append(f"deleted model still in tla.lock.json: {spec}")
    for spec in sorted(set(exp_models.keys()) & set(act_models.keys())):
        e = exp_models[spec]
        a = act_models[spec]
        if not isinstance(a, dict):
            diffs.append(f"malformed lock entry for {spec}")
            continue
        if e.get("cfg") != a.get("cfg"):
            diffs.append(
                f"{spec}: cfg differs (locked={a.get('cfg')!r}, live={e.get('cfg')!r})"
            )
        if e.get("invariants") != a.get("invariants"):
            diffs.append(
                f"{spec}: invariants differ (locked={a.get('invariants')}, "
                f"live={e.get('invariants')})"
            )
        if e.get("actions") != a.get("actions"):
            diffs.append(
                f"{spec}: actions differ (locked={a.get('actions')}, "
                f"live={e.get('actions')})"
            )
        if e.get("cfg_text") != a.get("cfg_text"):
            diffs.append(
                f"{spec}: cfg_text differ (locked={a.get('cfg_text')}, "
                f"live={e.get('cfg_text')})"
            )
    return diffs


def cmd_lock(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    lock_path = repo / "tla.lock.json"

    existing_data: Optional[Dict[str, Any]] = None
    existing_helpers: List[str] = []
    if lock_path.is_file():
        try:
            parsed = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to parse existing {lock_path}: {exc}"
            if args.json:
                print(json.dumps({"status": "error", "error": msg}, indent=2))
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1
        if not isinstance(parsed, dict):
            msg = f"{lock_path} must contain a JSON object."
            if args.json:
                print(json.dumps({"status": "error", "error": msg}, indent=2))
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1
        existing_data = parsed
        raw_helpers = parsed.get("helper_modules", [])
        if not isinstance(raw_helpers, list) or not all(
            isinstance(x, str) for x in raw_helpers
        ):
            msg = f"{lock_path} 'helper_modules' must be a list of strings."
            if args.json:
                print(json.dumps({"status": "error", "error": msg}, indent=2))
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1
        existing_helpers = list(raw_helpers)

    tlc_res = run_tlc.run_all_models(
        repo=repo,
        excludes=args.exclude or [],
        lock_file=lock_path if lock_path.is_file() else None,
        strict=True,
        timeout=args.timeout,
        tla_version=args.tla_version,
        fetch_jar=args.fetch_jar,
        allow_unpinned_jar=args.allow_unpinned_jar,
    )
    tlc_code = run_tlc.exit_code_for(tlc_res)
    if tlc_code != 0:
        payload = {
            "status": "error" if tlc_code == 1 else "failed",
            "lock_file": str(lock_path),
            "error": tlc_res.get("error_summary")
            or f"TLC verification failed ({tlc_res.get('status')}).",
            "tlc": tlc_res,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(run_tlc.format_text(tlc_res), file=sys.stderr)
        return tlc_code

    computed = _build_lock_from_tlc_run(repo, tlc_res, existing_helpers)

    if args.check:
        if existing_data is None:
            payload = {
                "status": "missing",
                "lock_file": str(lock_path),
                "diffs": [
                    f"{lock_path.name} does not exist; run 'python3 -I tools/tla/kit.py lock'."
                ],
            }
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(
                    f"[FAIL] {lock_path.name} does not exist; "
                    "run 'python3 -I tools/tla/kit.py lock'."
                )
            return 2

        diffs = _diff_lock_dicts(computed, existing_data)
        if diffs:
            payload = {
                "status": "drift",
                "lock_file": str(lock_path),
                "diffs": diffs,
            }
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(f"[FAIL] {lock_path.name} is out of date:")
                for item in diffs:
                    print(f"  - {item}")
            return 2

        payload = {
            "status": "in_sync",
            "lock_file": str(lock_path),
            "models_count": len(computed["models"]),
            "diffs": [],
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"[OK] {lock_path.name} is in sync ({len(computed['models'])} model(s))."
            )
        return 0

    _atomic_write_text(lock_path, json.dumps(computed, indent=2) + "\n")
    payload = {
        "status": "written",
        "lock_file": str(lock_path),
        "models_count": len(computed["models"]),
        "lock": computed,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Wrote {lock_path} ({len(computed['models'])} model(s), "
            f"{len(computed['helper_modules'])} helper module(s))."
        )
    return 0


def _validate_lock_schema(
    locked: Any, lock_path: Path
) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Optional[str]]:
    """Validate tla.lock.json schema strictly; return (validated_models, error_message)."""
    if not isinstance(locked, dict):
        return None, f"{lock_path} must contain a JSON object."

    schema_ver = locked.get("schema_version")
    if isinstance(schema_ver, bool) or schema_ver != 1:
        return None, f"{lock_path}: 'schema_version' must be integer 1."

    if "helper_modules" in locked:
        helpers = locked["helper_modules"]
        if not isinstance(helpers, list) or not all(
            isinstance(item, str) and item.strip() for item in helpers
        ):
            return (
                None,
                f"{lock_path}: 'helper_modules' must be a list of non-empty strings.",
            )

    raw_models = locked.get("models")
    if not isinstance(raw_models, dict) or not raw_models:
        return (
            None,
            f"{lock_path}: 'models' must be a non-empty JSON object.",
        )

    validated: Dict[str, Dict[str, Any]] = {}
    for spec_rel, entry in raw_models.items():
        if not isinstance(spec_rel, str) or not spec_rel.strip():
            return None, f"{lock_path}: model keys must be non-empty strings."
        if not isinstance(entry, dict):
            return (
                None,
                f"{lock_path}: lock entry for {spec_rel!r} must be a JSON object.",
            )
        cfg = entry.get("cfg")
        if not isinstance(cfg, str) or not cfg.strip():
            return (
                None,
                f"{lock_path}: lock entry for {spec_rel!r} must have a non-empty string 'cfg'.",
            )
        invariants = entry.get("invariants")
        if not isinstance(invariants, list) or not all(
            isinstance(inv, str) and inv.strip() for inv in invariants
        ):
            return (
                None,
                f"{lock_path}: lock entry for {spec_rel!r} must have a string list 'invariants'.",
            )
        actions = entry.get("actions")
        if not isinstance(actions, list) or not all(
            isinstance(act, str) and act.strip() for act in actions
        ):
            return (
                None,
                f"{lock_path}: lock entry for {spec_rel!r} must have a string list 'actions'.",
            )
        # Optional: locks written by 0.2.0 or older do not have it.
        if not isinstance(entry.get("cfg_text", ""), str):
            return (
                None,
                f"{lock_path}: lock entry for {spec_rel!r} must have a string 'cfg_text'.",
            )
        validated[spec_rel] = {
            "cfg": cfg,
            "invariants": list(invariants),
            "actions": list(actions),
            "cfg_text": entry.get("cfg_text"),
        }
    return validated, None


def reconcile_lock(
    repo: Path,
    lock_path: Path,
    tlc_result: Dict[str, Any],
    require_lock: bool,
) -> Tuple[Dict[str, Any], int]:
    """Reconcile live discovered models, .cfg invariants, and TLC actions against tla.lock.json."""
    if not lock_path.is_file():
        if require_lock:
            return (
                {
                    "status": "missing",
                    "lock_file": str(lock_path),
                    "findings": [
                        f"{lock_path.name} is required but missing. "
                        "Run 'python3 -I tools/tla/kit.py lock' and commit tla.lock.json "
                        "(or pass --allow-missing-lock for pre-lock ad-hoc checks)."
                    ],
                },
                2,
            )
        return (
            {
                "status": "skipped",
                "lock_file": str(lock_path),
                "findings": [],
            },
            0,
        )

    try:
        locked = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return (
            {
                "status": "error",
                "lock_file": str(lock_path),
                "error": f"Failed to parse {lock_path}: {exc}",
                "findings": [],
            },
            1,
        )
    locked_models, schema_err = _validate_lock_schema(locked, lock_path)
    if schema_err is not None or locked_models is None:
        return (
            {
                "status": "error",
                "lock_file": str(lock_path),
                "error": schema_err or f"Malformed lockfile: {lock_path}",
                "findings": [],
            },
            1,
        )

    live_by_spec: Dict[str, Dict[str, Any]] = {
        str(m["spec_rel"]): m
        for m in (tlc_result.get("models") or [])
        if m.get("spec_rel")
    }

    deleted_models = sorted(set(locked_models.keys()) - set(live_by_spec.keys()))
    unregistered_models = sorted(set(live_by_spec.keys()) - set(locked_models.keys()))
    cfg_mismatches: List[Dict[str, str]] = []
    missing_actions: Dict[str, List[str]] = {}
    missing_invariants: Dict[str, List[str]] = {}
    changed_cfgs: Dict[str, Dict[str, str]] = {}
    findings: List[str] = []
    warnings: List[str] = []

    for spec_rel in deleted_models:
        findings.append(f"locked model was deleted or missing: {spec_rel}")
    for spec_rel in unregistered_models:
        findings.append(f"model pair is unregistered in tla.lock.json: {spec_rel}")

    for spec_rel in sorted(set(locked_models.keys()) & set(live_by_spec.keys())):
        lock_entry = locked_models[spec_rel]
        live_model = live_by_spec[spec_rel]
        locked_cfg = str(lock_entry["cfg"])
        live_cfg = str(live_model.get("cfg_rel") or "")
        if locked_cfg != live_cfg:
            cfg_mismatches.append(
                {"spec": spec_rel, "locked_cfg": locked_cfg, "live_cfg": live_cfg}
            )
            findings.append(
                f"{spec_rel}: cfg changed (locked={locked_cfg!r}, live={live_cfg!r})"
            )

        locked_invs: List[str] = list(lock_entry["invariants"])
        if live_cfg and (repo / live_cfg).is_file():
            live_invs = set(parse_cfg_invariants(repo / live_cfg))
            dropped_invs = sorted(inv for inv in locked_invs if inv not in live_invs)
            if dropped_invs:
                missing_invariants[spec_rel] = dropped_invs
                findings.append(
                    f"{spec_rel}: locked invariant(s) removed from {live_cfg}: "
                    + ", ".join(dropped_invs)
                )
            locked_text, live_text = (
                lock_entry["cfg_text"],
                normalized_cfg(repo / live_cfg),
            )
            if locked_text is None:
                warnings.append(
                    f"{spec_rel}: this lock does not pin PROPERTY, CONSTANT or "
                    "CHECK_DEADLOCK; run 'python3 -I tools/tla/kit.py lock' to add them"
                )
            elif locked_text != live_text:
                changed_cfgs[spec_rel] = {"locked": locked_text, "live": live_text}
                findings.append(
                    f"{spec_rel}: {live_cfg} changed since it was locked "
                    f"(locked={locked_text!r}, live={live_text!r})"
                )

        locked_acts: List[str] = list(lock_entry["actions"])
        if "actions" in live_model:
            live_rows = live_model.get("actions") or []
            live_qualified = {f"{r['module']}.{r['name']}" for r in live_rows}
            live_bare = {str(r["name"]) for r in live_rows}
            dropped_acts: List[str] = []
            for act_str in locked_acts:
                if "." in act_str:
                    if act_str not in live_qualified:
                        dropped_acts.append(act_str)
                else:
                    if act_str not in live_bare:
                        dropped_acts.append(act_str)
            dropped_acts.sort()
            if dropped_acts:
                missing_actions[spec_rel] = dropped_acts
                findings.append(
                    f"{spec_rel}: locked action(s) missing from TLC coverage: "
                    + ", ".join(dropped_acts)
                )

    status = "drift" if findings else "pass"
    report: Dict[str, Any] = {
        "status": status,
        "lock_file": str(lock_path),
        "deleted_models": deleted_models,
        "unregistered_models": unregistered_models,
        "cfg_mismatches": cfg_mismatches,
        "missing_actions": missing_actions,
        "missing_invariants": missing_invariants,
        "changed_cfgs": changed_cfgs,
        "warnings": warnings,
        "findings": findings,
    }
    return report, (2 if findings else 0)


def _find_untracked_tla_files(repo: Path, excludes: Sequence[str]) -> List[str]:
    """Return untracked, non-ignored .tla/.cfg files in repo so verify never silently skips them."""
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    found: List[str] = []
    for raw in proc.stdout.split("\0"):
        if not raw:
            continue
        rel = run_tlc._normalize_rel_posix(raw)
        if not (rel.endswith(".tla") or rel.endswith(".cfg")):
            continue
        if run_tlc._matches_exclude(rel, excludes):
            continue
        found.append(rel)
    return sorted(found)


def cmd_verify(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    lock_path = repo / "tla.lock.json"
    excludes = args.exclude or []
    out_format = "json" if args.json else args.format
    untracked_tla = _find_untracked_tla_files(repo, excludes)
    untracked_code = 2 if untracked_tla else 0

    helper_modules: List[str] = []
    if lock_path.is_file():
        try:
            helper_modules = sorted(
                run_tlc.load_helper_modules(repo, lock_file=lock_path)
            )
        except RuntimeError:
            helper_modules = []

    drift_payload: Optional[Dict[str, Any]] = None
    drift_code = 0
    if not args.skip_drift:
        drift_payload, drift_code = check_spec_drift.run_drift_check(
            repo=repo,
            strict=True,
            pr_base=args.pr_base,
            excludes=excludes,
            helper_modules=helper_modules,
        )

    tlc_payload = run_tlc.run_all_models(
        repo=repo,
        excludes=excludes,
        lock_file=lock_path if lock_path.is_file() else None,
        strict=True,
        timeout=args.timeout,
        tla_version=args.tla_version,
        fetch_jar=args.fetch_jar,
        allow_unpinned_jar=args.allow_unpinned_jar,
    )
    tlc_code = run_tlc.exit_code_for(tlc_payload)

    if tlc_code == 1:
        lock_payload: Dict[str, Any] = {
            "status": "skipped",
            "lock_file": str(lock_path),
            "findings": [],
        }
        lock_code = 0
    else:
        require_lock = not getattr(args, "allow_missing_lock", False)
        lock_payload, lock_code = reconcile_lock(
            repo=repo,
            lock_path=lock_path,
            tlc_result=tlc_payload,
            require_lock=require_lock,
        )

    codes = [drift_code, tlc_code, lock_code, untracked_code]
    if 1 in codes:
        overall_code = 1
        overall_status = "error"
    elif 2 in codes:
        overall_code = 2
        overall_status = "failed"
    else:
        overall_code = 0
        overall_status = "pass"

    combined = {
        "status": overall_status,
        "repo": str(repo),
        "drift": drift_payload if not args.skip_drift else {"status": "skipped"},
        "tlc": tlc_payload,
        "lock": lock_payload,
        "untracked_tla_files": untracked_tla,
    }

    if out_format == "json":
        print(json.dumps(combined, indent=2))
    else:
        print(f"verify: {overall_status.upper()} ({repo.name})")
        if not args.skip_drift and drift_payload is not None:
            print("--- Drift check ---")
            print(check_spec_drift.format_text(drift_payload))
        else:
            print("--- Drift check --- (skipped)")
        print("--- TLC models ---")
        print(run_tlc.format_text(tlc_payload))
        print("--- Lockfile ---")
        print(f"status: {lock_payload['status']} ({lock_path.name})")
        for item in lock_payload.get("findings") or []:
            print(f"  - {item}")
        for item in lock_payload.get("warnings") or []:
            print(f"  warning: {item}")
        if lock_payload.get("error"):
            print(f"  error: {lock_payload['error']}")
        if untracked_tla:
            print("--- Untracked TLA+ files (fail closed) ---")
            for rel in untracked_tla:
                print(f"  - {rel} (stage with 'git add' or remove before verify)")
    return overall_code


def cmd_verify_vendor(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    manifest_path = repo / "tools" / "tla" / ".vendor-manifest.json"
    checks_performed = 0
    mismatches: List[Dict[str, str]] = []
    verified: List[str] = []

    if manifest_path.is_file():
        # Adopter mode: validate full required vendored file set against .vendor-manifest.json
        # without colliding with any unrelated skills/ directory in the adopter repository.
        checks_performed += 1
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to parse {manifest_path}: {exc}"
            if args.json:
                print(json.dumps({"status": "error", "error": msg}, indent=2))
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1
        files_map = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files_map, dict) or not files_map:
            msg = f"{manifest_path} must define a non-empty 'files' mapping."
            if args.json:
                print(json.dumps({"status": "error", "error": msg}, indent=2))
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1

        present_keys = {str(k) for k in files_map.keys()}
        for required_fname in EXPECTED_VENDOR_MANIFEST_FILES:
            if required_fname not in present_keys:
                mismatches.append(
                    {
                        "kind": "manifest",
                        "path": f"tools/tla/{required_fname}",
                        "reason": "required vendored file missing from .vendor-manifest.json",
                    }
                )
        for extra_fname in sorted(present_keys - set(EXPECTED_VENDOR_MANIFEST_FILES)):
            mismatches.append(
                {
                    "kind": "manifest",
                    "path": f"tools/tla/{extra_fname}",
                    "reason": "unexpected file entry in .vendor-manifest.json",
                }
            )

        for fname, expected_sha in sorted(files_map.items()):
            target = repo / "tools" / "tla" / str(fname)
            if not target.is_file():
                mismatches.append(
                    {
                        "kind": "manifest",
                        "path": f"tools/tla/{fname}",
                        "reason": "missing vendored file",
                    }
                )
                continue
            actual_sha = run_tlc.sha256_file(target)
            if not isinstance(expected_sha, str) or not hmac.compare_digest(
                actual_sha, expected_sha.strip().lower()
            ):
                mismatches.append(
                    {
                        "kind": "manifest",
                        "path": f"tools/tla/{fname}",
                        "reason": (
                            f"sha256 mismatch (manifest={expected_sha}, "
                            f"actual={actual_sha})"
                        ),
                    }
                )
            else:
                verified.append(f"tools/tla/{fname}")
    else:
        # Kit source-tree mode: verify canonical tools/tla/ copies in skills/ and workflow template.
        if (repo / "skills").is_dir() and (repo / "tools" / "tla").is_dir():
            checks_performed += 1
            for src_rel, dst_rel in SKILL_SYNC_PAIRS:
                src_path = repo / src_rel
                dst_path = repo / dst_rel
                if not src_path.is_file():
                    mismatches.append(
                        {
                            "kind": "skill_sync",
                            "path": src_rel,
                            "reason": "canonical source file missing",
                        }
                    )
                    continue
                if not dst_path.is_file():
                    mismatches.append(
                        {
                            "kind": "skill_sync",
                            "path": dst_rel,
                            "reason": f"vendored copy missing (canonical: {src_rel})",
                        }
                    )
                    continue
                if src_path.read_bytes() != dst_path.read_bytes():
                    mismatches.append(
                        {
                            "kind": "skill_sync",
                            "path": dst_rel,
                            "reason": f"differs from canonical {src_rel}",
                        }
                    )
                else:
                    verified.append(dst_rel)

        template_wf = repo / "templates" / "workflows" / "tla.yml"
        live_wf = repo / ".github" / "workflows" / "tla.yml"
        if template_wf.is_file():
            checks_performed += 1
            if not live_wf.is_file():
                mismatches.append(
                    {
                        "kind": "workflow_sync",
                        "path": ".github/workflows/tla.yml",
                        "reason": "missing workflow copy matching templates/workflows/tla.yml",
                    }
                )
            elif template_wf.read_bytes() != live_wf.read_bytes():
                mismatches.append(
                    {
                        "kind": "workflow_sync",
                        "path": ".github/workflows/tla.yml",
                        "reason": "differs from templates/workflows/tla.yml",
                    }
                )
            else:
                verified.append(".github/workflows/tla.yml")

    if checks_performed == 0:
        msg = f"No .vendor-manifest.json or kit vendored paths found in {repo}."
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    ok = len(mismatches) == 0
    payload = {
        "status": "pass" if ok else "drift",
        "repo": str(repo),
        "verified": verified,
        "mismatches": mismatches,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"verify-vendor: {'PASS' if ok else 'FAIL'} "
            f"(verified={len(verified)}, mismatches={len(mismatches)})"
        )
        for item in mismatches:
            print(f"  [{item['kind']}] {item['path']}: {item['reason']}")
    return 0 if ok else 2


def cmd_sync_skills(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    missing = [
        src_rel for src_rel, _ in SKILL_SYNC_PAIRS if not (repo / src_rel).is_file()
    ]
    if missing:
        msg = "Missing canonical source file(s): " + ", ".join(sorted(set(missing)))
        if args.json:
            print(json.dumps({"status": "error", "error": msg}, indent=2))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 1

    synced: List[Dict[str, str]] = []
    for src_rel, dst_rel in SKILL_SYNC_PAIRS:
        src_path = repo / src_rel
        dst_path = repo / dst_rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        if dst_path.is_symlink():
            dst_path.unlink()
        shutil.copy2(src_path, dst_path)
        synced.append(
            {
                "src": src_rel,
                "dst": dst_rel,
                "sha256": run_tlc.sha256_file(dst_path),
            }
        )

    payload = {"status": "ok", "repo": str(repo), "synced": synced}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Synced {len(synced)} skill script file(s) in {repo}:")
        for item in synced:
            print(f"  {item['src']} -> {item['dst']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = KitArgumentParser(
        prog="proof-kit",
        description=(
            "Zero-dependency CLI for multi-layer agent verification: TLA+ formal "
            "proofs, deterministic property testing, empirical verification, and "
            "mechanical guardrails."
        ),
    )
    sub = parser.add_subparsers(
        dest="command",
        required=True,
        parser_class=KitArgumentParser,
    )

    p_doc = sub.add_parser(
        "doctor",
        help="Check Python, git, Java, and SHA-256-verified tla2tools.jar.",
    )
    p_doc.add_argument(
        "--fetch",
        action="store_true",
        help="Download and verify pinned tla2tools.jar if not cached.",
    )
    p_doc.add_argument("--tla-version", type=str, default=None, help="TLC version.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_fetch = sub.add_parser(
        "fetch-tlc",
        help="Download and SHA-256-verify pinned tla2tools.jar into cache.",
    )
    p_fetch.add_argument("--tla-version", type=str, default=None, help="TLC version.")
    p_fetch.add_argument(
        "--force",
        action="store_true",
        help="Re-download and replace existing cached jar.",
    )
    p_fetch.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_demo = sub.add_parser(
        "demo",
        help="Run bundled TLA+ and PBT examples and mutation checks in isolated temp copies.",
    )
    p_demo.add_argument(
        "--example",
        choices=("atomic-file-lock", "service-reload-rollback", "redactor-pbt", "all"),
        default="all",
        help="Example to run (default: all).",
    )
    p_demo.add_argument(
        "--broken",
        action="store_true",
        help="Print counterexample traces, shrunk PBT cases, and Mermaid diagrams for broken variants.",
    )
    p_demo.add_argument(
        "--offline",
        action="store_true",
        help="Do not download tla2tools.jar; use cached/local jar only.",
    )
    p_demo.add_argument(
        "--keep-temp",
        action="store_true",
        help="Preserve temporary demo directories for inspection.",
    )
    p_demo.add_argument("--tla-version", type=str, default=None, help="TLC version.")
    p_demo.add_argument(
        "--allow-unpinned-jar",
        action="store_true",
        help="Skip lockfile SHA-256 verification for tla2tools.jar.",
    )
    p_demo.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_init = sub.add_parser(
        "init",
        help="Vendor selected verification layers, workflow, skills, and AGENTS.md block into a target repo.",
    )
    p_init.add_argument("target_repo", type=Path, help="Target repository directory.")
    p_init.add_argument(
        "--with",
        dest="with_layers",
        type=str,
        default=None,
        help="Layers to install: 'all' or comma-separated subset of tla,pbt,verify,guardrails "
        "(default: all; with --force, the installed layers).",
    )
    p_init.add_argument(
        "--host",
        choices=("default", "claude", "codex", "antigravity", "cursor", "all"),
        default=None,
        help="Agent skill destination layout (default: .agents/skills + .claude/skills; "
        "with --force, the folders that already hold kit skills).",
    )
    p_init.add_argument(
        "--force", action="store_true", help="Overwrite existing files."
    )
    p_init.add_argument(
        "--replace",
        action="store_true",
        help="Replace managed AGENTS.md layers with only --with instead of merging existing layers.",
    )
    p_init.add_argument(
        "--no-workflow",
        action="store_true",
        help="Skip copying .github/workflows/tla.yml.",
    )
    p_init.add_argument(
        "--no-skills",
        action="store_true",
        help="Skip installing agent skills.",
    )
    p_init.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_skills = sub.add_parser(
        "install-skills",
        help="Install modular proof skills into project or user skill folders.",
    )
    p_skills.add_argument(
        "--with",
        dest="with_layers",
        type=str,
        default="all",
        help="Skill layers to install: 'all' or comma-separated subset of tla,pbt,verify,guardrails (default: all).",
    )
    scope_group = p_skills.add_mutually_exclusive_group()
    scope_group.add_argument(
        "--project",
        type=Path,
        default=None,
        help="Install into this project directory (default: current directory).",
    )
    scope_group.add_argument(
        "--user",
        action="store_true",
        help="Install into user-level home skill directories.",
    )
    p_skills.add_argument(
        "--host",
        choices=("default", "claude", "codex", "antigravity", "cursor", "all"),
        default="default",
        help="Agent skill destination layout (default: default).",
    )
    p_skills.add_argument(
        "--symlink",
        action="store_true",
        help="Symlink skills instead of copying.",
    )
    p_skills.add_argument(
        "--force", action="store_true", help="Overwrite existing skill paths."
    )
    p_skills.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_lock = sub.add_parser(
        "lock",
        help="Generate or verify canonical tla.lock.json for tracked models.",
    )
    p_lock.add_argument(
        "--repo", type=Path, default=Path("."), help="Repository root (default: .)."
    )
    p_lock.add_argument(
        "--check",
        action="store_true",
        help="Verify existing tla.lock.json matches without writing (exits 2 on drift).",
    )
    p_lock.add_argument(
        "--fetch-jar",
        action="store_true",
        help="Download and verify pinned tla2tools.jar if missing from cache.",
    )
    p_lock.add_argument("--tla-version", type=str, default=None, help="TLC version.")
    p_lock.add_argument(
        "--timeout",
        type=run_tlc.validate_timeout,
        default=60,
        help="Time limit for each model in seconds, 1..600 (default: 60).",
    )
    p_lock.add_argument(
        "--allow-unpinned-jar",
        action="store_true",
        help="Skip lockfile SHA-256 verification for tla2tools.jar.",
    )
    p_lock.add_argument(
        "--exclude",
        type=str,
        action="append",
        default=None,
        help="Repo-relative glob pattern to exclude (repeatable).",
    )
    p_lock.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_verify = sub.add_parser(
        "verify",
        help="Run drift checks, strict TLC on all models, and lockfile reconciliation.",
    )
    p_verify.add_argument(
        "--repo", type=Path, default=Path("."), help="Repository root (default: .)."
    )
    p_verify.add_argument(
        "--pr-base",
        type=str,
        default=None,
        help="PR base git ref or SHA for PR drift checking.",
    )
    p_verify.add_argument(
        "--fetch-jar",
        action="store_true",
        help="Download and verify pinned tla2tools.jar if missing from cache.",
    )
    p_verify.add_argument("--tla-version", type=str, default=None, help="TLC version.")
    p_verify.add_argument(
        "--timeout",
        type=run_tlc.validate_timeout,
        default=60,
        help="Time limit for each model in seconds, 1..600 (default: 60).",
    )
    p_verify.add_argument(
        "--allow-unpinned-jar",
        action="store_true",
        help="Skip lockfile SHA-256 verification for tla2tools.jar.",
    )
    p_verify.add_argument(
        "--skip-drift", action="store_true", help="Skip check_spec_drift stage."
    )
    lock_group = p_verify.add_mutually_exclusive_group()
    lock_group.add_argument(
        "--require-lock",
        action="store_true",
        help="Require tla.lock.json (default; retained for explicit CI invocations).",
    )
    lock_group.add_argument(
        "--allow-missing-lock",
        action="store_true",
        help="Allow verify to proceed when tla.lock.json is absent.",
    )
    p_verify.add_argument(
        "--exclude",
        type=str,
        action="append",
        default=None,
        help="Repo-relative glob pattern to exclude (repeatable).",
    )
    p_verify.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    p_verify.add_argument(
        "--json", action="store_true", help="Alias for --format json."
    )

    sub.add_parser("check", help="Run run_tlc.py directly (forwards all arguments).")
    sub.add_parser(
        "drift", help="Run check_spec_drift.py directly (forwards all arguments)."
    )
    sub.add_parser(
        "statechart", help="Run statechart.py directly (forwards all arguments)."
    )

    p_vv = sub.add_parser(
        "verify-vendor",
        help="Verify .vendor-manifest.json and/or kit vendored skill/workflow copies.",
    )
    p_vv.add_argument(
        "--repo", type=Path, default=Path("."), help="Repository root (default: .)."
    )
    p_vv.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_sync = sub.add_parser(
        "sync-skills",
        help="Copy canonical tools/tla/ scripts into skills/*/scripts/.",
    )
    p_sync.add_argument(
        "--repo", type=Path, default=Path("."), help="Repository root (default: .)."
    )
    p_sync.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)

    # Delegate pass-through subcommands directly so flags like --help, --all,
    # and --strict are handled natively by each underlying script.
    if raw_argv:
        cmd_name = raw_argv[0]
        rest = raw_argv[1:]
        if cmd_name == "check":
            return run_tlc.main(rest)
        if cmd_name == "drift":
            return check_spec_drift.main(rest)
        if cmd_name == "statechart":
            return statechart.main(rest)

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "fetch-tlc":
        return cmd_fetch_tlc(args)
    if args.command == "demo":
        return cmd_demo(args)
    if args.command == "init":
        return cmd_init(args)
    if args.command == "install-skills":
        return cmd_install_skills(args)
    if args.command == "lock":
        return cmd_lock(args)
    if args.command == "verify":
        return cmd_verify(args)
    if args.command == "verify-vendor":
        return cmd_verify_vendor(args)
    if args.command == "sync-skills":
        return cmd_sync_skills(args)

    parser.error(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
