"""Repository hygiene, security, licensing, and golden artifact checks."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools" / "tla"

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

PSTACK_ADAPTED_SKILLS: Tuple[str, ...] = (
    "state-machine-audit",
    "statechart",
    "create-formal-verification-skill",
    "maintain-formal-verification-skill",
    "create-verification-skill",
    "maintain-verification-skill",
    "correct",
    "blast-radius",
)

SKILL_SCRIPT_SYNC_PAIRS: Tuple[Tuple[str, str], ...] = (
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

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
PINNED_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
TOP_LEVEL_EMPTY_PERMS_RE = re.compile(
    r"^permissions:\s*\{\s*\}\s*(?:#.*)?$", re.MULTILINE
)
USES_LINE_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*(.+?)\s*$")
RUN_LINE_RE = re.compile(r"^(\s*)(?:-\s+)?run:\s*(.*)$")
BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*(?:\s+#.*)?$")


def _load_run_tlc() -> Any:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    return importlib.import_module("run_tlc")


def _tracked_files() -> List[str]:
    out = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
        text=True,
        timeout=15,
    )
    return [item for item in out.split("\0") if item]


def _strip_fenced_code(markdown_text: str) -> str:
    out: List[str] = []
    in_fence = False
    for line in markdown_text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


class RepoHygieneTests(unittest.TestCase):
    def test_workflow_template_matches_live_workflow_byte_for_byte(self) -> None:
        live = REPO_ROOT / ".github" / "workflows" / "tla.yml"
        template = REPO_ROOT / "templates" / "workflows" / "tla.yml"
        self.assertTrue(live.is_file())
        self.assertTrue(template.is_file())
        self.assertEqual(live.read_bytes(), template.read_bytes())

    def test_vendored_skill_scripts_match_canonical_tools_byte_for_byte(self) -> None:
        self.assertEqual(len(SKILL_SCRIPT_SYNC_PAIRS), 6)
        for src_rel, dst_rel in SKILL_SCRIPT_SYNC_PAIRS:
            with self.subTest(pair=(src_rel, dst_rel)):
                src = REPO_ROOT / src_rel
                dst = REPO_ROOT / dst_rel
                self.assertTrue(src.is_file(), f"Missing canonical file {src_rel}")
                self.assertTrue(dst.is_file(), f"Missing vendored file {dst_rel}")
                self.assertEqual(
                    dst.read_bytes(),
                    src.read_bytes(),
                    f"Vendored {dst_rel} differs from canonical {src_rel}",
                )

    def test_skill_relative_markdown_links_stay_within_skill_directory(self) -> None:
        for skill_name in SKILL_NAMES:
            skill_dir = (REPO_ROOT / "skills" / skill_name).resolve()
            self.assertTrue(skill_dir.is_dir(), f"Missing skill dir: {skill_name}")
            md_files = sorted(skill_dir.rglob("*.md"))
            self.assertGreater(len(md_files), 0)
            for md_path in md_files:
                body = _strip_fenced_code(md_path.read_text(encoding="utf-8"))
                for match in MD_LINK_RE.finditer(body):
                    raw_target = match.group(1).strip()
                    if raw_target.startswith("<") and raw_target.endswith(">"):
                        raw_target = raw_target[1:-1].strip()
                    if not raw_target or raw_target.startswith(
                        ("#", "http://", "https://", "mailto:")
                    ):
                        continue
                    rel_part = raw_target.split("#", 1)[0].split("?", 1)[0].strip()
                    if not rel_part:
                        continue
                    self.assertFalse(
                        rel_part.startswith("/"),
                        f"Absolute link {raw_target!r} in {md_path.relative_to(REPO_ROOT)}",
                    )
                    resolved = (md_path.parent / rel_part).resolve()
                    try:
                        resolved.relative_to(skill_dir)
                    except ValueError:
                        self.fail(
                            f"Link {raw_target!r} in {md_path.relative_to(REPO_ROOT)} "
                            f"escapes skills/{skill_name}/"
                        )
                    self.assertTrue(
                        resolved.exists(),
                        f"Broken relative link {raw_target!r} in {md_path.relative_to(REPO_ROOT)}",
                    )

    def test_no_pycache_or_pyc_tracked_in_git(self) -> None:
        offenders = [
            rel
            for rel in _tracked_files()
            if "__pycache__" in Path(rel).parts
            or rel.endswith(".pyc")
            or rel.endswith(".pyo")
        ]
        self.assertEqual(offenders, [], f"Tracked bytecode artifacts: {offenders}")

    def test_no_personal_home_paths_or_skill_dir_placeholders(self) -> None:
        forbidden_tokens = (
            "/" + "Users/",
            "/" + "home/",
            "<" + "skill-dir>",
        )
        violations: List[str] = []
        for rel in _tracked_files():
            path = REPO_ROOT / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in forbidden_tokens:
                if token in text:
                    violations.append(f"{rel}: contains {token!r}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_no_em_or_en_dashes_in_tracked_files(self) -> None:
        em_dash = "\u2014"
        en_dash = "\u2013"
        violations: List[str] = []
        for rel in _tracked_files():
            path = REPO_ROOT / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if em_dash in text or en_dash in text:
                violations.append(rel)
        self.assertEqual(
            violations,
            [],
            f"Found em/en dashes in tracked files: {violations}",
        )

    def test_licenses_and_root_governance_files_exist(self) -> None:
        for root_doc in (
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
            "SECURITY.md",
            "AGENTS.md",
        ):
            path = REPO_ROOT / root_doc
            self.assertTrue(path.is_file(), f"Missing root file: {root_doc}")
            self.assertGreater(len(path.read_text(encoding="utf-8").strip()), 0)

        for skill_name in SKILL_NAMES:
            lic = REPO_ROOT / "skills" / skill_name / "LICENSE"
            self.assertTrue(lic.is_file(), f"Missing LICENSE in skills/{skill_name}")
            text = lic.read_text(encoding="utf-8")
            self.assertIn("MIT License", text)
            self.assertIn("Copyright (c) 2026 agent-proof-kit contributors", text)
            if skill_name in PSTACK_ADAPTED_SKILLS:
                self.assertIn("Copyright (c) 2026 Lauren Tan", text)

        for wrapper in ("bin/proof-kit", "bin/tla-kit"):
            wrapper_path = REPO_ROOT / wrapper
            self.assertTrue(wrapper_path.is_file(), f"Missing wrapper: {wrapper}")
            self.assertTrue(
                bool(wrapper_path.stat().st_mode & 0o111),
                f"Wrapper is not executable: {wrapper}",
            )

    def test_workflows_pin_shas_restrict_permissions_and_avoid_run_interpolation(
        self,
    ) -> None:
        workflows = sorted(
            [
                *(REPO_ROOT / ".github" / "workflows").glob("*.yml"),
                *(REPO_ROOT / ".github" / "workflows").glob("*.yaml"),
                *(REPO_ROOT / "templates" / "workflows").glob("*.yml"),
                *(REPO_ROOT / "templates" / "workflows").glob("*.yaml"),
            ]
        )
        self.assertGreaterEqual(len(workflows), 4)

        for wf in workflows:
            rel = wf.relative_to(REPO_ROOT).as_posix()
            text = wf.read_text(encoding="utf-8")
            with self.subTest(workflow=rel):
                self.assertRegex(
                    text,
                    TOP_LEVEL_EMPTY_PERMS_RE,
                    f"{rel} must set top-level 'permissions: {{}}'",
                )

                lines = text.splitlines()
                uses_count = 0
                run_count = 0
                idx = 0
                while idx < len(lines):
                    line = lines[idx]
                    m_run = RUN_LINE_RE.match(line)
                    if m_run:
                        run_count += 1
                        key_indent = len(m_run.group(1))
                        rhs = m_run.group(2).strip()
                        if BLOCK_SCALAR_RE.match(rhs):
                            idx += 1
                            block_indent = None
                            while idx < len(lines):
                                body_line = lines[idx]
                                if not body_line.strip():
                                    idx += 1
                                    continue
                                cur_indent = len(body_line) - len(body_line.lstrip(" "))
                                if block_indent is None:
                                    if cur_indent <= key_indent:
                                        break
                                    block_indent = cur_indent
                                elif cur_indent < block_indent:
                                    break
                                self.assertNotIn(
                                    "${{",
                                    body_line,
                                    f"{rel}:{idx + 1} interpolates expression inside run: block",
                                )
                                idx += 1
                            continue
                        self.assertNotIn(
                            "${{",
                            rhs,
                            f"{rel}:{idx + 1} interpolates expression inside run: line",
                        )
                        idx += 1
                        continue

                    m_uses = USES_LINE_RE.match(line)
                    if m_uses:
                        uses_count += 1
                        raw_ref = m_uses.group(1).split("#", 1)[0].strip()
                        ref = raw_ref.strip("'\"")
                        self.assertRegex(
                            ref,
                            PINNED_ACTION_RE,
                            f"{rel}:{idx + 1} uses unpinned action reference: {ref!r}",
                        )
                    idx += 1

                # review-gate-retrigger intentionally never checks out code under
                # issue_comment with actions: write.
                if rel != ".github/workflows/review-gate-retrigger.yml":
                    self.assertGreater(uses_count, 0, f"Expected uses: in {rel}")
                self.assertGreater(run_count, 0, f"Expected run: in {rel}")
                if rel != ".github/workflows/review-gate-trusted.yml":
                    self.assertNotRegex(
                        text,
                        r"(?m)^\s*pull_request_target\s*:",
                        f"{rel} must not trigger on pull_request_target",
                    )

    def test_ci_warns_when_upstream_has_rebuilt_tlc_1_8_0(self) -> None:
        """Only that one cause may pass. The pull request did not cause it."""
        text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8")
        step = text.split("- name: Fetch and verify with TLC version\n", 1)[1]
        body = step.split("run: |\n", 1)[1].split("\n\n", 1)[0]
        mismatch = "error: Downloaded tla2tools.jar SHA-256 mismatch for v1.8.0"
        offline = "error: Failed to download tla2tools.jar"
        cases = (
            ("1.8.0", mismatch, 1, 0, 0),
            ("1.7.4", mismatch, 1, 0, 1),
            ("1.8.0", offline, 1, 0, 1),
            ("1.8.0", "", 0, 2, 2),
            ("1.8.0", "", 0, 0, 0),
        )
        for version, message, fetch_code, verify_code, expected in cases:
            with self.subTest(version=version, message=message, verify=verify_code):
                with tempfile.TemporaryDirectory(prefix="tla-hygiene-ci-") as td:
                    stub = Path(td) / "python3"
                    stub.write_text(
                        '#!/bin/sh\ncase "$*" in\n'
                        f"*fetch-tlc*) echo '{message}' >&2; exit {fetch_code} ;;\n"
                        f"*verify*) echo verified; exit {verify_code} ;;\nesac\nexit 9\n",
                        encoding="utf-8",
                    )
                    stub.chmod(0o755)
                    proc = subprocess.run(
                        ["bash", "-e", "-c", textwrap.dedent(body)],
                        cwd=td,
                        env={"PATH": f"{td}:/usr/bin:/bin", "TLA_VERSION": version},
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    # A pull request could commit a link under the name of a file
                    # the step writes, and so empty kit.py before it runs.
                    self.assertEqual(os.listdir(td), ["python3"])
                self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
                self.assertIn(message, proc.stderr)
                self.assertEqual(
                    "::warning::" in proc.stdout, bool(message) and not expected
                )
                self.assertEqual("verified" in proc.stdout, fetch_code == 0)

    def test_docs_clone_the_newest_release_in_the_changelog(self) -> None:
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        newest = re.findall(r"(?m)^## \[(\d+\.\d+\.\d+)\]", changelog)[0]
        for name in ("README.md", "docs/adopting.md"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            tags = re.findall(r"git clone --branch (\S+)", text)
            self.assertEqual(tags, [f"v{newest}"], name)

    def test_quick_start_clone_has_the_history_that_verify_needs(self) -> None:
        text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        clone = re.findall(r"(?m)^git clone .*$", text)
        self.assertEqual(len(clone), 1)
        self.assertNotIn("--depth", clone[0])

    def test_default_tlc_is_not_the_release_that_upstream_rebuilds(self) -> None:
        lock = json.loads((TOOLS_DIR / "tla2tools.lock.json").read_text("utf-8"))
        self.assertEqual(lock["version"], "1.7.4")
        self.assertEqual(
            lock["tested_versions"]["1.7.4"],
            {"url": lock["url"], "sha256": lock["sha256"]},
        )

    def test_golden_expected_charts_match_fresh_statechart_output(self) -> None:
        run_tlc = _load_run_tlc()
        probe = run_tlc.check_backend(strict=True)
        if probe.get("status") != "available" or not probe.get("jar_verified"):
            self.skipTest(
                f"Cached verified tla2tools.jar unavailable: {probe.get('error_summary')}"
            )

        statechart_script = TOOLS_DIR / "statechart.py"
        pairs = (
            (
                REPO_ROOT / "examples" / "atomic-file-lock" / "AtomicFileLock.tla",
                REPO_ROOT / "examples" / "atomic-file-lock" / "view.json",
                REPO_ROOT / "examples" / "atomic-file-lock" / "expected" / "chart.mmd",
            ),
            (
                REPO_ROOT
                / "examples"
                / "service-reload-rollback"
                / "ServiceReloadRollback.tla",
                REPO_ROOT / "examples" / "service-reload-rollback" / "view.json",
                REPO_ROOT
                / "examples"
                / "service-reload-rollback"
                / "expected"
                / "chart.mmd",
            ),
        )
        for spec_path, view_path, golden_path in pairs:
            with self.subTest(golden=golden_path.relative_to(REPO_ROOT).as_posix()):
                with tempfile.TemporaryDirectory(prefix="tla-hygiene-golden-") as td:
                    out_dir = Path(td) / "out"
                    proc = subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            str(statechart_script),
                            str(spec_path),
                            "--view",
                            str(view_path),
                            "--out",
                            str(out_dir),
                        ],
                        cwd=str(REPO_ROOT),
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertEqual(
                        (out_dir / "chart.mmd").read_bytes(),
                        golden_path.read_bytes(),
                    )


if __name__ == "__main__":
    unittest.main()
