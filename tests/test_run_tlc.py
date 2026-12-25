"""Tests for tools/tla/run_tlc.py."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools" / "tla"
RUN_TLC_SCRIPT = TOOLS_DIR / "run_tlc.py"


def _load_run_tlc() -> Any:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    return importlib.import_module("run_tlc")


run_tlc: Any = _load_run_tlc()


def _run_cli(
    args: Sequence[str],
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(RUN_TLC_SCRIPT), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "-C", str(repo), "init", "-b", "main"],
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        ["git", "-C", str(repo), "config", "commit.gpgsign", "false"],
    ):
        subprocess.run(cmd, check=True, capture_output=True, text=True)


def _git_commit_all(repo: Path, message: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "add", "-A"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", message],
        check=True,
        capture_output=True,
        text=True,
    )


def _require_verified_tlc(case: unittest.TestCase) -> None:
    probe = run_tlc.check_backend(strict=True)
    if probe.get("status") != "available" or not probe.get("jar_verified"):
        case.skipTest(
            f"Cached verified tla2tools.jar unavailable: {probe.get('error_summary')}"
        )


def _make_fake_popen(
    stdout: str,
    stderr: str = "",
    returncode: int = 0,
) -> Any:
    class _FakeProc:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args
            self.kwargs = kwargs
            self.pid = 999999
            self.returncode = returncode

        def communicate(self, timeout: Optional[float] = None) -> Tuple[str, str]:
            return stdout, stderr

        def poll(self) -> int:
            return self.returncode

    return _FakeProc


class _FakeHTTPResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class RunTlcCliAndIntegrityTests(unittest.TestCase):
    def test_argparse_usage_errors_exit_one(self) -> None:
        for bad_args in (
            ["--not-a-real-flag"],
            [],
            ["--all", "Spec.tla"],
            ["--all", "--dump-dot", "out.dot"],
            ["--workers", "999", "Spec.tla"],
            ["--timeout", "0", "Spec.tla"],
        ):
            with self.subTest(args=bad_args):
                proc = _run_cli(bad_args)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("error:", proc.stderr)

        with mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as ctx:
                run_tlc.main(["--unknown-option"])
        self.assertEqual(ctx.exception.code, 1)

    def test_check_only_with_failing_java_stub_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-stub-java-") as td:
            tmp = Path(td)
            fake_java_home = tmp / "fake-jdk"
            fake_java = fake_java_home / "bin" / "java"
            _write_executable(
                fake_java,
                '#!/bin/sh\necho "Unable to locate a Java Runtime." >&2\nexit 1\n',
            )
            fake_jar = tmp / "tla2tools.jar"
            fake_jar.write_bytes(b"fake-jar")
            fake_home = tmp / "home"
            fake_home.mkdir()

            env = {
                "PATH": str(fake_java_home / "bin"),
                "JAVA_HOME": str(fake_java_home),
                "HOME": str(fake_home),
                "TLA2TOOLS_JAR": str(fake_jar),
            }

            result = run_tlc.check_backend(env=env, home=fake_home)
            self.assertNotEqual(result["status"], "available")
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(run_tlc.exit_code_for(result), 1)

            proc = _run_cli(["--check-only"], env=env)
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertNotEqual(payload["status"], "available")
            self.assertEqual(payload["status"], "unavailable")

    def test_check_only_with_bad_jar_sha256_fails_integrity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-sha-") as td:
            tmp = Path(td)
            fake_java_home = tmp / "jdk"
            _write_executable(
                fake_java_home / "bin" / "java",
                "#!/bin/sh\necho 'openjdk version \"21.0.1\"' >&2\nexit 0\n",
            )
            fake_jar = tmp / "tla2tools.jar"
            fake_jar.write_bytes(b"deterministic-jar-bytes")
            fake_home = tmp / "home"
            fake_home.mkdir()
            env = {
                "PATH": str(fake_java_home / "bin"),
                "JAVA_HOME": str(fake_java_home),
                "HOME": str(fake_home),
            }

            # Short invalid digest ('deadbeef') must fail closed and never report available.
            proc_short = _run_cli(
                ["--check-only", "--jar", str(fake_jar), "--jar-sha256", "deadbeef"],
                env=env,
            )
            self.assertEqual(proc_short.returncode, 1)
            payload_short = json.loads(proc_short.stdout)
            self.assertNotEqual(payload_short["status"], "available")
            self.assertEqual(payload_short["status"], "error")
            self.assertFalse(payload_short["jar_verified"])

            # Valid-length mismatched 64-hex digest must also fail closed.
            wrong_sha = "deadbeef" * 8
            proc_mismatch = _run_cli(
                ["--check-only", "--jar", str(fake_jar), "--jar-sha256", wrong_sha],
                env=env,
            )
            self.assertEqual(proc_mismatch.returncode, 1)
            payload_mismatch = json.loads(proc_mismatch.stdout)
            self.assertNotEqual(payload_mismatch["status"], "available")
            self.assertEqual(payload_mismatch["status"], "error")
            self.assertFalse(payload_mismatch["jar_verified"])
            self.assertIn("SHA-256 mismatch", payload_mismatch["error_summary"])

            # Default --check-only (no --strict, no --jar-sha256) also verifies
            # against tla2tools.lock.json and rejects a tampered TLA2TOOLS_JAR.
            tampered_env = dict(env)
            tampered_env["TLA2TOOLS_JAR"] = str(fake_jar)
            proc_default_check = _run_cli(["--check-only"], env=tampered_env)
            self.assertEqual(proc_default_check.returncode, 1)
            payload_default = json.loads(proc_default_check.stdout)
            self.assertEqual(payload_default["status"], "error")
            self.assertFalse(payload_default["jar_verified"])
            self.assertIn("SHA-256 mismatch", payload_default["error_summary"])

            # Default non-strict model check also refuses a tampered TLA2TOOLS_JAR.
            spec = tmp / "Tiny.tla"
            cfg = tmp / "Tiny.cfg"
            spec.write_text(
                "---- MODULE Tiny ----\nVARIABLE x\nInit == x = 0\n"
                "Next == x' = 0\nSpec == Init /\\ [][Next]_x\n====\n",
                encoding="utf-8",
            )
            cfg.write_text("SPECIFICATION Spec\n", encoding="utf-8")
            proc_nonstrict = _run_cli(
                [str(spec), "--config", str(cfg)], env=tampered_env
            )
            self.assertEqual(proc_nonstrict.returncode, 1)
            payload_nonstrict = json.loads(proc_nonstrict.stdout)
            self.assertEqual(payload_nonstrict["status"], "error")
            self.assertFalse(payload_nonstrict.get("jar_verified", False))
            self.assertIn("SHA-256 mismatch", payload_nonstrict["error_summary"])

    def test_corrupted_cached_jar_fails_closed_and_is_never_executed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-corrupt-jar-") as td:
            tmp = Path(td)
            sentinel = tmp / "java-tlc-executed.txt"
            fake_java_home = tmp / "jdk"
            _write_executable(
                fake_java_home / "bin" / "java",
                "#!/bin/sh\n"
                'if [ "$1" = "-version" ]; then\n'
                "  echo 'openjdk version \"21.0.1\"' >&2\n"
                "  exit 0\n"
                "fi\n"
                f'echo "EXECUTED" > "{sentinel}"\n'
                "exit 0\n",
            )
            cache_dir = tmp / "cache"
            default_version, _, _ = run_tlc.resolve_locked_release()
            corrupt_jar = cache_dir / default_version / "tla2tools.jar"
            corrupt_jar.parent.mkdir(parents=True, exist_ok=True)
            corrupt_jar.write_bytes(b"corrupted-jar-contents")

            spec = tmp / "Simple.tla"
            cfg = tmp / "Simple.cfg"
            spec.write_text(
                "---- MODULE Simple ----\n"
                "VARIABLE x\n"
                "Init == x = 0\n"
                "Next == x' = 0\n"
                "Spec == Init /\\ [][Next]_x\n"
                "====\n",
                encoding="utf-8",
            )
            cfg.write_text("SPECIFICATION Spec\n", encoding="utf-8")
            fake_home = tmp / "home"
            fake_home.mkdir()

            env = {
                "PATH": str(fake_java_home / "bin"),
                "JAVA_HOME": str(fake_java_home),
                "HOME": str(fake_home),
                "TLA_KIT_CACHE_DIR": str(cache_dir),
            }

            result = run_tlc.run_model_check(
                spec=spec,
                config=cfg,
                strict=True,
                env=env,
                home=fake_home,
            )
            self.assertEqual(result["status"], "error")
            self.assertEqual(run_tlc.exit_code_for(result), 1)
            # Name the jar, so that a system-wide jar cannot satisfy this test.
            mismatch = f"SHA-256 mismatch at {corrupt_jar.resolve()}"
            self.assertIn(mismatch, result["error_summary"])
            self.assertFalse(sentinel.exists(), "Corrupted jar must never be executed")

            proc = _run_cli([str(spec), "--strict"], env=env)
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "error")
            self.assertIn(mismatch, payload["error_summary"])
            self.assertFalse(sentinel.exists(), "Corrupted jar must never be executed")

    def test_a_missing_or_wrong_jar_says_how_to_download_the_pinned_one(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-hint-") as td:
            tmp = Path(td)
            java = tmp / "jdk" / "bin" / "java"
            _write_executable(java, "#!/bin/sh\necho 'openjdk version \"21\"' >&2\n")
            old_jar = tmp / "share" / "tla2tools.jar"
            old_jar.parent.mkdir()
            old_jar.write_bytes(b"another release")
            env = {"PATH": str(java.parent), "JAVA_HOME": str(tmp / "jdk")}

            def error(jars: Tuple[Path, ...], **changes: Any) -> str:
                options: Dict[str, Any] = {"env": env, "home": tmp, **changes}
                result = run_tlc.check_backend(jar_paths=jars, **options)
                self.assertNotEqual(result["status"], "available")
                return str(result["error_summary"])

            hint = "run_tlc.py --check-only --fetch-jar"
            self.assertIn(hint, error(()))
            self.assertIn(hint, error((old_jar,)))
            tlc = tmp / "tlc-only" / "tlc"
            _write_executable(tlc, "#!/bin/sh\nexit 0\n")
            path = f"{java.parent}:{tlc.parent}"
            self.assertIn(hint, error((), env={**env, "PATH": path}))

            # A download would not help with a jar the user chose, or without Java.
            chosen = {**env, "TLA2TOOLS_JAR": str(old_jar)}
            self.assertNotIn(hint, error((), env=chosen))
            self.assertNotIn(hint, error((), jar=old_jar))
            self.assertNotIn(hint, error((old_jar,), jar_sha256="0" * 64))
            broken = tmp / "broken" / "bin" / "java"
            _write_executable(broken, "#!/bin/sh\nexit 1\n")
            with mock.patch.object(
                run_tlc, "_candidate_java_paths", return_value=[str(broken)]
            ):
                self.assertNotIn(hint, error((old_jar,)))
            # --fetch-jar keeps a damaged file in the cache, so it is no way out.
            version, _, _ = run_tlc.resolve_locked_release()
            cached = run_tlc.default_cache_jar_path(version, env=env, home=tmp)
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b"damaged")
            self.assertNotIn(hint, error((cached,)))

    def test_fetch_tlc_jar_bad_digest_deletes_temp_and_leaves_cache_clean(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-fetch-") as td:
            tmp = Path(td)
            cache_dir = tmp / "cache"
            env = {"TLA_KIT_CACHE_DIR": str(cache_dir)}

            with mock.patch.object(
                run_tlc.urllib.request,
                "urlopen",
                return_value=_FakeHTTPResponse(b"tampered-download-bytes"),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    run_tlc.fetch_tlc_jar(version="1.8.0", env=env, home=tmp)

            self.assertIn("SHA-256 mismatch", str(ctx.exception))
            dest = cache_dir / "1.8.0" / "tla2tools.jar"
            self.assertFalse(dest.exists())
            version_dir = cache_dir / "1.8.0"
            if version_dir.exists():
                self.assertEqual(list(version_dir.iterdir()), [])

    def test_fetch_tlc_jar_valid_digest_caches_atomically(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-fetch-ok-") as td:
            tmp = Path(td)
            payload = b"valid-test-jar-bytes"
            digest = hashlib.sha256(payload).hexdigest()
            custom_lock = tmp / "tla2tools.lock.json"
            custom_lock.write_text(
                json.dumps(
                    {
                        "version": "9.9.9",
                        "tested_versions": {
                            "9.9.9": {
                                "url": "https://example.com/tla2tools.jar",
                                "sha256": digest,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            cache_dir = tmp / "cache"
            env = {"TLA_KIT_CACHE_DIR": str(cache_dir)}

            with mock.patch.object(
                run_tlc.urllib.request,
                "urlopen",
                return_value=_FakeHTTPResponse(payload),
            ) as mock_open:
                first = run_tlc.fetch_tlc_jar(
                    version="9.9.9",
                    env=env,
                    home=tmp,
                    lockfile=custom_lock,
                )
                self.assertEqual(first["status"], "downloaded")
                self.assertEqual(first["sha256"], digest)
                self.assertEqual(mock_open.call_count, 1)

                second = run_tlc.fetch_tlc_jar(
                    version="9.9.9",
                    env=env,
                    home=tmp,
                    lockfile=custom_lock,
                )
                self.assertEqual(second["status"], "cached")
                self.assertEqual(mock_open.call_count, 1)


class RunTlcConfigReadTests(unittest.TestCase):
    """TLC 1.7.4 stops at these places without an error and skips later settings."""

    def _check(self, settings: str) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="tla-test-cfg-stop-") as td:
            spec = Path(td) / "Demo.tla"
            spec.write_text("---- MODULE Demo ----\n====\n", encoding="utf-8")
            spec.with_suffix(".cfg").write_text(
                f"INIT Init\n{settings}INVARIANT Safe\n", encoding="utf-8"
            )
            return run_tlc.run_model_check(
                spec=spec, prepared_backend={"ok": False, "status": "unavailable"}
            )

    def test_rejects_a_cfg_that_tlc_would_stop_reading(self) -> None:
        cases = {
            "INVARIANT A;\n": "line 2: unexpected ;.",
            "\n\u00a0\n": "line 3: unexpected U+00A0.",
            "INVARIANT na\u00efve\n": "line 2: unexpected U+00EF.",
            "\f": "line 2: unexpected U+000C.",
            "INVARIANT A?\n": "line 2: unexpected ?.",
            "INVARIANT `A`\n": "line 2: unexpected `.",
            'CONSTANT W = "open\n': 'line 2: unexpected ".',
            'CONSTANT W = "a`b"\n': 'line 2: unexpected ".',
            # 1.7.4 reads from one backtick to the next apostrophe, so Gone is in a string.
            'CONSTANT W = "`"\nINVARIANT Gone\nCONSTANT V = "\'"\n': 'line 2: unexpected ".',
            'CONSTANT W = "\\*"\n': 'line 2: unexpected ".',
            'CONSTANT W = "a\rb"\n': 'line 2: unexpected ".',
            "INVARIANT A\n(* open\n(* closed *)\n": "line 3: unclosed comment.",
        }
        for settings, expected in cases.items():
            with self.subTest(settings):
                result = self._check(settings)
                self.assertEqual(run_tlc.exit_code_for(result), 1)
                self.assertEqual(result["status"], "syntax_error")
                self.assertIn(f"Demo.cfg {expected}", result["error_summary"])

    def test_accepts_the_same_characters_in_comments_and_strings(self) -> None:
        for settings in (
            "\\* a; b? `c` \u00a0 \u2019 (* \n",
            "(* a; (* \u00e9 *) ` \f *)\n",
            'CONSTANT W = {"a;b", "\u00e9", <<1, 2>>} \\* note\r\n',
            'CONSTANT W = "it\'s \\"\\\\ \\n (* fine"\n',
            "CONSTANT W <- [M]Big\n\tN = -1\n",
        ):
            with self.subTest(settings):
                self.assertEqual(self._check(settings)["status"], "unavailable")


class RunTlcErrorSummaryTests(unittest.TestCase):
    """A broken spec is reported with TLC's reason and the place, not only its headline."""

    def _run(
        self, body: str, settings: str = "INVARIANT Safe\n", extends: str = "Naturals"
    ) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="tla-test-summary-") as td:
            spec = Path(td) / "Demo.tla"
            spec.write_text(
                f"---- MODULE Demo ----\nEXTENDS {extends}\nVARIABLE x\nInit == x = 0\n"
                f"Next == x < 3 /\\ x' = x + 1\nSafe == x < 9\n{body}====\n",
                encoding="utf-8",
            )
            spec.with_suffix(".cfg").write_text(
                f"INIT Init\nNEXT Next\nCHECK_DEADLOCK FALSE\n{settings}",
                encoding="utf-8",
            )
            (Path(td) / "Helper.tla").write_text(
                "---- MODULE Helper ----\nZ === 1\n====\n", encoding="utf-8"
            )
            result: Dict[str, Any] = run_tlc.run_model_check(spec=spec)
            return result

    def test_a_spec_that_does_not_parse_says_why_and_where(self) -> None:
        _require_verified_tlc(self)
        cases = {
            ("Foo == Bar + 1\n", "Naturals"): (
                "Semantic error at line 7, col 8 to line 7, col 10 of module Demo: "
                "Unknown operator: `Bar'."
            ),
            ("Foo == Bar\nBaz == Qux\n", "Naturals"): (
                "Semantic error at line 7, col 8 to line 7, col 10 of module Demo: "
                "Unknown operator: `Bar'. (first of 2)"
            ),
            ("Foo === 1\n", "Naturals"): (
                'Parse error in module Demo: Was expecting "==== or more Module body" '
                'Encountered "1" at line 7, column 9 and token "="'
            ),
            ("", "Naturals, Helper"): (
                'Parse error in module Helper: Was expecting "==== or more Module body" '
                'Encountered "1" at line 2, column 7 and token "="'
            ),
            ("Foo == \u201ca\u201d\n", "Naturals"): (
                "Lexical error in module Demo at line 7, column 8."
            ),
            ("", "Naturals, Common"): (
                "Cannot find source file for module Common imported in module Demo."
            ),
        }
        for (body, extends), expected in cases.items():
            with self.subTest(body=body, extends=extends):
                result = self._run(body, extends=extends)
                self.assertEqual(result["status"], "syntax_error")
                self.assertEqual(run_tlc.exit_code_for(result), 1)
                if expected.startswith("Lexical"):
                    self.assertTrue(result["error_summary"].startswith(expected))
                else:
                    self.assertEqual(result["error_summary"], expected)

    def test_a_cfg_error_is_reported_in_full(self) -> None:
        _require_verified_tlc(self)
        cases = {
            "INVARIANT Sfae\n": "The invariant Sfae specified in the configuration file "
            "is not defined in the specification.",
            "INVARIENT Safe\n": "TLC found an error in the configuration file at line 4 "
            "It was expecting a keyword, but did not find it.",
        }
        for settings, expected in cases.items():
            with self.subTest(settings):
                result = self._run("", settings)
                self.assertEqual(run_tlc.exit_code_for(result), 1)
                self.assertTrue(
                    result["error_summary"].endswith(expected), result["error_summary"]
                )

    def test_an_expression_that_tlc_cannot_evaluate_is_an_error_with_its_place(
        self,
    ) -> None:
        _require_verified_tlc(self)
        cases = {
            # In the first state, and only after two steps. The trace of the second one
            # does not make it a violation.
            'Bad == x + "a" = 1\n': (
                "Cannot cast tlc2.value.impl.StringValue to tlc2.value.impl.IntValue "
                "While working on the initial state: x = 0 "
                "At line 7, column 8 to line 7, column 14 in Demo."
            ),
            'Bad == x = 2 => x + "a" = 1\n': (
                "Cannot cast tlc2.value.impl.StringValue to tlc2.value.impl.IntValue"
            ),
        }
        for body, expected in cases.items():
            with self.subTest(body):
                result = self._run(body, "INVARIANT Bad\n")
                self.assertEqual(result["status"], "error")
                self.assertEqual(run_tlc.exit_code_for(result), 1)
                self.assertTrue(
                    result["error_summary"].endswith(expected), result["error_summary"]
                )
        self.assertEqual(len(result["counterexample"]), 3)

    def test_a_violation_keeps_its_short_summary_and_exit_code(self) -> None:
        _require_verified_tlc(self)
        cases = {
            ("Bad == x < 2\n", "INVARIANT Bad\n"): "Error: Invariant Bad is violated.",
            ("Bad == x > 0\n", "INVARIANT Bad\n"): (
                "Error: Invariant Bad is violated by the initial state:"
            ),
            ("Bad == <>(x = 9)\n", "PROPERTY Bad\n"): (
                "Error: Temporal properties were violated."
            ),
            ('Bad == Assert(x < 2, "too big")\n', "INVARIANT Bad\n"): (
                "Error: Evaluating invariant Bad failed. The first argument of Assert "
                'evaluated to FALSE; the second argument was: "too big"'
            ),
        }
        for (body, settings), expected in cases.items():
            with self.subTest(body):
                result = self._run(body, settings, extends="Naturals, TLC")
                self.assertEqual(run_tlc.exit_code_for(result), 2)
                self.assertEqual(result["error_summary"], expected)

    def test_a_huge_state_does_not_flood_the_summary(self) -> None:
        output = (
            "Error: current state is not a legal state\nWhile working on the initial "
            f"state:\nx = {'9' * 5000}\n\nError: The error occurred when TLC was "
            "evaluating the nested\nexpressions at the following positions:\n"
            "0. Line 4, column 9 to line 4, column 13 in M\n"
            "1. Line 7, column 8 to line 7, column 14 in M\n"
        )
        summary = run_tlc.extract_error_summary(output)
        self.assertLess(len(summary), 700)
        self.assertTrue(
            summary.endswith("... At line 7, column 8 to line 7, column 14 in M.")
        )


