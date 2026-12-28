"""End-to-end and orchestration tests for tools/tla/kit.py."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools" / "tla"
KIT_SCRIPT = TOOLS_DIR / "kit.py"


def _load_tool(name: str) -> Any:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    return importlib.import_module(name)


run_tlc: Any = _load_tool("run_tlc")
kit: Any = _load_tool("kit")


def _run_kit(
    args: Sequence[str],
    *,
    script: Path = KIT_SCRIPT,
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(script), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _require_verified_tlc(case: unittest.TestCase) -> None:
    probe = run_tlc.check_backend(strict=True)
    if probe.get("status") != "available" or not probe.get("jar_verified"):
        case.skipTest(
            f"Cached verified tla2tools.jar unavailable: {probe.get('error_summary')}"
        )


def _create_two_model_repo(repo: Path) -> None:
    _init_git_repo(repo)
    (repo / "src").mkdir()
    (repo / "specs").mkdir()
    (repo / "src" / "a.py").write_text(
        "STATE = 'idle'\n"
        "def go_done():\n"
        "    return 'done'\n"
        "def bounce():\n"
        "    return 'idle'\n",
        encoding="utf-8",
    )
    (repo / "src" / "b.py").write_text(
        "FLAG = False\ndef toggle():\n    return True\n",
        encoding="utf-8",
    )
    (repo / "specs" / "ModelA.tla").write_text(
        "---- MODULE ModelA ----\n"
        "\\* @covers: src/a.py\n"
        "VARIABLE state\n"
        'TypeOK == state \\in {"idle", "done"}\n'
        'SafeState == state /= "bad"\n'
        'Init == state = "idle"\n'
        "\\* src/a.py:2\n"
        'GoDone == state = "idle" /\\ state\' = "done"\n'
        "\\* src/a.py:4\n"
        'Bounce == state = "idle" /\\ state\' = "idle"\n'
        'Done == state = "done" /\\ UNCHANGED state\n'
        "Next == GoDone \\/ Bounce \\/ Done\n"
        "Spec == Init /\\ [][Next]_state\n"
        "====\n",
        encoding="utf-8",
    )
    (repo / "specs" / "ModelA.cfg").write_text(
        "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n  SafeState\n",
        encoding="utf-8",
    )
    (repo / "specs" / "ModelB.tla").write_text(
        "---- MODULE ModelB ----\n"
        "\\* @covers: src/b.py\n"
        "VARIABLE flag\n"
        "TypeOK == flag \\in BOOLEAN\n"
        "Init == flag = FALSE\n"
        "\\* src/b.py:2\n"
        "Enable == flag = FALSE /\\ flag' = TRUE\n"
        "Done == flag = TRUE /\\ UNCHANGED flag\n"
        "Next == Enable \\/ Done\n"
        "Spec == Init /\\ [][Next]_flag\n"
        "====\n",
        encoding="utf-8",
    )
    (repo / "specs" / "ModelB.cfg").write_text(
        "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n",
        encoding="utf-8",
    )
    _commit_all(repo, "Initial models")


class InitExistingFilesTests(unittest.TestCase):
    """init leaves the files a repository already has as it found them."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.agents = self.repo / "AGENTS.md"

    def _init(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _run_kit(["init", str(self.repo), *args])

    def _files(self) -> List[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))

    def _assert_refused(self, *expected: str) -> None:
        before = self._files()
        for args in ((), ("--force",)):
            proc = self._init(*args)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertTrue(proc.stderr.startswith("error: "), proc.stderr)
            for text in expected:
                self.assertIn(text, proc.stderr)
        self.assertEqual(self._files(), before)

    def test_agents_md_link_inside_the_repo_stays_a_link(self) -> None:
        claude = self.repo / "CLAUDE.md"
        claude.write_text("# Mine\n", encoding="utf-8")
        self.agents.symlink_to("CLAUDE.md")
        proc = self._init("--with", "pbt")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(os.readlink(self.agents), "CLAUDE.md")
        text = claude.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Mine\n\n" + kit.AGENTS_BEGIN_MARKER), text)

    def test_agents_md_link_out_of_the_repo_is_refused(self) -> None:
        shared = self.root / "shared.md"
        shared.write_text("# Shared\n", encoding="utf-8")
        self.agents.symlink_to(shared)
        self._assert_refused(str(self.agents), str(shared))
        self.assertTrue(self.agents.is_symlink())
        self.assertEqual(shared.read_text(encoding="utf-8"), "# Shared\n")

    def test_agents_md_keeps_its_line_endings(self) -> None:
        for own in (b"# Mine\r\n\r\nrule\r\n", b"# Mine\r\nno end", b"# Mine\nrule\n"):
            with self.subTest(own=own):
                self.agents.write_bytes(own)
                self.assertEqual(
                    self._init("--with", "pbt", "--no-skills", "--force").returncode, 0
                )
                first = self.agents.read_bytes()
                self.assertTrue(first.startswith(own), first[:60])
                before_block = first.split(kit.AGENTS_BEGIN_MARKER.encode())[0]
                self.assertEqual(before_block.splitlines()[-1], b"")
                self.assertEqual(
                    first.count(b"\r\n"), first.count(b"\n") if b"\r" in own else 0
                )
                self.assertEqual(
                    self._init("--with", "pbt", "--no-skills", "--force").returncode, 0
                )
                self.assertEqual(self.agents.read_bytes(), first)
                self.assertEqual(
                    self._init("--with", "verify", "--no-skills", "--force").returncode,
                    0,
                )
                third = self.agents.read_bytes()
                self.assertNotEqual(third, first)
                self.assertTrue(third.startswith(own), third[:60])
                self.assertEqual(
                    third.count(b"\r\n"), third.count(b"\n") if b"\r" in own else 0
                )

    def test_written_files_have_normal_permissions(self) -> None:
        self.agents.write_text("# Mine\n", encoding="utf-8")
        self.agents.chmod(0o664)
        old_umask = os.umask(0o027)
        self.addCleanup(os.umask, old_umask)
        self.assertEqual(self._init("--no-skills").returncode, 0)
        manifest = self.repo / "tools" / "tla" / ".vendor-manifest.json"
        self.assertEqual(self.agents.stat().st_mode & 0o777, 0o664)
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o640)

    def test_unreadable_agents_md_is_refused(self) -> None:
        self.agents.write_bytes("# Caf\u00e9\n".encode("latin-1"))
        self._assert_refused(str(self.agents), "utf-8")

    def test_a_file_or_broken_link_in_the_way_is_refused_before_any_write(self) -> None:
        for name in (".claude", ".agents", ".github", "tools"):
            for broken_link in (False, True):
                with self.subTest(name=name, broken_link=broken_link):
                    blocker = self.repo / name
                    if broken_link:
                        blocker.symlink_to("nowhere")
                    else:
                        blocker.write_text("x", encoding="utf-8")
                    self._assert_refused(f"Not a directory: {blocker}")
                    blocker.unlink()

    def test_install_skills_refuses_a_broken_skills_link(self) -> None:
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "skills").symlink_to("../nowhere")
        before = self._files()
        proc = _run_kit(["install-skills", "--project", str(self.repo)])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error: Not a directory: ", proc.stderr)
        self.assertEqual(self._files(), before)


