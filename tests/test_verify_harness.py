"""Unit tests proving all six fail-closed invariants of templates/verify/verify_harness.py."""

from __future__ import annotations

import ast
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFY_DIR = REPO_ROOT / "templates" / "verify"
HARNESS_SCRIPT = VERIFY_DIR / "verify_harness.py"


def _load_harness() -> Any:
    if str(VERIFY_DIR) not in sys.path:
        sys.path.insert(0, str(VERIFY_DIR))
    return importlib.import_module("verify_harness")


vh: Any = _load_harness()


def _run_harness_cli(
    args: List[str],
    *,
    env: Optional[Dict[str, str]] = None,
    python_flags: Tuple[str, ...] = ("-I",),
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *python_flags, str(HARNESS_SCRIPT), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _pid_is_running(pid: int) -> bool:
    """Return True if pid is still executing (excluding reaped or zombie states)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    # On Linux containers whose PID 1 does not reap orphaned children, a killed
    # descendant remains a zombie (state Z) for which os.kill(pid, 0) succeeds.
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        try:
            stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        rparen = stat_text.rfind(")")
        if rparen != -1:
            fields = stat_text[rparen + 1 :].split()
            if fields and fields[0] in ("Z", "X", "x"):
                return False
        return True

    proc = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return False
    state = proc.stdout.strip()
    return bool(state) and not state.startswith("Z")


class VerifyHarnessInvariantsTests(unittest.TestCase):
    def test_invariant_1_immutable_evidence_dir_and_exclusive_writes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vh-inv1-") as td:
            root = Path(td).resolve()
            isolated_tmp = root / "isolated-tmp"
            isolated_tmp.mkdir()
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(root),
                "TMPDIR": str(isolated_tmp),
            }

            # 1a. Non-empty evidence dir exits 2 BEFORE creating any scratch dir.
            non_empty = root / "non-empty"
            non_empty.mkdir()
            (non_empty / "prior.txt").write_text("keep\n", encoding="utf-8")
            proc_ne = _run_harness_cli(
                ["run", "--evidence-dir", str(non_empty)], env=env
            )
            self.assertEqual(proc_ne.returncode, 2, proc_ne.stdout + proc_ne.stderr)
            self.assertIn("must be empty", proc_ne.stderr)
            self.assertEqual(list(isolated_tmp.iterdir()), [])
            self.assertEqual(
                (non_empty / "prior.txt").read_text(encoding="utf-8"), "keep\n"
            )

            # 1b. Non-directory file path exits 2 before creating scratch dir.
            file_path = root / "existing-file.txt"
            file_path.write_text("file\n", encoding="utf-8")
            proc_file = _run_harness_cli(
                ["run", "--evidence-dir", str(file_path)], env=env
            )
            self.assertEqual(
                proc_file.returncode, 2, proc_file.stdout + proc_file.stderr
            )
            self.assertIn("not a directory", proc_file.stderr)
            self.assertEqual(list(isolated_tmp.iterdir()), [])

            # 1c. Broken symlink path exits 2 before creating scratch dir.
            broken_link = root / "broken-ev"
            broken_link.symlink_to(root / "does-not-exist")
            proc_link = _run_harness_cli(
                ["run", "--evidence-dir", str(broken_link)], env=env
            )
            self.assertEqual(
                proc_link.returncode, 2, proc_link.stdout + proc_link.stderr
            )
            self.assertIn("broken symlink", proc_link.stderr)
            self.assertEqual(list(isolated_tmp.iterdir()), [])

            # 1d. Exclusive write helper uses open(..., "x") and refuses overwrite.
            target = root / "artifact.log"
            vh.write_exclusive_text(target, "first\n")
            with self.assertRaises(FileExistsError):
                vh.write_exclusive_text(target, "second\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "first\n")

            # 1e. Fresh directory succeeds and writes log + summary.json exclusively.
            fresh_ev = root / "fresh-evidence"
            proc_ok = _run_harness_cli(
                ["run", "--evidence-dir", str(fresh_ev)], env=env
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            payload = json.loads(proc_ok.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue((fresh_ev / "summary.json").is_file())
            self.assertTrue((fresh_ev / "env_isolation.log").is_file())
            self.assertEqual(list(isolated_tmp.iterdir()), [])

            # Re-running against the now-populated evidence dir exits 2.
            proc_rerun = _run_harness_cli(
                ["run", "--evidence-dir", str(fresh_ev)], env=env
            )
            self.assertEqual(
                proc_rerun.returncode, 2, proc_rerun.stdout + proc_rerun.stderr
            )

    def test_invariant_2_fail_closed_scratch_cleanup_no_ignore_errors(self) -> None:
        tree = ast.parse(HARNESS_SCRIPT.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "ignore_errors":
                        self.assertFalse(
                            isinstance(kw.value, ast.Constant)
                            and kw.value.value is True,
                            "verify_harness.py must never pass ignore_errors=True",
                        )

        with tempfile.TemporaryDirectory(prefix="vh-inv2-") as td:
            root = Path(td).resolve()
            # Real cleanup_scratch_dir reports OSError fail-closed instead of swallowing it.
            scratch = vh.create_scratch_dir(prefix="vh-clean-err-")
            try:
                with mock.patch.object(
                    vh.shutil, "rmtree", side_effect=PermissionError("denied")
                ):
                    cleaned_err, err_msg = vh.cleanup_scratch_dir(scratch)
                self.assertFalse(cleaned_err)
                self.assertIn("denied", err_msg or "")
                self.assertTrue(scratch.exists())
            finally:
                cleaned_now, err_now = vh.cleanup_scratch_dir(scratch)
                self.assertTrue(cleaned_now, err_now)

            ev_dir = root / "evidence"
            leaked_scratch: List[Path] = []

            def failing_cleanup(scratch_dir: Path) -> Tuple[bool, Optional[str]]:
                leaked_scratch.append(scratch_dir)
                return False, "simulated EACCES during rmtree"

            harness = vh.VerificationHarness(
                evidence_dir=ev_dir,
                cwd=root,
                cleanup_fn=failing_cleanup,
            )
            probes = [
                vh.ProbeSpec(
                    probe_id="passing_probe",
                    description="Always passes",
                    argv=(sys.executable, "-c", "print('ok')"),
                )
            ]
            summary, rc = harness.run(probes)
            self.assertEqual(rc, 1)
            self.assertFalse(summary["ok"])
            self.assertFalse(summary["scratch_cleaned"])
            self.assertEqual(summary["cleanup_error"], "simulated EACCES during rmtree")
            self.assertEqual(summary["counts"]["pass"], 1)
            self.assertEqual(summary["counts"]["fail"], 0)
            self.assertTrue((ev_dir / "summary.json").is_file())

            # Clean up the intentionally retained scratch dir from this test.
            for leftover in leaked_scratch:
                cleaned, err = vh.cleanup_scratch_dir(leftover)
                self.assertTrue(cleaned, err)
                self.assertIsNone(err)

    def test_invariant_3_optimize_safe_require_and_pythonoptimize_stripped(
        self,
    ) -> None:
        # 3a. Under python3 -O AND PYTHONOPTIMIZE=1, bare assert is stripped while require() still raises.
        opt_env = dict(os.environ)
        opt_env["PYTHONOPTIMIZE"] = "1"
        check_code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import verify_harness as vh; "
            "assert False, 'bare assert would have fired if not optimized'; "
            "vh.require(False, 'require catches under -O')"
        )
        proc_opt = subprocess.run(
            [sys.executable, "-O", "-c", check_code, str(VERIFY_DIR)],
            env=opt_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertNotEqual(proc_opt.returncode, 0)
        self.assertIn("AssertionError: require catches under -O", proc_opt.stderr)

        # 3b. Running verify_harness.py under PYTHONOPTIMIZE=1 strips PYTHONOPTIMIZE from children.
        with tempfile.TemporaryDirectory(prefix="vh-inv3-") as td:
            root = Path(td).resolve()
            ev_dir = root / "evidence"
            proc_cli = _run_harness_cli(
                ["run", "--evidence-dir", str(ev_dir)],
                env=opt_env,
                python_flags=("-O",),
            )
            self.assertEqual(proc_cli.returncode, 0, proc_cli.stdout + proc_cli.stderr)
            payload = json.loads(proc_cli.stdout)
            self.assertTrue(payload["ok"])
            child_out = json.loads(
                (ev_dir / "env_isolation.log").read_text(encoding="utf-8")
            )
            self.assertEqual(child_out["optimize"], 0)
            self.assertFalse(child_out["has_pythonoptimize"])

            # 3c. Validator using require() still fails a probe when host runs python3 -O.
            fail_ev = root / "evidence-fail"
            fail_script = (
                "import json, sys; sys.path.insert(0, sys.argv[1]); "
                "import verify_harness as vh; "
                "h = vh.VerificationHarness(evidence_dir=sys.argv[2], cwd=sys.argv[3]); "
                "p = vh.ProbeSpec("
                "probe_id='opt_validator', description='fails via require', "
                "argv=(sys.executable, '-c', 'print(\"bad\")'), "
                "validator=lambda r, c: vh.require('good' in r.output, 'missing good')"
                "); "
                "s, rc = h.run([p]); print(json.dumps(s)); raise SystemExit(rc)"
            )
            proc_val = subprocess.run(
                [
                    sys.executable,
                    "-O",
                    "-c",
                    fail_script,
                    str(VERIFY_DIR),
                    str(fail_ev),
                    str(root),
                ],
                env=opt_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc_val.returncode, 1, proc_val.stdout + proc_val.stderr)
            val_payload = json.loads(proc_val.stdout)
            self.assertFalse(val_payload["ok"])
            self.assertEqual(val_payload["probes"][0]["error"], "missing good")

    def test_invariant_4_pre_chdir_normalization_venv_symlink_and_scratch_resolve(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="vh-inv4-") as td:
            root = Path(td).resolve()
            work_cwd = root / "subcwd"
            work_cwd.mkdir()
            isolated_tmp = root / "tmp"
            isolated_tmp.mkdir()

            # 4a. Explicit missing --jar exits 2 before creating scratch or evidence dir.
            missing_ev = root / "missing-jar-ev"
            proc_jar = _run_harness_cli(
                [
                    "run",
                    "--evidence-dir",
                    str(missing_ev),
                    "--jar",
                    str(root / "no-such.jar"),
                ],
                env={
                    "PATH": os.environ.get("PATH", os.defpath),
                    "HOME": str(root),
                    "TMPDIR": str(isolated_tmp),
                },
            )
            self.assertEqual(proc_jar.returncode, 2, proc_jar.stdout + proc_jar.stderr)
            self.assertIn("jar file not found", proc_jar.stderr)
            self.assertFalse(missing_ev.exists())
            self.assertEqual(list(isolated_tmp.iterdir()), [])

            # 4b. Relative --jar and --evidence-dir stay valid after chdir_to_cwd=True.
            jar_file = root / "sample.jar"
            jar_file.write_bytes(b"PK\x03\x04")
            proc_rel = _run_harness_cli(
                [
                    "run",
                    "--cwd",
                    str(work_cwd),
                    "--jar",
                    "sample.jar",
                    "--evidence-dir",
                    "rel-evidence",
                ],
                cwd=root,
            )
            self.assertEqual(proc_rel.returncode, 0, proc_rel.stdout + proc_rel.stderr)
            rel_payload = json.loads(proc_rel.stdout)
            self.assertEqual(Path(rel_payload["jar_path"]), jar_file)
            self.assertTrue((root / "rel-evidence" / "summary.json").is_file())

            # 4c. Virtualenv symlink preserves .venv/bin/python (abspath, NOT resolve()).
            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            (root / ".venv" / "pyvenv.cfg").write_text(
                "include-system-site-packages = false\n", encoding="utf-8"
            )
            venv_py = venv_bin / "python"
            venv_py.symlink_to(sys.executable)
            normalized_py = vh.normalize_python_executable(venv_py)
            self.assertEqual(normalized_py, os.path.abspath(str(venv_py)))
            self.assertNotEqual(
                normalized_py,
                str(Path(sys.executable).resolve()),
                "normalize_python_executable must not resolve venv symlinks",
            )

            # 4d. Scratch directory is resolved (no /var -> /private/var symlink prefix).
            scratch = vh.create_scratch_dir(prefix="vh-resolve-")
            try:
                self.assertEqual(scratch, scratch.resolve())
                self.assertFalse(scratch.is_symlink())
            finally:
                cleaned, err = vh.cleanup_scratch_dir(scratch)
                self.assertTrue(cleaned, err)

    def test_invariant_5_isolated_path_cli_blockers_and_credential_stripping(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="vh-inv5-") as td:
            root = Path(td).resolve()

            # Synthetic preserved runtime binary in an external tool directory.
            fake_runtime_dir = root / "fake-runtime-bin"
            fake_runtime_dir.mkdir()
            fake_node = fake_runtime_dir / "fake_node_tool"
            fake_node.write_text("#!/bin/sh\necho fake-node-ok\n", encoding="utf-8")
            fake_node.chmod(0o755)

            # 5a. Sensitive env vars are stripped while runtime parent dir is preserved.
            scratch = vh.create_scratch_dir(prefix="vh-env-")
            try:
                blocker_dir = scratch / "blockers"
                blocker_log = scratch / "blocked.log"
                vh.install_cli_blockers(blocker_dir, ("gh", "curl"), blocker_log)
                iso_env = vh.build_isolated_env(
                    scratch_dir=scratch,
                    blocker_dir=blocker_dir,
                    python_executable=sys.executable,
                    preserve_tools=("fake_node_tool",),
                    base_env={
                        "PATH": f"{fake_runtime_dir}:/usr/bin:/bin",
                        "LANG": "C.UTF-8",
                        "PYTHONOPTIMIZE": "2",
                        "GH_TOKEN": "secret-gh",
                        "AWS_SECRET_ACCESS_KEY": "secret-aws",
                        "OPENAI_API_KEY": "secret-openai",
                        "OP_SERVICE_ACCOUNT_TOKEN": "secret-op",
                        "CUSTOM_PASSWORD": "secret-pass",
                        "SSH_AUTH_SOCK": "/tmp/agent.sock",
                    },
                )
                for stripped_key in (
                    "PYTHONOPTIMIZE",
                    "GH_TOKEN",
                    "AWS_SECRET_ACCESS_KEY",
                    "OPENAI_API_KEY",
                    "OP_SERVICE_ACCOUNT_TOKEN",
                    "CUSTOM_PASSWORD",
                    "SSH_AUTH_SOCK",
                ):
                    self.assertNotIn(stripped_key, iso_env)
                path_parts = iso_env["PATH"].split(os.pathsep)
                self.assertEqual(path_parts[0], str(blocker_dir.resolve()))
                self.assertIn(str(fake_runtime_dir.resolve()), path_parts)
                self.assertIn(
                    os.path.dirname(os.path.abspath(sys.executable)), path_parts
                )
            finally:
                cleaned, err = vh.cleanup_scratch_dir(scratch)
                self.assertTrue(cleaned, err)

            # 5b. Triggering a blocked CLI returns exit 97, logs invocation, and fails harness.
            ev_dir = root / "blocker-evidence"
            harness = vh.VerificationHarness(
                evidence_dir=ev_dir,
                cwd=root,
                blocked_clis=("gh", "curl"),
            )
            probe_calling_blocked = vh.ProbeSpec(
                probe_id="calls_gh",
                description="Attempts to invoke blocked gh CLI",
                argv=(
                    sys.executable,
                    "-c",
                    (
                        "import subprocess, sys; "
                        "p = subprocess.run(['gh', 'pr', 'view', '1'], check=False); "
                        "print(f'gh_rc={p.returncode}'); "
                        "sys.exit(0)"
                    ),
                ),
            )
            summary, rc = harness.run([probe_calling_blocked])
            self.assertEqual(rc, 1)
            self.assertFalse(summary["ok"])
            self.assertTrue(summary["scratch_cleaned"])
            self.assertEqual(summary["counts"]["blocked_cli"], 1)
            self.assertEqual(summary["blocked_cli_invocations"], ["gh pr view 1"])
            log_text = (ev_dir / "calls_gh.log").read_text(encoding="utf-8")
            self.assertIn("gh_rc=97", log_text)

    def test_invariant_6_bounded_process_group_teardown_and_doctor(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vh-inv6-") as td:
            root = Path(td).resolve()
            pid_file = root / "grandchild.pid"
            ev_dir = root / "timeout-evidence"

            harness = vh.VerificationHarness(
                evidence_dir=ev_dir,
                cwd=root,
                timeout_seconds=0.5,
            )
            sleeper = vh.ProbeSpec(
                probe_id="spawns_grandchild",
                description="Spawns background grandchild that must be killed on timeout",
                argv=(
                    "/bin/sh",
                    "-c",
                    f"sleep 30 & echo $! > {pid_file}; wait",
                ),
            )
            summary, rc = harness.run([sleeper])
            self.assertEqual(rc, 1)
            self.assertFalse(summary["ok"])
            self.assertTrue(summary["scratch_cleaned"])
            self.assertEqual(summary["probes"][0]["exit_code"], 124)
            self.assertTrue(summary["probes"][0]["timed_out"])

            if pid_file.is_file():
                grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
                # Give kernel a brief moment to terminate the killed grandchild.
                alive = True
                for _ in range(20):
                    if not _pid_is_running(grandchild_pid):
                        alive = False
                        break
                    time.sleep(0.05)
                self.assertFalse(
                    alive, f"grandchild PID {grandchild_pid} survived timeout teardown"
                )

            # Doctor CLI passes cleanly.
            proc_doc = _run_harness_cli(["doctor"])
            self.assertEqual(proc_doc.returncode, 0, proc_doc.stdout + proc_doc.stderr)
            doc_payload = json.loads(proc_doc.stdout)
            self.assertTrue(doc_payload["ok"])
            self.assertTrue(doc_payload["scratch_cleaned"])

    def test_background_child_terminated_on_normal_probe_exit_and_launch_error_persists_evidence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="vh-review-fixes-") as td:
            root = Path(td).resolve()

            # 1. Background child with redirected stdio must be killed even when parent exits 0.
            bg_pid_file = root / "bg.pid"
            ev_bg = root / "ev-bg"
            harness_bg = vh.VerificationHarness(
                evidence_dir=ev_bg,
                cwd=root,
                timeout_seconds=10.0,
            )
            bg_probe = vh.ProbeSpec(
                probe_id="exits_leaving_bg",
                description="Spawns detached-stdio child and exits 0 immediately",
                argv=(
                    "/bin/sh",
                    "-c",
                    f"sleep 30 >/dev/null 2>&1 & echo $! > {bg_pid_file}; exit 0",
                ),
            )
            summary_bg, rc_bg = harness_bg.run([bg_probe])
            self.assertEqual(rc_bg, 0, summary_bg)
            self.assertTrue(summary_bg["ok"])
            self.assertTrue(bg_pid_file.is_file())
            bg_pid = int(bg_pid_file.read_text(encoding="utf-8").strip())
            alive = True
            for _ in range(20):
                if not _pid_is_running(bg_pid):
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(
                alive, f"background child PID {bg_pid} survived successful probe exit"
            )

            # 2. Missing executable and non-executable probe both persist log, summary.json,
            #    and cleanup_error fail-closed instead of aborting with an empty evidence dir.
            non_exec = root / "not_executable.sh"
            non_exec.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            non_exec.chmod(0o644)

            ev_launch = root / "ev-launch"
            retained: List[Path] = []

            def failing_cleanup(scratch_dir: Path) -> Tuple[bool, Optional[str]]:
                retained.append(scratch_dir)
                return False, "simulated cleanup failure after launch error"

            harness_launch = vh.VerificationHarness(
                evidence_dir=ev_launch,
                cwd=root,
                cleanup_fn=failing_cleanup,
            )
            launch_probes = [
                vh.ProbeSpec(
                    probe_id="missing_bin",
                    description="Missing executable",
                    argv=(str(root / "no-such-binary"),),
                    expected_exit_code=127,
                ),
                vh.ProbeSpec(
                    probe_id="non_exec_bin",
                    description="Non-executable script",
                    argv=(str(non_exec),),
                ),
            ]
            summary_launch, rc_launch = harness_launch.run(launch_probes)
            self.assertEqual(rc_launch, 1)
            self.assertFalse(summary_launch["ok"])
            self.assertFalse(summary_launch["scratch_cleaned"])
            self.assertEqual(
                summary_launch["cleanup_error"],
                "simulated cleanup failure after launch error",
            )
            self.assertEqual(summary_launch["counts"]["fail"], 2)
            self.assertTrue((ev_launch / "summary.json").is_file())
            self.assertTrue((ev_launch / "missing_bin.log").is_file())
            self.assertTrue((ev_launch / "non_exec_bin.log").is_file())
            for probe_entry in summary_launch["probes"]:
                self.assertEqual(probe_entry["status"], "fail")
                self.assertIn("failed to launch probe", probe_entry["error"])

            for leftover in retained:
                cleaned, err = vh.cleanup_scratch_dir(leftover)
                self.assertTrue(cleaned, err)

            # 3. Exited probe leader with inherited-stdout child retains diagnostics on timeout.
            ev_diag = root / "ev-diag"
            harness_diag = vh.VerificationHarness(
                evidence_dir=ev_diag,
                cwd=root,
                timeout_seconds=0.5,
            )
            diag_probe = vh.ProbeSpec(
                probe_id="leader_exits_child_holds_pipe",
                description="Prints diagnostic, spawns child holding stdout, then exits",
                argv=(
                    sys.executable,
                    "-c",
                    (
                        "import subprocess, sys; "
                        "print('important diagnosis', flush=True); "
                        "subprocess.Popen(['sleep', '30']); "
                        "sys.exit(0)"
                    ),
                ),
            )
            summary_diag, rc_diag = harness_diag.run([diag_probe])
            self.assertEqual(rc_diag, 1)
            self.assertTrue(summary_diag["probes"][0]["timed_out"])
            diag_log = (ev_diag / "leader_exits_child_holds_pipe.log").read_text(
                encoding="utf-8"
            )
            self.assertIn("important diagnosis", diag_log)
            self.assertIn("[TIMEOUT", diag_log)

            # 4. Undecodable binary bytes in probe output do not crash or lose evidence.
            ev_bin = root / "ev-binary"
            harness_bin = vh.VerificationHarness(
                evidence_dir=ev_bin,
                cwd=root,
            )
            bin_probe = vh.ProbeSpec(
                probe_id="binary_output",
                description="Writes invalid UTF-8 bytes to stdout",
                argv=(
                    sys.executable,
                    "-c",
                    "import os, sys; os.write(1, b'prefix\\xffsuffix\\n'); sys.exit(1)",
                ),
            )
            summary_bin, rc_bin = harness_bin.run([bin_probe])
            self.assertEqual(rc_bin, 1)
            self.assertFalse(summary_bin["ok"])
            self.assertTrue(summary_bin["scratch_cleaned"])
            self.assertTrue((ev_bin / "summary.json").is_file())
            bin_log = (ev_bin / "binary_output.log").read_text(encoding="utf-8")
            self.assertIn("prefix", bin_log)
            self.assertIn("suffix", bin_log)
            self.assertIn("\ufffd", bin_log)

            # 5. Detached-session child holding stdout open cannot hang final drain forever.
            detached_pid_file = root / "detached.pid"
            ev_detached = root / "ev-detached"
            harness_detached = vh.VerificationHarness(
                evidence_dir=ev_detached,
                cwd=root,
                timeout_seconds=0.3,
            )
            detached_probe = vh.ProbeSpec(
                probe_id="detached_session_child",
                description="Spawns a new-session child inheriting stdout and exits",
                argv=(
                    sys.executable,
                    "-c",
                    (
                        "import pathlib, subprocess, sys; "
                        "print('detached diag', flush=True); "
                        "p = subprocess.Popen(['sleep', '30'], start_new_session=True); "
                        f"pathlib.Path({str(detached_pid_file)!r}).write_text(str(p.pid), encoding='utf-8'); "
                        "sys.exit(0)"
                    ),
                ),
            )
            start_t = time.monotonic()
            try:
                summary_det, rc_det = harness_detached.run([detached_probe])
            finally:
                if detached_pid_file.is_file():
                    try:
                        os.kill(
                            int(detached_pid_file.read_text(encoding="utf-8").strip()),
                            9,
                        )
                    except (ProcessLookupError, ValueError):
                        pass
            elapsed_det = time.monotonic() - start_t
            self.assertLess(
                elapsed_det,
                5.0,
                f"detached-session child hung final drain for {elapsed_det:.2f}s",
            )
            self.assertEqual(rc_det, 1)
            self.assertTrue(summary_det["scratch_cleaned"])
            self.assertTrue((ev_detached / "summary.json").is_file())
            det_log = (ev_detached / "detached_session_child.log").read_text(
                encoding="utf-8"
            )
            self.assertIn("detached diag", det_log)
            self.assertIn("OUTPUT TRUNCATED", det_log)

            # 6. Timed-out probe always fails even when expected_exit_code == 124.
            ev_t124 = root / "ev-timeout-124"
            harness_t124 = vh.VerificationHarness(
                evidence_dir=ev_t124,
                cwd=root,
                timeout_seconds=0.25,
            )
            sleep_124 = vh.ProbeSpec(
                probe_id="sleep_expect_124",
                description="Times out while expecting exit 124",
                argv=("/bin/sh", "-c", "sleep 10"),
                expected_exit_code=124,
            )
            summary_t124, rc_t124 = harness_t124.run([sleep_124])
            self.assertEqual(rc_t124, 1)
            self.assertFalse(summary_t124["ok"])
            self.assertEqual(summary_t124["probes"][0]["status"], "fail")
            self.assertTrue(summary_t124["probes"][0]["timed_out"])
            self.assertIn("timed out", summary_t124["probes"][0]["error"])


if __name__ == "__main__":
    unittest.main()