class RunTlcTimeoutTests(unittest.TestCase):
    def test_a_timeout_says_how_to_allow_more_time(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-timeout-") as td:
            spec = Path(td) / "Demo.tla"
            spec.write_text("---- MODULE Demo ----\n====\n", encoding="utf-8")
            spec.with_suffix(".cfg").write_text("INIT Init\n", encoding="utf-8")
            result = run_tlc.run_model_check(
                spec=spec,
                timeout=1,
                prepared_backend={
                    "ok": True,
                    "backend": "jar",
                    "prefix": ["/bin/sh", "-c", "sleep 30"],
                },
            )
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(run_tlc.exit_code_for(result), 1)
        self.assertEqual(
            result["error_summary"],
            "TLC timed out after 1s. Pass a longer --timeout (up to 600 seconds) "
            "or use smaller constants in the .cfg.",
        )


class RunTlcSharedTempTests(unittest.TestCase):
    def test_a_run_does_not_read_standard_modules_from_the_shared_temp_folder(
        self,
    ) -> None:
        """TLC unpacks Naturals.tla there, so two runs could read each other's half."""
        _require_verified_tlc(self)
        with tempfile.TemporaryDirectory(prefix="tla-test-shared-tmp-") as td:
            shared = Path(td) / "shared"
            shared.mkdir()
            for name in ("Naturals", "FiniteSets", "Sequences"):
                module = shared / f"{name}.tla"
                module.write_text(f"---- MODULE {name} ----\nhalf ==\n", "utf-8")
                module.chmod(0o444)
            shared.chmod(0o555)
            try:
                proc = _run_cli(
                    ["examples/atomic-file-lock/AtomicFileLock.tla", "--strict"],
                    env={
                        **os.environ,
                        "JAVA_TOOL_OPTIONS": f"-Djava.io.tmpdir={shared}",
                    },
                )
            finally:
                shared.chmod(0o755)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class RunTlcCoverageParserTests(unittest.TestCase):
    def _run_mocked_tlc(
        self,
        tlc_stdout: str,
        *,
        strict: bool = False,
        coverage: bool = True,
        fail_on_dead_actions: bool = False,
    ) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="tla-test-cov-") as td:
            tmp = Path(td)
            spec = tmp / "Demo.tla"
            cfg = tmp / "Demo.cfg"
            spec.write_text("---- MODULE Demo ----\n====\n", encoding="utf-8")
            cfg.write_text("SPECIFICATION Spec\n", encoding="utf-8")
            prepared = {
                "ok": True,
                "status": "available",
                "backend": "jar",
                "prefix": ["/usr/bin/env", "java", "-cp", "/tmp/fake.jar", "tlc2.TLC"],
                "jar_path": "/tmp/fake.jar",
                "jar_verified": True,
                "tla_version": "1.8.0",
            }
            with mock.patch.object(
                run_tlc.subprocess,
                "Popen",
                side_effect=_make_fake_popen(tlc_stdout, "", 0),
            ):
                result: Dict[str, Any] = run_tlc.run_model_check(
                    spec=spec,
                    config=cfg,
                    strict=strict,
                    coverage=coverage,
                    fail_on_dead_actions=fail_on_dead_actions,
                    prepared_backend=prepared,
                )
            return result

    def test_parse_coverage_commas_module_suffix_dead_and_stutter(self) -> None:
        sample = "\n".join(
            [
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 10, col 1 to line 12, col 20 of module Foo>: 1:1",
                "<Acquire line 14, col 1 to line 20, col 30 of module Foo>: 1,234:12,345",
                "<Release line 22, col 1 to line 28, col 25 of module Foo (Foo.tla)>: 2,000:20,000",
                "<AllDone line 30, col 1 to line 32, col 18 of module Foo (Foo.tla)>: 0:42",
                "<NeverFires line 34, col 1 to line 36, col 15 of module Foo>: 0:0",
                "  |line 15, col 5 to line 15, col 20 of module Foo: 1,234",
                "End of statistics.",
            ]
        )
        complete, actions, dead_actions, unrecognized = run_tlc.parse_coverage_output(
            sample
        )
        self.assertTrue(complete)
        self.assertEqual(unrecognized, [])
        self.assertEqual(len(actions), 5)

        by_name = {row["name"]: row for row in actions}
        self.assertEqual(by_name["Acquire"]["distinct"], 1234)
        self.assertEqual(by_name["Acquire"]["total"], 12345)
        self.assertEqual(by_name["Acquire"]["module"], "Foo")
        self.assertEqual(by_name["Release"]["distinct"], 2000)
        self.assertEqual(by_name["Release"]["total"], 20000)
        self.assertEqual(by_name["Release"]["module"], "Foo")
        self.assertEqual(by_name["AllDone"]["distinct"], 0)
        self.assertEqual(by_name["AllDone"]["total"], 42)
        self.assertEqual(dead_actions, ["NeverFires"])

    def test_dead_action_fails_with_exit_two_and_stutter_passes(self) -> None:
        dead_stdout = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                "<DeadStep line 8, col 1 to line 9, col 10 of module Demo>: 0:0",
                "End of statistics.",
                "10 states generated, 5 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 2.",
            ]
        )
        dead_res = self._run_mocked_tlc(
            dead_stdout, coverage=True, fail_on_dead_actions=True
        )
        self.assertEqual(dead_res["status"], "dead_actions")
        self.assertEqual(dead_res["dead_actions"], ["DeadStep"])
        self.assertEqual(run_tlc.exit_code_for(dead_res), 2)

        stutter_stdout = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                "<Step line 8, col 1 to line 9, col 10 of module Demo (Demo.tla)>: 1,234:12,345",
                "<TerminalStutter line 11, col 1 to line 12, col 15 of module Demo>: 0:15",
                "End of statistics.",
                "12,346 states generated, 1,235 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 4.",
            ]
        )
        stutter_res = self._run_mocked_tlc(stutter_stdout, strict=True)
        self.assertEqual(stutter_res["status"], "pass")
        self.assertEqual(stutter_res["dead_actions"], [])
        self.assertEqual(stutter_res["states_generated"], 12346)
        self.assertEqual(stutter_res["distinct_states"], 1235)
        self.assertEqual(stutter_res["depth"], 4)
        self.assertEqual(run_tlc.exit_code_for(stutter_res), 0)

    def test_missing_coverage_block_fails_closed_exit_two(self) -> None:
        stdout = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "5 states generated, 3 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 2.",
            ]
        )
        complete, actions, dead, unrec = run_tlc.parse_coverage_output(stdout)
        self.assertFalse(complete)
        self.assertEqual(actions, [])
        self.assertEqual(dead, [])
        self.assertEqual(unrec, [])

        res = self._run_mocked_tlc(stdout, strict=True)
        self.assertEqual(res["status"], "error")
        self.assertTrue(res.get("coverage_finding"))
        self.assertEqual(run_tlc.exit_code_for(res), 2)

    def test_truncated_coverage_block_missing_end_marker_fails_closed_exit_two(
        self,
    ) -> None:
        stdout = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                "<Step line 8, col 1 to line 9, col 10 of module Demo>: 2:4",
                "5 states generated, 3 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 2.",
            ]
        )
        complete, actions, _, _ = run_tlc.parse_coverage_output(stdout)
        self.assertFalse(complete)
        self.assertEqual(len(actions), 2)

        res = self._run_mocked_tlc(stdout, strict=True)
        self.assertEqual(res["status"], "error")
        self.assertFalse(res["coverage_complete"])
        self.assertTrue(res.get("coverage_finding"))
        self.assertEqual(run_tlc.exit_code_for(res), 2)

    def test_both_tlc_footers_close_the_coverage_block_and_nothing_else_does(
        self,
    ) -> None:
        long_run_footer = [
            "End of statistics (please note that for performance reasons large models",
            "are best checked with coverage and cost statistics disabled).",
        ]
        for footer, expected in (
            (["End of statistics."], True),
            (long_run_footer, True),
            (["End of statistics"], False),
            (["End of statistics, more to come"], False),
        ):
            with self.subTest(footer=footer[0]):
                stdout = "\n".join(
                    [
                        "TLC2 Version 2.19",
                        "Model checking completed. No error has been found.",
                        "The coverage statistics at 2026-01-01 00:06:00",
                        "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                        "<Step line 8, col 1 to line 9, col 10 of module Demo>: 2:4",
                        *footer,
                        "5 states generated, 3 distinct states found, 0 states left on queue.",
                        "The depth of the complete state graph search is 2.",
                    ]
                )
                complete, actions, dead, unrecognized = run_tlc.parse_coverage_output(
                    stdout
                )
                self.assertEqual(complete, expected)
                self.assertEqual([row["name"] for row in actions], ["Init", "Step"])
                self.assertEqual((dead, unrecognized), ([], []))

                res = self._run_mocked_tlc(stdout, strict=True)
                self.assertEqual(run_tlc.exit_code_for(res), 0 if expected else 2)

    def test_a_mid_run_block_never_stands_in_for_the_final_one(self) -> None:
        mid_run = [
            "TLC2 Version 2.19",
            "Progress(9) at 2026-01-01 00:01:00: 9 states generated, 8 distinct",
            "The coverage statistics at 2026-01-01 00:01:00",
            "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
            "<Step line 8, col 1 to line 9, col 10 of module Demo>: 2:4",
            "End of statistics.",
        ]
        completed = [
            "Model checking completed. No error has been found.",
            "5 states generated, 3 distinct states found, 0 states left on queue.",
            "The depth of the complete state graph search is 2.",
        ]
        final = [
            "The coverage statistics at 2026-01-01 00:02:00",
            "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
            "<Step line 8, col 1 to line 9, col 10 of module Demo>: 3:7",
            "End of statistics.",
        ]

        without_final = "\n".join(mid_run + completed)
        self.assertEqual(
            run_tlc.parse_coverage_output(without_final), (False, [], [], [])
        )
        res = self._run_mocked_tlc(without_final, strict=True)
        self.assertEqual(res["status"], "error")
        self.assertTrue(res.get("coverage_finding"))
        self.assertEqual(run_tlc.exit_code_for(res), 2)

        with_final = "\n".join(mid_run + completed[:1] + final + completed[1:])
        complete, actions, _, _ = run_tlc.parse_coverage_output(with_final)
        self.assertTrue(complete)
        self.assertEqual([row["total"] for row in actions], [1, 7])
        self.assertEqual(
            run_tlc.exit_code_for(self._run_mocked_tlc(with_final, strict=True)), 0
        )

        # A run that did not complete still reports the last block TLC printed.
        complete, actions, _, _ = run_tlc.parse_coverage_output(
            "\n".join(mid_run + final)
        )
        self.assertTrue(complete)
        self.assertEqual([row["total"] for row in actions], [1, 7])

    def test_unrecognized_action_shaped_row_fails_closed_exit_two(self) -> None:
        weird_row = (
            "<FutureAction line 40, col 1 to line 44, col 8 of module Demo> => 3/7"
        )
        stdout = "\n".join(
            [
                "TLC2 Version 2.25",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                weird_row,
                "End of statistics.",
                "5 states generated, 3 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 2.",
            ]
        )
        complete, actions, _, unrecognized = run_tlc.parse_coverage_output(stdout)
        self.assertTrue(complete)
        self.assertEqual(len(actions), 1)
        self.assertEqual(unrecognized, [weird_row])

        res = self._run_mocked_tlc(stdout, strict=True)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["unrecognized_coverage_rows"], [weird_row])
        self.assertTrue(res.get("coverage_finding"))
        self.assertEqual(run_tlc.exit_code_for(res), 2)

    def test_zero_parsed_actions_in_closed_coverage_block_fails_closed_exit_two(
        self,
    ) -> None:
        stdout = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "----------------------------------------",
                "End of statistics.",
                "1 states generated, 1 distinct states found, 0 states left on queue.",
                "The depth of the complete state graph search is 1.",
            ]
        )
        complete, actions, dead, unrec = run_tlc.parse_coverage_output(stdout)
        self.assertTrue(complete)
        self.assertEqual(actions, [])
        self.assertEqual(dead, [])
        self.assertEqual(unrec, [])

        res = self._run_mocked_tlc(stdout, strict=True)
        self.assertEqual(res["status"], "error")
        self.assertTrue(res.get("coverage_finding"))
        self.assertIn("zero actions", res["error_summary"])
        self.assertEqual(run_tlc.exit_code_for(res), 2)

    def test_missing_state_counts_or_depth_fails_closed_under_strict(self) -> None:
        missing_stats = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                "<Step line 8, col 1 to line 9, col 10 of module Demo>: 2:4",
                "End of statistics.",
                "The depth of the complete state graph search is 2.",
            ]
        )
        res_no_stats = self._run_mocked_tlc(missing_stats, strict=True)
        self.assertEqual(res_no_stats["status"], "error")
        self.assertTrue(res_no_stats.get("coverage_finding"))
        self.assertIn("states_generated", res_no_stats["error_summary"])
        self.assertEqual(run_tlc.exit_code_for(res_no_stats), 2)

        missing_depth = "\n".join(
            [
                "TLC2 Version 2.19",
                "Model checking completed. No error has been found.",
                "The coverage statistics at 2026-01-01 00:00:00",
                "<Init line 5, col 1 to line 6, col 10 of module Demo>: 1:1",
                "<Step line 8, col 1 to line 9, col 10 of module Demo>: 2:4",
                "End of statistics.",
                "5 states generated, 3 distinct states found, 0 states left on queue.",
            ]
        )
        res_no_depth = self._run_mocked_tlc(missing_depth, strict=True)
        self.assertEqual(res_no_depth["status"], "error")
        self.assertTrue(res_no_depth.get("coverage_finding"))
        self.assertIn("depth", res_no_depth["error_summary"])
        self.assertEqual(run_tlc.exit_code_for(res_no_depth), 2)