class InitUpgradeTests(unittest.TestCase):
    """`init --force` without a choice refreshes what is there and adds nothing."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        _init_git_repo(self.repo)

    def _init(self, *args: str, repo: Optional[Path] = None) -> Dict[str, Any]:
        proc = _run_kit(["init", str(repo or self.repo), *args, "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload: Dict[str, Any] = json.loads(proc.stdout)
        return payload

    def _files(self) -> Dict[str, bytes]:
        return {
            str(p.relative_to(self.repo)): p.read_bytes()
            for p in self.repo.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(self.repo).parts
        }

    def test_an_upgrade_keeps_the_layers_hosts_and_options(self) -> None:
        cases = {
            ("--with", "pbt,guardrails"): ".claude/skills/correct/SKILL.md",
            ("--host", "cursor"): ".cursor/skills/statechart/SKILL.md",
            ("--host", "claude", "--with", "tla"): "tools/tla/kit.py",
            ("--no-skills", "--no-workflow", "--with", "tla"): "tools/tla/kit.py",
            (): ".github/workflows/tla.yml",
        }
        for number, (choice, sample) in enumerate(cases.items()):
            with self.subTest(choice):
                self.repo = self.root / f"repo-{number}"
                self.repo.mkdir()
                self._init(*choice)
                before = self._files()
                (self.repo / sample).write_text("old release\n", encoding="utf-8")
                self._init("--force")
                after = self._files()
                self.assertEqual(sorted(after), sorted(before))
                self.assertEqual(after, before)

    def test_a_choice_still_adds_layers_and_hosts(self) -> None:
        self._init("--with", "pbt", "--host", "claude")
        added = self._init("--force", "--with", "all")
        self.assertEqual(added["effective_layers"], list(kit.ALL_LAYERS))
        self.assertTrue((self.repo / "tools" / "tla" / "kit.py").is_file())
        self.assertTrue((self.repo / ".claude/skills/correct/SKILL.md").is_file())
        self.assertFalse((self.repo / ".agents").exists())
        self._init("--force", "--host", "cursor")
        self.assertTrue((self.repo / ".cursor/skills/correct/SKILL.md").is_file())

    def test_init_without_force_still_means_all_layers(self) -> None:
        self._init("--with", "guardrails", "--no-skills")
        self.assertEqual(self._init()["layers"], list(kit.ALL_LAYERS))
        self.assertTrue((self.repo / ".claude/skills/correct/SKILL.md").is_file())

    def test_a_host_adds_skills_to_a_repo_that_had_none(self) -> None:
        self._init("--with", "guardrails", "--no-skills")
        self._init("--force", "--host", "claude")
        self.assertTrue((self.repo / ".claude/skills/correct/SKILL.md").is_file())
        self.assertFalse((self.repo / "tools").exists())

    def test_force_in_a_repo_without_the_kit_installs_everything(self) -> None:
        self.assertEqual(self._init("--force")["layers"], list(kit.ALL_LAYERS))
        self.assertTrue((self.repo / ".claude/skills/correct/SKILL.md").is_file())
        self.assertTrue((self.repo / ".github/workflows/tla.yml").is_file())

    def test_force_finishes_an_install_that_was_interrupted(self) -> None:
        """`init` writes the AGENTS.md block last, so without it nobody chose this."""
        self._init("--with", "tla", "--host", "claude", "--no-workflow")
        (self.repo / "AGENTS.md").write_text("# My own notes\n", encoding="utf-8")
        self.assertEqual(self._init("--force")["layers"], list(kit.ALL_LAYERS))
        self.assertTrue((self.repo / ".agents/skills/correct/SKILL.md").is_file())
        self.assertTrue((self.repo / ".github/workflows/tla.yml").is_file())

    def test_an_upgrade_from_tla_agent_kit_keeps_to_tla(self) -> None:
        self._init("--with", "tla")
        (self.repo / "AGENTS.md").write_text(
            f"{kit.LEGACY_AGENTS_BEGIN_MARKER}\n{kit.LEGACY_AGENTS_END_MARKER}\n"
        )
        self.assertEqual(self._init("--force")["layers"], ["tla"])

    def test_an_upgrade_puts_back_a_skill_that_got_lost(self) -> None:
        self._init("--with", "pbt", "--host", "claude")
        shutil.rmtree(self.repo / ".claude")
        self.assertEqual(self._init("--force")["layers"], ["pbt"])
        skill = self.repo / ".claude/skills/property-based-testing/SKILL.md"
        self.assertTrue(skill.is_file())

    def test_an_upgrade_replaces_a_broken_link_to_the_workflow(self) -> None:
        self._init("--with", "tla")
        workflow = self.repo / ".github/workflows/tla.yml"
        workflow.unlink()
        workflow.symlink_to("gone.yml")
        self._init("--force")
        self.assertTrue(workflow.is_file())

    def test_replace_without_a_choice_means_all_layers(self) -> None:
        self._init("--with", "pbt")
        replaced = self._init("--force", "--replace")
        self.assertEqual(replaced["layers"], list(kit.ALL_LAYERS))

    def test_tla_in_a_folder_of_a_repo_is_refused_before_any_write(self) -> None:
        """GitHub reads workflows from the top folder only, and verify needs it too."""
        folder = self.repo / "packages" / "app"
        folder.mkdir(parents=True)
        for args in ((), ("--with", "tla"), ("--no-workflow",)):
            with self.subTest(args):
                proc = _run_kit(["init", str(folder), *args])
                self.assertEqual(proc.returncode, 1, proc.stdout)
                self.assertIn(f"inside the Git repository {self.repo}.", proc.stderr)
                self.assertEqual(list(folder.iterdir()), [])
        self._init("--with", "pbt", repo=folder)
        nested = self.repo / "nested"
        _init_git_repo(nested)
        self._init("--with", "tla", repo=nested)

    def test_a_folder_without_git_is_told_to_run_git_init(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIn("git init", " ".join(self._init(repo=plain)["next_steps"]))
        self.assertNotIn("git init", " ".join(self._init()["next_steps"]))


class DoctorReportTests(unittest.TestCase):
    """Each line of the report is about its own tool, whichever one fails."""

    def _doctor(
        self, *args: str, java: bool, jar: str
    ) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
        with tempfile.TemporaryDirectory() as raw_tmp:
            home = Path(raw_tmp)
            candidates: List[str] = []
            if java:
                fake = home / "java"
                fake.write_text("#!/bin/sh\necho 'openjdk version \"21.0.1\"' >&2\n")
                fake.chmod(0o755)
                candidates.append(str(fake))
            env = {"HOME": raw_tmp, "PATH": "/usr/bin:/bin"}
            version, _, _ = run_tlc.resolve_locked_release()
            cached = run_tlc.default_cache_jar_path(version, env=env, home=home)
            if jar == "damaged":
                cached.parent.mkdir(parents=True)
                cached.write_bytes(b"not the pinned jar")
            download = mock.Mock(side_effect=RuntimeError("Failed to download"))
            outputs = []
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.multiple(
                    run_tlc,
                    _candidate_java_paths=lambda env, home: candidates,
                    STANDARD_JAR_PATHS=(),
                    fetch_tlc_jar=download,
                ),
                mock.patch.object(Path, "home", return_value=home),
            ):
                for extra in ((), ("--json",)):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = kit.main(["doctor", *args, *extra])
                    outputs.append(out.getvalue())
        lines = {
            line.split("] ", 1)[1].split(":", 1)[0]: line.strip()
            for line in outputs[0].splitlines()
            if "] " in line
        }
        return code, lines, json.loads(outputs[1])

    def test_a_jar_problem_is_not_reported_as_a_java_problem(self) -> None:
        for args, jar in ((("--fetch",), ""), ((), ""), ((), "damaged")):
            with self.subTest(args=args, jar=jar):
                code, lines, payload = self._doctor(*args, java=True, jar=jar)
                self.assertEqual(code, 1)
                self.assertEqual(lines["java"], '[OK] java: openjdk version "21.0.1"')
                self.assertIn("[FAIL] tla2tools.jar: ", lines["tla2tools.jar"])
                self.assertIn("(verified=False)", lines["tla2tools.jar"])
                self.assertEqual(
                    payload["java"],
                    {"ok": True, "version": 'openjdk version "21.0.1"', "error": None},
                )

    def test_a_java_problem_is_not_reported_as_a_jar_problem(self) -> None:
        code, lines, payload = self._doctor(java=False, jar="damaged")
        self.assertEqual(code, 1)
        self.assertEqual(lines["java"], "[FAIL] java: java executable was not found.")
        self.assertEqual(
            lines["tla2tools.jar"],
            "[FAIL] tla2tools.jar: not checked, because java does not work",
        )
        self.assertEqual(
            payload["java"],
            {"ok": False, "version": None, "error": "java executable was not found."},
        )


class KitDemoAndLockTests(unittest.TestCase):
    def setUp(self) -> None:
        _require_verified_tlc(self)

    def test_demo_all_passes_baseline_and_catches_all_mutations(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("node executable is not available")

        proc = _run_kit(["demo", "--example", "all", "--offline", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "pass")
        examples = {item["example"]: item for item in payload["examples"]}
        self.assertEqual(
            set(examples.keys()),
            {"atomic-file-lock", "service-reload-rollback", "redactor-pbt"},
        )
        for name, report in examples.items():
            with self.subTest(example=name):
                self.assertEqual(report["status"], "pass")
                baseline = report["baseline"]
                self.assertTrue(baseline["test_ok"])
                self.assertEqual(baseline["test_returncode"], 0)
                mutations = report["mutations"]
                self.assertGreaterEqual(len(mutations), 1)
                if report.get("kind") == "pbt":
                    for mut in mutations:
                        self.assertTrue(mut["ok"], mut["failures"])
                        self.assertNotEqual(mut["test_returncode"], 0)
                else:
                    self.assertTrue(baseline["tlc_ok"])
                    self.assertEqual(baseline["dead_actions"], [])
                    for mut in mutations:
                        self.assertTrue(mut["ok"], mut["failures"])
                        self.assertEqual(mut["actual_status"], "violation")
                        self.assertEqual(
                            mut["violated_invariant"], mut["expected_invariant"]
                        )
                        self.assertTrue(mut["chart_written"])
                        self.assertNotEqual(mut["test_returncode"], 0)

    def test_demo_does_not_depend_on_color_settings(self) -> None:
        """Python 3.14 colors unittest output, which hid the failed test from the demo."""
        colors = {"FORCE_COLOR": "1", "PYTHON_COLORS": "1", "CLICOLOR_FORCE": "1"}
        with mock.patch.dict(os.environ, colors):
            show = "import os; print([k for k in os.environ if 'COLOR' in k])"
            result = kit._run_test_cmd([sys.executable, "-c", show], REPO_ROOT)
            self.assertEqual(result["stdout"].strip(), "['NO_COLOR']")
            proc = _run_kit(["demo", "--example", "redactor-pbt"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_lock_check_passes_on_repo_root(self) -> None:
        proc = _run_kit(["lock", "--repo", str(REPO_ROOT), "--check", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "in_sync")
        self.assertEqual(payload["models_count"], 2)
        self.assertEqual(payload["diffs"], [])

    def test_cfg_text_keeps_every_token_and_drops_layout(self) -> None:
        cases = {
            "layout and comments": (
                'CONSTANT\n  A=1 \\* note (* open\n(* x (* " *) VIEW V *) B <- C (*) y *)',
                "CONSTANT A = 1 B <- C",
            ),
            "strings are kept whole": (
                'W = {"w 1",\n "w  1","(*a*)", "b \\\\* c"}',
                'W = { "w 1" , "w  1" , "(*a*)" , "b \\\\* c" }',
            ),
            "operators before a star": ("/\\* A \\/\\* B\n//\\* C", "/\\ * A \\/ //"),
            # TLC 1.7.4 silently stops reading at either of these.
            "odd spaces are tokens": ("A \f B \u00a0 C", "A \f B \u00a0 C"),
        }
        with tempfile.TemporaryDirectory(prefix="tla-cfg-text-") as td:
            for label, (text, expected) in cases.items():
                with self.subTest(label):
                    cfg = Path(td) / "M.cfg"
                    cfg.write_text(text, encoding="utf-8")
                    self.assertEqual(kit.normalized_cfg(cfg), expected)

    def test_cfg_invariants_are_read_the_way_tlc_reads_them(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-cfg-invariants-") as td:
            cfg = Path(td) / "M.cfg"
            cfg.write_text(
                "SPECIFICATION Spec INVARIANT B\nINVARIANTS A\n  B \\* C\n"
                "(* (* x *) INVARIANT Gone *)\nPROPERTY Live\n"
                "CONSTANT W = <1>INVARIANT Gone <- Other\n",
                encoding="utf-8",
            )
            self.assertEqual(kit.parse_cfg_invariants(cfg), ["A", "B"])

    def test_lock_pins_cfg_text_and_accepts_older_locks(self) -> None:
        def edit(repo: Path, rel: str, old: str, new: str) -> None:
            path = repo / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(old, text)
            path.write_text(text.replace(old, new), encoding="utf-8")

        def verify(repo: Path) -> Any:
            _commit_all(repo, "Edit")
            proc = _run_kit(["verify", "--repo", str(repo), "--json"])
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["tlc"]["status"], "pass", proc.stdout)
            return proc.returncode, payload["lock"]

        cfg, spec = "specs/ModelA.cfg", "specs/ModelA.tla"
        with tempfile.TemporaryDirectory(prefix="tla-lock-settings-") as td:
            base = Path(td) / "base"
            _create_two_model_repo(base)
            edit(base, spec, "VARIABLE state\n", "CONSTANT Cap\nVARIABLE state\n")
            edit(base, spec, "====\n", "Stays == [][SafeState]_state\n====\n")
            with (base / cfg).open("a", encoding="utf-8") as handle:
                handle.write("CONSTANTS\n  Cap = 2 \\* bound\nPROPERTIES Stays\n")
            proc = _run_kit(["lock", "--repo", str(base), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            lock = json.loads((base / "tla.lock.json").read_text(encoding="utf-8"))
            self.assertEqual(lock["schema_version"], 1)
            locked = lock["models"][spec]["cfg_text"]
            self.assertTrue(
                locked.endswith("CONSTANTS Cap = 2 PROPERTIES Stays"), locked
            )

            for label, old, new, code in (
                ("property", "PROPERTIES Stays\n", "", 2),
                ("constant", "Cap = 2", "Cap = 1", 2),
                ("deadlock", "Stays", "Stays CHECK_DEADLOCK FALSE", 2),
                ("layout only", "2 \\* bound\n", "2 (* note *) ", 0),
            ):
                with self.subTest(label):
                    repo = Path(td) / label
                    shutil.copytree(base, repo)
                    edit(repo, cfg, old, new)
                    got, report = verify(repo)
                    self.assertEqual(got, code, report)
                    self.assertEqual(
                        list(report["changed_cfgs"]), [spec] if code else []
                    )

            # A lock from 0.2.0 still verifies, with a warning per model.
            for entry in lock["models"].values():
                del entry["cfg_text"]
            (base / "tla.lock.json").write_text(json.dumps(lock), encoding="utf-8")
            code, report = verify(base)
            self.assertEqual((code, len(report["warnings"])), (0, 2), report)
            lock["models"][spec]["cfg_text"] = 1
            (base / "tla.lock.json").write_text(json.dumps(lock), encoding="utf-8")
            self.assertEqual(verify(base)[0], 1)

    def test_lock_and_verify_pass_the_timeout_on_to_tlc(self) -> None:
        stopped = {"status": "error", "error_summary": "stopped here"}
        for command in ("lock", "verify"):
            for flags, seconds in (([], 60), (["--timeout", "300"], 300)):
                with self.subTest(command=command, flags=flags):
                    with (
                        tempfile.TemporaryDirectory() as td,
                        mock.patch.object(
                            kit.run_tlc, "run_all_models", return_value=stopped
                        ) as run,
                        mock.patch("sys.stdout"),
                        mock.patch("sys.stderr"),
                    ):
                        code = kit.main([command, "--repo", td, *flags])
                    self.assertEqual(code, 1)
                    self.assertEqual(run.call_args.kwargs["timeout"], seconds)
            proc = _run_kit([command, "--timeout", "601"])
            self.assertEqual(proc.returncode, 1)
            self.assertIn("timeout must be between 1 and 600", proc.stderr)

    def test_a_string_cannot_hide_a_violated_invariant(self) -> None:
        # TLC 1.7.4 passes all of these. It stops at the first two strings, and the last
        # one runs from the backtick to the apostrophe.
        for before, after in (
            ('CONSTANTS\n"`"\n', ""),
            ('CONSTANTS\n"\\*"\n', ""),
            ('CONSTANT W = "`"\n', 'CONSTANT V = "\'"\n'),
        ):
            with self.subTest(before), tempfile.TemporaryDirectory() as td:
                repo = Path(td) / "repo"
                _create_two_model_repo(repo)
                spec, cfg = repo / "specs/ModelA.tla", repo / "specs/ModelA.cfg"
                text = spec.read_text(encoding="utf-8")
                if after:
                    text = text.replace("VARIABLE", "CONSTANT W\nVARIABLE", 1)
                spec.write_text(
                    text.replace("====\n", "Broken == FALSE\n====\n"), encoding="utf-8"
                )
                with cfg.open("a", encoding="utf-8") as handle:
                    handle.write(f"{before}INVARIANT Broken\n{after}")
                _commit_all(repo, "Hide an invariant")
                locked = _run_kit(["lock", "--repo", str(repo), "--json"])
                self.assertNotEqual(locked.returncode, 0, locked.stdout)
                self.assertFalse((repo / "tla.lock.json").exists())
                checked = _run_kit(["verify", "--repo", str(repo), "--json"])
                self.assertNotEqual(checked.returncode, 0, checked.stdout)
                self.assertIn("ModelA.cfg line", checked.stdout)

    def test_verify_reads_file_names_that_are_not_utf_8(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-names-") as td:
            repo = Path(td) / "repo"
            _create_two_model_repo(repo)
            blob = _git(repo, "hash-object", "-w", "src/a.py")
            subprocess.run(
                ["git", "-C", str(repo), "update-index", "-z", "--index-info"],
                input=f"100644 {blob}\tdocs/caf".encode() + b"\xe9.txt\0",
                check=True,
            )
            _git(repo, "commit", "-m", "Add a Latin-1 file name")
            proc = _run_kit(["verify", "--repo", str(repo), "--allow-missing-lock"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr[-300:])
            # macOS cannot store such a name in a folder, so a stand-in for Git lists it.
            stub = Path(td) / "bin" / "git"
            stub.parent.mkdir()
            stub.write_text("#!/bin/sh\nprintf 'caf\\351.txt\\0b.tla\\0'\n", "utf-8")
            stub.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{stub.parent}:/usr/bin:/bin"}):
                self.assertEqual(kit._find_untracked_tla_files(repo, []), ["b.tla"])

    def test_lock_enforcement_catches_delete_action_invariant_and_unregistered(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-lock-enforce-") as td:
            base_repo = Path(td) / "base"
            _create_two_model_repo(base_repo)

            # Generate lockfile and verify baseline passes.
            proc_lock = _run_kit(["lock", "--repo", str(base_repo), "--json"])
            self.assertEqual(
                proc_lock.returncode, 0, proc_lock.stdout + proc_lock.stderr
            )
            _commit_all(base_repo, "Add tla.lock.json")

            proc_ok = _run_kit(
                ["verify", "--repo", str(base_repo), "--require-lock", "--json"]
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            self.assertEqual(json.loads(proc_ok.stdout)["status"], "pass")

            # 1. Deleting BOTH ModelB.tla and ModelB.cfg while ModelA stays intact.
            repo_del = Path(td) / "deleted-model"
            shutil.copytree(base_repo, repo_del)
            _git(repo_del, "rm", "specs/ModelB.tla", "specs/ModelB.cfg")
            _git(repo_del, "commit", "-m", "Delete ModelB pair")
            proc_del = _run_kit(["verify", "--repo", str(repo_del), "--json"])
            self.assertEqual(proc_del.returncode, 2, proc_del.stdout + proc_del.stderr)
            payload_del = json.loads(proc_del.stdout)
            self.assertEqual(payload_del["drift"]["status"], "in_sync")
            self.assertEqual(payload_del["tlc"]["status"], "pass")
            self.assertEqual(payload_del["lock"]["status"], "drift")
            self.assertEqual(
                payload_del["lock"]["deleted_models"], ["specs/ModelB.tla"]
            )

            # 2. Removing an action from Next while TLC still passes with 0 dead actions.
            repo_act = Path(td) / "dropped-action"
            shutil.copytree(base_repo, repo_act)
            model_a = repo_act / "specs" / "ModelA.tla"
            model_a.write_text(
                model_a.read_text(encoding="utf-8").replace(
                    "Next == GoDone \\/ Bounce \\/ Done",
                    "Next == GoDone \\/ Done",
                ),
                encoding="utf-8",
            )
            _commit_all(repo_act, "Drop Bounce action from Next")
            proc_act = _run_kit(["verify", "--repo", str(repo_act), "--json"])
            self.assertEqual(proc_act.returncode, 2, proc_act.stdout + proc_act.stderr)
            payload_act = json.loads(proc_act.stdout)
            self.assertEqual(payload_act["drift"]["status"], "in_sync")
            self.assertEqual(payload_act["tlc"]["status"], "pass")
            self.assertEqual(payload_act["lock"]["status"], "drift")
            self.assertEqual(
                payload_act["lock"]["missing_actions"],
                {"specs/ModelA.tla": ["ModelA.Bounce"]},
            )

            # 3. Removing an INVARIANT from .cfg.
            repo_inv = Path(td) / "dropped-invariant"
            shutil.copytree(base_repo, repo_inv)
            cfg_a = repo_inv / "specs" / "ModelA.cfg"
            cfg_a.write_text(
                "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n",
                encoding="utf-8",
            )
            _commit_all(repo_inv, "Drop SafeState invariant from cfg")
            proc_inv = _run_kit(["verify", "--repo", str(repo_inv), "--json"])
            self.assertEqual(proc_inv.returncode, 2, proc_inv.stdout + proc_inv.stderr)
            payload_inv = json.loads(proc_inv.stdout)
            self.assertEqual(payload_inv["drift"]["status"], "in_sync")
            self.assertEqual(payload_inv["tlc"]["status"], "pass")
            self.assertEqual(payload_inv["lock"]["status"], "drift")
            self.assertEqual(
                payload_inv["lock"]["missing_invariants"],
                {"specs/ModelA.tla": ["SafeState"]},
            )

            # 4. Adding an unregistered model pair without updating tla.lock.json.
            repo_unreg = Path(td) / "unregistered-model"
            shutil.copytree(base_repo, repo_unreg)
            (repo_unreg / "src" / "c.py").write_text("X = 1\n", encoding="utf-8")
            (repo_unreg / "specs" / "ModelC.tla").write_text(
                "---- MODULE ModelC ----\n"
                "\\* @covers: src/c.py\n"
                "VARIABLE c\n"
                "TypeOK == c \\in {0, 1}\n"
                "Init == c = 0\n"
                "\\* src/c.py:1\n"
                "Step == c = 0 /\\ c' = 1\n"
                "Done == c = 1 /\\ UNCHANGED c\n"
                "Next == Step \\/ Done\n"
                "Spec == Init /\\ [][Next]_c\n"
                "====\n",
                encoding="utf-8",
            )
            (repo_unreg / "specs" / "ModelC.cfg").write_text(
                "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n",
                encoding="utf-8",
            )
            _commit_all(repo_unreg, "Add unregistered ModelC")
            proc_unreg = _run_kit(["verify", "--repo", str(repo_unreg), "--json"])
            self.assertEqual(
                proc_unreg.returncode, 2, proc_unreg.stdout + proc_unreg.stderr
            )
            payload_unreg = json.loads(proc_unreg.stdout)
            self.assertEqual(payload_unreg["drift"]["status"], "in_sync")
            self.assertEqual(payload_unreg["tlc"]["status"], "pass")
            self.assertEqual(payload_unreg["lock"]["status"], "drift")
            self.assertEqual(
                payload_unreg["lock"]["unregistered_models"], ["specs/ModelC.tla"]
            )

            # 5. Deleting tla.lock.json fails closed by default (exit 2),
            #    while --allow-missing-lock opts out explicitly (exit 0).
            repo_missing_lock = Path(td) / "missing-lock"
            shutil.copytree(base_repo, repo_missing_lock)
            (repo_missing_lock / "tla.lock.json").unlink()
            _commit_all(repo_missing_lock, "Delete tla.lock.json")
            proc_missing = _run_kit(
                ["verify", "--repo", str(repo_missing_lock), "--json"]
            )
            self.assertEqual(
                proc_missing.returncode, 2, proc_missing.stdout + proc_missing.stderr
            )
            payload_missing = json.loads(proc_missing.stdout)
            self.assertEqual(payload_missing["lock"]["status"], "missing")

            proc_opt_out = _run_kit(
                [
                    "verify",
                    "--repo",
                    str(repo_missing_lock),
                    "--allow-missing-lock",
                    "--json",
                ]
            )
            self.assertEqual(
                proc_opt_out.returncode, 0, proc_opt_out.stdout + proc_opt_out.stderr
            )
            self.assertEqual(
                json.loads(proc_opt_out.stdout)["lock"]["status"], "skipped"
            )

            # 6. Malformed tla.lock.json entries fail closed with exit 1.
            for label, bad_lock in (
                (
                    "non-list-actions",
                    {
                        "schema_version": 1,
                        "helper_modules": [],
                        "models": {
                            "specs/ModelA.tla": {
                                "cfg": "specs/ModelA.cfg",
                                "invariants": ["TypeOK"],
                                "actions": "invalid",
                            }
                        },
                    },
                ),
                (
                    "non-list-invariants",
                    {
                        "schema_version": 1,
                        "helper_modules": [],
                        "models": {
                            "specs/ModelA.tla": {
                                "cfg": "specs/ModelA.cfg",
                                "invariants": 42,
                                "actions": ["ModelA.Init"],
                            }
                        },
                    },
                ),
                (
                    "wrong-schema-version",
                    {
                        "schema_version": 2,
                        "helper_modules": [],
                        "models": {
                            "specs/ModelA.tla": {
                                "cfg": "specs/ModelA.cfg",
                                "invariants": ["TypeOK"],
                                "actions": ["ModelA.Init"],
                            }
                        },
                    },
                ),
            ):
                repo_bad = Path(td) / f"malformed-{label}"
                shutil.copytree(base_repo, repo_bad)
                (repo_bad / "tla.lock.json").write_text(
                    json.dumps(bad_lock, indent=2) + "\n", encoding="utf-8"
                )
                proc_bad = _run_kit(["verify", "--repo", str(repo_bad), "--json"])
                self.assertEqual(
                    proc_bad.returncode,
                    1,
                    f"{label}: {proc_bad.stdout}{proc_bad.stderr}",
                )
                payload_bad = json.loads(proc_bad.stdout)
                self.assertEqual(payload_bad["lock"]["status"], "error")


class KitInitAndPostDeleteE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        _require_verified_tlc(self)

    def _run_vendored_lifecycle(
        self,
        repo: Path,
        covered_rel: str,
        spec_rel: str,
        code_comment: str,
        spec_predicate: str,
    ) -> None:
        vendored_kit = repo / "tools" / "tla" / "kit.py"

        proc_vv = _run_kit(["verify-vendor", "--json"], script=vendored_kit, cwd=repo)
        self.assertEqual(proc_vv.returncode, 0, proc_vv.stdout + proc_vv.stderr)
        self.assertEqual(json.loads(proc_vv.stdout)["status"], "pass")

        _git(repo, "add", "-A")
        proc_lock = _run_kit(["lock", "--json"], script=vendored_kit, cwd=repo)
        self.assertEqual(proc_lock.returncode, 0, proc_lock.stdout + proc_lock.stderr)
        self.assertEqual(json.loads(proc_lock.stdout)["status"], "written")

        _commit_all(repo, "Adopt tla-agent-kit")

        proc_base = _run_kit(["verify", "--json"], script=vendored_kit, cwd=repo)
        self.assertEqual(proc_base.returncode, 0, proc_base.stdout + proc_base.stderr)
        self.assertEqual(json.loads(proc_base.stdout)["status"], "pass")

        # Code-only PR touching covered file must exit 2.
        _git(repo, "checkout", "-b", "feat/code-only")
        covered_path = repo / covered_rel
        covered_path.write_text(
            covered_path.read_text(encoding="utf-8") + f"\n{code_comment}\n",
            encoding="utf-8",
        )
        _commit_all(repo, "Modify covered code only")

        proc_pr_fail = _run_kit(
            ["verify", "--pr-base", "main", "--json"],
            script=vendored_kit,
            cwd=repo,
        )
        self.assertEqual(
            proc_pr_fail.returncode, 2, proc_pr_fail.stdout + proc_pr_fail.stderr
        )
        self.assertEqual(json.loads(proc_pr_fail.stdout)["drift"]["status"], "failed")

        # Substantive spec edit makes the PR pass.
        spec_path = repo / spec_rel
        spec_text = spec_path.read_text(encoding="utf-8")
        updated_spec = spec_text.replace("\n====", f"\n{spec_predicate}\n\n====", 1)
        self.assertNotEqual(updated_spec, spec_text)
        spec_path.write_text(updated_spec, encoding="utf-8")
        _commit_all(repo, "Sync spec with code change")

        proc_pr_ok = _run_kit(
            ["verify", "--pr-base", "main", "--json"],
            script=vendored_kit,
            cwd=repo,
        )
        self.assertEqual(
            proc_pr_ok.returncode, 0, proc_pr_ok.stdout + proc_pr_ok.stderr
        )
        self.assertEqual(json.loads(proc_pr_ok.stdout)["status"], "pass")

        # Squash-merge to main must stay green.
        _git(repo, "checkout", "main")
        _git(repo, "merge", "--squash", "feat/code-only")
        _git(repo, "commit", "-m", "Squash merge PR")

        proc_main = _run_kit(["verify", "--json"], script=vendored_kit, cwd=repo)
        self.assertEqual(proc_main.returncode, 0, proc_main.stdout + proc_main.stderr)
        self.assertEqual(json.loads(proc_main.stdout)["status"], "pass")

    def test_init_and_post_delete_independence_python_and_node(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-e2e-adopt-") as td:
            root = Path(td)
            kit_copy = root / "kit-copy"
            shutil.copytree(
                REPO_ROOT,
                kit_copy,
                ignore=shutil.ignore_patterns(
                    ".git",
                    "__pycache__",
                    "*.pyc",
                    ".mypy_cache",
                    ".ruff_cache",
                    ".tmp",
                ),
            )

            py_repo = root / "py-repo"
            node_repo = root / "node-repo"
            _init_git_repo(py_repo)
            _init_git_repo(node_repo)

            # Seed Python target repo.
            py_ex = py_repo / "examples" / "atomic-file-lock"
            py_ex.mkdir(parents=True)
            for fname in (
                "lock.py",
                "test_lock.py",
                "AtomicFileLock.tla",
                "AtomicFileLock.cfg",
            ):
                shutil.copy2(
                    kit_copy / "examples" / "atomic-file-lock" / fname,
                    py_ex / fname,
                )

            # Seed Node target repo with pre-existing AGENTS.md to test append mode.
            node_ex = node_repo / "examples" / "service-reload-rollback"
            node_ex.mkdir(parents=True)
            for fname in (
                "reloader.mjs",
                "reloader.test.mjs",
                "ServiceReloadRollback.tla",
                "ServiceReloadRollback.cfg",
            ):
                shutil.copy2(
                    kit_copy / "examples" / "service-reload-rollback" / fname,
                    node_ex / fname,
                )
            (node_repo / "package.json").write_text(
                json.dumps(
                    {
                        "name": "adopt-e2e-node",
                        "private": True,
                        "type": "module",
                        "scripts": {
                            "verify:tla": "python3 -I tools/tla/kit.py verify --format text"
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            (node_repo / "AGENTS.md").write_text(
                "# Node Repo Guide\n\nKeep tests fast.\n", encoding="utf-8"
            )

            copy_kit_script = kit_copy / "tools" / "tla" / "kit.py"
            template_workflow_bytes = (
                kit_copy / "templates" / "workflows" / "tla.yml"
            ).read_bytes()

            # Init both repos from kit-copy.
            proc_py_init = _run_kit(
                ["init", str(py_repo), "--json"], script=copy_kit_script, cwd=kit_copy
            )
            self.assertEqual(
                proc_py_init.returncode, 0, proc_py_init.stdout + proc_py_init.stderr
            )
            py_init_data = json.loads(proc_py_init.stdout)
            self.assertEqual(py_init_data["agents_md"]["action"], "create")

            proc_node_init = _run_kit(
                ["init", str(node_repo), "--json"],
                script=copy_kit_script,
                cwd=kit_copy,
            )
            self.assertEqual(
                proc_node_init.returncode,
                0,
                proc_node_init.stdout + proc_node_init.stderr,
            )
            node_init_data = json.loads(proc_node_init.stdout)
            self.assertEqual(node_init_data["agents_md"]["action"], "append")
            node_agents = (node_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("# Node Repo Guide", node_agents)
            self.assertIn(kit.AGENTS_BEGIN_MARKER, node_agents)
            self.assertIn(kit.AGENTS_END_MARKER, node_agents)

            # Verify vendored layout, manifest, workflow, and dual skill folders.
            for target in (py_repo, node_repo):
                manifest = target / "tools" / "tla" / ".vendor-manifest.json"
                self.assertTrue(manifest.is_file())
                manifest_obj = json.loads(manifest.read_text(encoding="utf-8"))
                self.assertEqual(
                    sorted(manifest_obj["files"].keys()),
                    sorted((*kit.VENDOR_FILES, *kit.VENDOR_NOTICE_FILES)),
                )
                self.assertTrue((target / "tools" / "tla" / "LICENSE").is_file())
                self.assertTrue(
                    (target / "tools" / "tla" / "THIRD_PARTY_NOTICES.md").is_file()
                )
                self.assertEqual(
                    (target / ".github" / "workflows" / "tla.yml").read_bytes(),
                    template_workflow_bytes,
                )
                for skill_root in (
                    target / ".agents" / "skills",
                    target / ".claude" / "skills",
                ):
                    for skill_name in kit.SKILL_NAMES:
                        self.assertTrue(
                            (skill_root / skill_name / "SKILL.md").is_file()
                        )

            # Tool-only init (--no-skills) still bundles MIT LICENSE and THIRD_PARTY_NOTICES.md.
            no_skills_repo = Path(td) / "no-skills-repo"
            no_skills_repo.mkdir()
            proc_no_skills = _run_kit(
                ["init", str(no_skills_repo), "--no-skills", "--json"],
                script=copy_kit_script,
                cwd=kit_copy,
            )
            self.assertEqual(
                proc_no_skills.returncode,
                0,
                proc_no_skills.stdout + proc_no_skills.stderr,
            )
            self.assertTrue((no_skills_repo / "tools" / "tla" / "LICENSE").is_file())
            self.assertTrue(
                (no_skills_repo / "tools" / "tla" / "THIRD_PARTY_NOTICES.md").is_file()
            )
            self.assertFalse((no_skills_repo / ".agents").exists())
            self.assertFalse((no_skills_repo / ".claude").exists())

            # Re-running init without --force must refuse overwrite (exit 1).
            proc_refuse = _run_kit(
                ["init", str(py_repo), "--json"], script=copy_kit_script, cwd=kit_copy
            )
            self.assertEqual(proc_refuse.returncode, 1, proc_refuse.stdout)
            refuse_data = json.loads(proc_refuse.stdout)
            self.assertEqual(refuse_data["status"], "error")
            self.assertGreater(len(refuse_data["conflicts"]), 0)

            # Re-running init with --force keeps AGENTS.md idempotent.
            proc_force = _run_kit(
                ["init", str(py_repo), "--force", "--json"],
                script=copy_kit_script,
                cwd=kit_copy,
            )
            self.assertEqual(
                proc_force.returncode, 0, proc_force.stdout + proc_force.stderr
            )
            force_data = json.loads(proc_force.stdout)
            self.assertEqual(force_data["agents_md"]["action"], "unchanged")
            py_agents = (py_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(py_agents.count(kit.AGENTS_BEGIN_MARKER), 1)
            self.assertEqual(py_agents.count(kit.AGENTS_END_MARKER), 1)

            # Delete kit-copy completely to prove full post-delete independence.
            shutil.rmtree(kit_copy)
            self.assertFalse(kit_copy.exists())

            self._run_vendored_lifecycle(
                py_repo,
                "examples/atomic-file-lock/lock.py",
                "examples/atomic-file-lock/AtomicFileLock.tla",
                "# Code-only update for drift check.",
                "LockFree == ~lockHeld",
            )
            self._run_vendored_lifecycle(
                node_repo,
                "examples/service-reload-rollback/reloader.mjs",
                "examples/service-reload-rollback/ServiceReloadRollback.tla",
                "// Code-only update for drift check.",
                'IsSteady == phase = "steady"',
            )

            # Tampering with a vendored file must be caught by verify-vendor (exit 2).
            tampered = py_repo / "tools" / "tla" / "run_tlc.py"
            tampered.write_text(
                tampered.read_text(encoding="utf-8") + "\n# tampered\n",
                encoding="utf-8",
            )
            proc_tamper = _run_kit(
                ["verify-vendor", "--json"],
                script=py_repo / "tools" / "tla" / "kit.py",
                cwd=py_repo,
            )
            self.assertEqual(proc_tamper.returncode, 2, proc_tamper.stdout)
            tamper_data = json.loads(proc_tamper.stdout)
            self.assertEqual(tamper_data["status"], "drift")
            self.assertEqual(
                tamper_data["mismatches"][0]["path"], "tools/tla/run_tlc.py"
            )


class KitInstallSkillsTests(unittest.TestCase):
    def test_install_skills_project_default_cursor_user_symlink_and_refusal(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-install-skills-") as td:
            root = Path(td)

            # 1. Project-local default installs into .agents/skills and .claude/skills.
            proj = root / "project"
            proj.mkdir()
            proc_def = _run_kit(["install-skills", "--project", str(proj), "--json"])
            self.assertEqual(proc_def.returncode, 0, proc_def.stdout + proc_def.stderr)
            payload_def = json.loads(proc_def.stdout)
            self.assertEqual(payload_def["scope"], "project")
            self.assertEqual(len(payload_def["installed"]), len(kit.SKILL_NAMES) * 2)
            for rel_root in (".agents/skills", ".claude/skills"):
                for name in kit.SKILL_NAMES:
                    dst = proj / rel_root / name
                    self.assertTrue((dst / "SKILL.md").is_file())
                    self.assertFalse(dst.is_symlink())

            # 2. Overwrite refusal without --force, then succeeds with --force.
            proc_refuse = _run_kit(["install-skills", "--project", str(proj), "--json"])
            self.assertEqual(proc_refuse.returncode, 1, proc_refuse.stdout)
            self.assertEqual(json.loads(proc_refuse.stdout)["status"], "error")

            proc_force = _run_kit(
                ["install-skills", "--project", str(proj), "--force", "--json"]
            )
            self.assertEqual(
                proc_force.returncode, 0, proc_force.stdout + proc_force.stderr
            )

            # 3. --host cursor installs into .cursor/skills only.
            cursor_proj = root / "cursor-proj"
            cursor_proj.mkdir()
            proc_cur = _run_kit(
                [
                    "install-skills",
                    "--project",
                    str(cursor_proj),
                    "--host",
                    "cursor",
                    "--json",
                ]
            )
            self.assertEqual(proc_cur.returncode, 0, proc_cur.stdout + proc_cur.stderr)
            for name in kit.SKILL_NAMES:
                self.assertTrue(
                    (cursor_proj / ".cursor" / "skills" / name / "SKILL.md").is_file()
                )
            self.assertFalse((cursor_proj / ".agents").exists())
            self.assertFalse((cursor_proj / ".claude").exists())

            # 4. --user with isolated temp HOME never touches real HOME.
            fake_home = root / "fake-home"
            fake_home.mkdir()
            env_user = dict(os.environ)
            env_user["HOME"] = str(fake_home)
            proc_user = _run_kit(
                ["install-skills", "--user", "--host", "all", "--json"],
                env=env_user,
            )
            self.assertEqual(
                proc_user.returncode, 0, proc_user.stdout + proc_user.stderr
            )
            payload_user = json.loads(proc_user.stdout)
            self.assertEqual(payload_user["scope"], "user")
            for rel_root in (
                ".agents/skills",
                ".claude/skills",
                ".gemini/config/skills",
                ".cursor/skills",
            ):
                for name in kit.SKILL_NAMES:
                    self.assertTrue(
                        (fake_home / rel_root / name / "SKILL.md").is_file()
                    )

            # 5. --symlink installs symlinks pointing to source skill dirs.
            sym_proj = root / "sym-proj"
            sym_proj.mkdir()
            proc_sym = _run_kit(
                [
                    "install-skills",
                    "--project",
                    str(sym_proj),
                    "--host",
                    "codex",
                    "--symlink",
                    "--json",
                ]
            )
            self.assertEqual(proc_sym.returncode, 0, proc_sym.stdout + proc_sym.stderr)
            for name in kit.SKILL_NAMES:
                dst = sym_proj / ".agents" / "skills" / name
                self.assertTrue(dst.is_symlink())
                self.assertEqual(dst.resolve(), (REPO_ROOT / "skills" / name).resolve())

    def test_standalone_single_skill_copy_runs_statechart_cleanly(self) -> None:
        _require_verified_tlc(self)
        with tempfile.TemporaryDirectory(prefix="tla-standalone-skill-") as td:
            tmp = Path(td)
            standalone_skill = tmp / "statechart-only"
            shutil.copytree(REPO_ROOT / "skills" / "statechart", standalone_skill)

            # Copy only the example spec/cfg/view outside the kit repo.
            spec_dir = tmp / "work"
            spec_dir.mkdir()
            for fname in ("AtomicFileLock.tla", "AtomicFileLock.cfg", "view.json"):
                shutil.copy2(
                    REPO_ROOT / "examples" / "atomic-file-lock" / fname,
                    spec_dir / fname,
                )

            out_dir = tmp / "chart-out"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(standalone_skill / "scripts" / "statechart.py"),
                    str(spec_dir / "AtomicFileLock.tla"),
                    "--view",
                    str(spec_dir / "view.json"),
                    "--out",
                    str(out_dir),
                ],
                cwd=str(tmp),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["status"], "pass")
            self.assertTrue(summary["chart_written"])
            expected = (
                REPO_ROOT / "examples" / "atomic-file-lock" / "expected" / "chart.mmd"
            ).read_bytes()
            self.assertEqual((out_dir / "chart.mmd").read_bytes(), expected)

    def test_modular_with_layers_legacy_agents_migration_and_wrappers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="proof-kit-modular-") as td:
            root = Path(td)

            # 1. init --with pbt,guardrails skips tools/tla and workflow, installs only those 4 skills.
            pbt_repo = root / "pbt-only"
            pbt_repo.mkdir()
            proc_pbt = _run_kit(
                ["init", str(pbt_repo), "--with", "pbt,guardrails", "--json"]
            )
            self.assertEqual(proc_pbt.returncode, 0, proc_pbt.stdout + proc_pbt.stderr)
            pbt_data = json.loads(proc_pbt.stdout)
            self.assertEqual(pbt_data["layers"], ["pbt", "guardrails"])
            self.assertIsNone(pbt_data["vendored_dir"])
            self.assertIsNone(pbt_data["workflow"])
            self.assertFalse((pbt_repo / "tools" / "tla").exists())
            self.assertFalse((pbt_repo / ".github" / "workflows" / "tla.yml").exists())
            expected_pbt_skills = {
                "property-based-testing",
                "correct",
                "blast-radius",
                "hardening-blitz",
            }
            installed_agents = {
                p.name for p in (pbt_repo / ".agents" / "skills").iterdir()
            }
            self.assertEqual(installed_agents, expected_pbt_skills)
            agents_text = (pbt_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(kit.AGENTS_BEGIN_MARKER, agents_text)
            self.assertIn("property-based-testing", agents_text)
            self.assertIn("hardening-blitz", agents_text)
            self.assertNotIn("state-machine-audit", agents_text)

            # 2. Legacy <!-- tla-agent-kit:begin --> block migrates cleanly on init --force.
            legacy_repo = root / "legacy-repo"
            legacy_repo.mkdir()
            (legacy_repo / "AGENTS.md").write_text(
                "# Existing Guide\n\n"
                f"{kit.LEGACY_AGENTS_BEGIN_MARKER}\n"
                "Old tla-agent-kit block\n"
                f"{kit.LEGACY_AGENTS_END_MARKER}\n",
                encoding="utf-8",
            )
            proc_mig = _run_kit(
                [
                    "init",
                    str(legacy_repo),
                    "--with",
                    "tla",
                    "--force",
                    "--no-skills",
                    "--no-workflow",
                    "--json",
                ]
            )
            self.assertEqual(proc_mig.returncode, 0, proc_mig.stdout + proc_mig.stderr)
            mig_data = json.loads(proc_mig.stdout)
            self.assertEqual(mig_data["agents_md"]["action"], "update")
            migrated_text = (legacy_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("# Existing Guide", migrated_text)
            self.assertNotIn(kit.LEGACY_AGENTS_BEGIN_MARKER, migrated_text)
            self.assertEqual(migrated_text.count(kit.AGENTS_BEGIN_MARKER), 1)
            self.assertEqual(migrated_text.count(kit.AGENTS_END_MARKER), 1)

            # 3. install-skills --with verify installs only Layer 3 skills.
            verify_proj = root / "verify-proj"
            verify_proj.mkdir()
            proc_v = _run_kit(
                [
                    "install-skills",
                    "--project",
                    str(verify_proj),
                    "--with",
                    "verify",
                    "--host",
                    "codex",
                    "--json",
                ]
            )
            self.assertEqual(proc_v.returncode, 0, proc_v.stdout + proc_v.stderr)
            v_skills = {p.name for p in (verify_proj / ".agents" / "skills").iterdir()}
            self.assertEqual(
                v_skills,
                {"create-verification-skill", "maintain-verification-skill"},
            )

            # 4. Invalid --with layer exits 1 cleanly.
            for bad in ("bogus", "all,tla", ""):
                proc_bad = _run_kit(
                    [
                        "install-skills",
                        "--project",
                        str(verify_proj),
                        "--with",
                        bad,
                        "--json",
                    ]
                )
                self.assertEqual(
                    proc_bad.returncode, 1, proc_bad.stdout + proc_bad.stderr
                )
                self.assertEqual(json.loads(proc_bad.stdout)["status"], "error")

            # 5. Both bin/proof-kit and backwards-compatible bin/tla-kit work.
            for wrapper in ("bin/proof-kit", "bin/tla-kit"):
                proc_w = subprocess.run(
                    [str(REPO_ROOT / wrapper), "--help"],
                    cwd=str(REPO_ROOT),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(proc_w.returncode, 0, proc_w.stdout + proc_w.stderr)
                self.assertIn("proof-kit", proc_w.stdout)

    def test_council_fail_closed_regressions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="proof-kit-council-") as td:
            root = Path(td)

            # 1. Sequential additive init preserves earlier AGENTS.md layers; --replace narrows.
            add_repo = root / "additive"
            add_repo.mkdir()
            p1 = _run_kit(["init", str(add_repo), "--with", "tla", "--json"])
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            p2 = _run_kit(["init", str(add_repo), "--with", "pbt", "--json"])
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            add_agents = (add_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("state-machine-audit", add_agents)
            self.assertIn("property-based-testing", add_agents)

            p3 = _run_kit(
                [
                    "init",
                    str(add_repo),
                    "--with",
                    "pbt",
                    "--replace",
                    "--force",
                    "--json",
                ]
            )
            self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
            rep_agents = (add_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("property-based-testing", rep_agents)
            self.assertNotIn("state-machine-audit", rep_agents)

            # 2. --no-skills never writes "Installed skills" into AGENTS.md.
            ns_repo = root / "no-skills-pbt"
            ns_repo.mkdir()
            p_ns = _run_kit(
                ["init", str(ns_repo), "--with", "pbt", "--no-skills", "--json"]
            )
            self.assertEqual(p_ns.returncode, 0, p_ns.stdout + p_ns.stderr)
            ns_agents = (ns_repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertNotIn("Installed skills", ns_agents)
            self.assertIn("Skill bundles: none installed", ns_agents)

            # 3. verify-vendor passes when adopter has an unrelated skills/ dir,
            #    and fails closed (exit 2) when a required entry is deleted from manifest.
            adopter = root / "adopter-with-skills"
            (adopter / "skills" / "custom").mkdir(parents=True)
            (adopter / "skills" / "custom" / "SKILL.md").write_text(
                "# Custom skill\n", encoding="utf-8"
            )
            p_ad = _run_kit(["init", str(adopter), "--with", "tla", "--json"])
            self.assertEqual(p_ad.returncode, 0, p_ad.stdout + p_ad.stderr)
            adopter_kit = adopter / "tools" / "tla" / "kit.py"
            p_vv_ok = _run_kit(
                ["verify-vendor", "--json"], script=adopter_kit, cwd=adopter
            )
            self.assertEqual(p_vv_ok.returncode, 0, p_vv_ok.stdout + p_vv_ok.stderr)

            manifest_path = adopter / "tools" / "tla" / ".vendor-manifest.json"
            mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
            del mdata["files"]["run_tlc.py"]
            manifest_path.write_text(
                json.dumps(mdata, indent=2) + "\n", encoding="utf-8"
            )
            p_vv_missing = _run_kit(
                ["verify-vendor", "--json"], script=adopter_kit, cwd=adopter
            )
            self.assertEqual(
                p_vv_missing.returncode, 2, p_vv_missing.stdout + p_vv_missing.stderr
            )
            self.assertEqual(json.loads(p_vv_missing.stdout)["status"], "drift")

            # 4. Contradictory --require-lock and --allow-missing-lock exit 1.
            p_clash = _run_kit(
                [
                    "verify",
                    "--require-lock",
                    "--allow-missing-lock",
                    "--repo",
                    str(REPO_ROOT),
                ]
            )
            self.assertEqual(p_clash.returncode, 1, p_clash.stdout + p_clash.stderr)

            # 5. Syntax-error mutant and disabled generated test both fail demo (exit 2).
            kit_syn = root / "kit-syn"
            shutil.copytree(
                REPO_ROOT,
                kit_syn,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".tmp"),
            )
            pbt_mut = kit_syn / "examples" / "redactor-pbt" / "mutations.json"
            mut_obj = json.loads(pbt_mut.read_text(encoding="utf-8"))
            mut_obj["mutations"][0]["code_edits"][0]["replace"] = (
                "    syntax error here"
            )
            pbt_mut.write_text(json.dumps(mut_obj, indent=2) + "\n", encoding="utf-8")
            p_syn = _run_kit(
                ["demo", "--example", "redactor-pbt", "--json"],
                script=kit_syn / "tools" / "tla" / "kit.py",
                cwd=kit_syn,
            )
            self.assertEqual(p_syn.returncode, 2, p_syn.stdout + p_syn.stderr)
            syn_data = json.loads(p_syn.stdout)
            self.assertFalse(syn_data["examples"][0]["mutations"][0]["ok"])

            # TLA syntax-error code mutant also fails closed (cannot count as CAUGHT).
            _require_verified_tlc(self)
            tla_mut = kit_syn / "examples" / "atomic-file-lock" / "mutations.json"
            tla_obj = json.loads(tla_mut.read_text(encoding="utf-8"))
            tla_obj["mutations"][0]["code_edits"][0]["replace"] = "        syntax error"
            tla_mut.write_text(json.dumps(tla_obj, indent=2) + "\n", encoding="utf-8")
            p_tla_syn = _run_kit(
                ["demo", "--example", "atomic-file-lock", "--offline", "--json"],
                script=kit_syn / "tools" / "tla" / "kit.py",
                cwd=kit_syn,
            )
            self.assertEqual(
                p_tla_syn.returncode, 2, p_tla_syn.stdout + p_tla_syn.stderr
            )
            self.assertFalse(
                json.loads(p_tla_syn.stdout)["examples"][0]["mutations"][0]["ok"]
            )

            kit_dis = root / "kit-dis"
            shutil.copytree(
                REPO_ROOT,
                kit_dis,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".tmp"),
            )
            pbt_test = kit_dis / "examples" / "redactor-pbt" / "test_redactor_pbt.py"
            pbt_test.write_text(
                pbt_test.read_text(encoding="utf-8").replace(
                    "def test_property_no_secret_bytes_leak",
                    "def disabled_property_no_secret_bytes_leak",
                ),
                encoding="utf-8",
            )
            p_dis = _run_kit(
                ["demo", "--example", "redactor-pbt", "--json"],
                script=kit_dis / "tools" / "tla" / "kit.py",
                cwd=kit_dis,
            )
            self.assertEqual(p_dis.returncode, 2, p_dis.stdout + p_dis.stderr)
            dis_data = json.loads(p_dis.stdout)
            self.assertFalse(dis_data["examples"][0]["baseline"]["test_ok"])

            # 6. Untracked .tla/.cfg file fails verify closed (exit 2) instead of false PASS.
            _require_verified_tlc(self)
            untracked_repo = root / "untracked-tla"
            _create_two_model_repo(untracked_repo)
            self.assertEqual(
                _run_kit(["lock", "--repo", str(untracked_repo)]).returncode, 0
            )
            _commit_all(untracked_repo, "Add lock")
            (untracked_repo / "specs" / "Unstaged.tla").write_text(
                "---- MODULE Unstaged ----\nBROKEN SYNTAX\n====\n", encoding="utf-8"
            )
            p_un = _run_kit(["verify", "--repo", str(untracked_repo), "--json"])
            self.assertEqual(p_un.returncode, 2, p_un.stdout + p_un.stderr)
            un_data = json.loads(p_un.stdout)
            self.assertEqual(un_data["untracked_tla_files"], ["specs/Unstaged.tla"])


if __name__ == "__main__":
    unittest.main()