class RunTlcLiveTests(unittest.TestCase):
    def setUp(self) -> None:
        _require_verified_tlc(self)

    def _write_minimal_model(
        self,
        directory: Path,
        name: str = "ModelA",
        extends_helper: Optional[str] = None,
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        extends_line = f"EXTENDS {extends_helper}\n" if extends_helper else ""
        init_val = "HelperZero" if extends_helper else "0"
        (directory / f"{name}.tla").write_text(
            f"---- MODULE {name} ----\n"
            f"{extends_line}"
            "VARIABLE state\n"
            "TypeOK == state \\in {0, 1}\n"
            f"Init == state = {init_val}\n"
            "Advance == state = 0 /\\ state' = 1\n"
            "Done == state = 1 /\\ UNCHANGED state\n"
            "Next == Advance \\/ Done\n"
            "Spec == Init /\\ [][Next]_state\n"
            "====\n",
            encoding="utf-8",
        )
        (directory / f"{name}.cfg").write_text(
            "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n",
            encoding="utf-8",
        )

    def test_live_atomic_file_lock_strict_leaves_zero_artifacts(self) -> None:
        example_dir = REPO_ROOT / "examples" / "atomic-file-lock"
        spec = example_dir / "AtomicFileLock.tla"
        before_example = sorted(p.name for p in example_dir.iterdir())
        before_root = sorted(p.name for p in REPO_ROOT.iterdir())

        proc = _run_cli([str(spec), "--strict"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "pass")
        self.assertTrue(payload["jar_verified"])
        self.assertEqual(payload["dead_actions"], [])
        self.assertGreater(payload["states_generated"], 0)
        self.assertGreater(payload["distinct_states"], 0)
        self.assertGreater(payload["depth"], 0)

        after_example = sorted(p.name for p in example_dir.iterdir())
        after_root = sorted(p.name for p in REPO_ROOT.iterdir())
        self.assertEqual(after_example, before_example)
        self.assertEqual(after_root, before_root)
        self.assertFalse((example_dir / "states").exists())
        self.assertFalse((REPO_ROOT / "states").exists())
        self.assertEqual(list(example_dir.glob("*_TTrace_*")), [])
        self.assertEqual(list(REPO_ROOT.glob("*_TTrace_*")), [])

    def test_all_strict_zero_specs_exits_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-all-empty-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "README.md").write_text("# Empty\n", encoding="utf-8")
            _git_commit_all(repo, "Initial commit")

            proc = _run_cli(["--all", "--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "no_models")

    def test_all_strict_orphan_cfg_exits_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-orphan-cfg-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            self._write_minimal_model(repo / "specs", "ModelA")
            (repo / "specs" / "Orphan.cfg").write_text(
                "SPECIFICATION Spec\n", encoding="utf-8"
            )
            _git_commit_all(repo, "Add model and orphan cfg")

            proc = _run_cli(["--all", "--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "orphans")
            self.assertEqual(
                payload["orphans"]["cfg_without_tla"], ["specs/Orphan.cfg"]
            )

    def test_all_strict_unregistered_orphan_tla_exits_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-orphan-tla-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "specs").mkdir(parents=True, exist_ok=True)
            (repo / "specs" / "Helper.tla").write_text(
                "---- MODULE Helper ----\nHelperZero == 0\n====\n",
                encoding="utf-8",
            )
            self._write_minimal_model(repo / "specs", "ModelA", extends_helper="Helper")
            _git_commit_all(repo, "Add model and unregistered helper")

            proc = _run_cli(["--all", "--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "orphans")
            self.assertEqual(
                payload["orphans"]["tla_without_cfg"], ["specs/Helper.tla"]
            )

    def test_all_strict_declared_helper_module_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-test-helper-ok-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "specs").mkdir(parents=True, exist_ok=True)
            (repo / "specs" / "Helper.tla").write_text(
                "---- MODULE Helper ----\nHelperZero == 0\n====\n",
                encoding="utf-8",
            )
            self._write_minimal_model(repo / "specs", "ModelA", extends_helper="Helper")
            (repo / "tla.lock.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "helper_modules": ["specs/Helper.tla"],
                        "models": {},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            _git_commit_all(repo, "Add model with declared helper module")

            proc_lock = _run_cli(["--all", "--repo", str(repo), "--strict"])
            self.assertEqual(
                proc_lock.returncode, 0, proc_lock.stdout + proc_lock.stderr
            )
            payload_lock = json.loads(proc_lock.stdout)
            self.assertEqual(payload_lock["status"], "pass")
            self.assertEqual(payload_lock["helper_modules"], ["specs/Helper.tla"])
            self.assertEqual(payload_lock["orphans"]["tla_without_cfg"], [])
            self.assertEqual(payload_lock["orphans"]["cfg_without_tla"], [])

            # Also verify --helper-module works without tla.lock.json.
            (repo / "tla.lock.json").unlink()
            _git_commit_all(repo, "Remove lock file")
            proc_flag = _run_cli(
                [
                    "--all",
                    "--repo",
                    str(repo),
                    "--strict",
                    "--helper-module",
                    "specs/Helper.tla",
                ]
            )
            self.assertEqual(
                proc_flag.returncode, 0, proc_flag.stdout + proc_flag.stderr
            )
            payload_flag = json.loads(proc_flag.stdout)
            self.assertEqual(payload_flag["status"], "pass")
            self.assertEqual(payload_flag["helper_modules"], ["specs/Helper.tla"])


if __name__ == "__main__":
    unittest.main()
