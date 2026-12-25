"""Tests for tools/tla/check_spec_drift.py."""

from __future__ import annotations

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
from typing import Any, Dict, Optional, Sequence
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools" / "tla"
DRIFT_SCRIPT = TOOLS_DIR / "check_spec_drift.py"


def _load_drift() -> Any:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    return importlib.import_module("check_spec_drift")


check_spec_drift: Any = _load_drift()


def _run_cli(
    args: Sequence[str], env: Optional[Dict[str, str]] = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(DRIFT_SCRIPT), *args],
        cwd=str(REPO_ROOT),
        env={**os.environ, **(env or {})},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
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


class CheckSpecDriftTests(unittest.TestCase):
    def test_argparse_error_exits_one(self) -> None:
        for bad_args in ([], ["--unknown-flag"], ["--repo", ".", "--format", "xml"]):
            with self.subTest(args=bad_args):
                proc = _run_cli(bad_args)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("error:", proc.stderr)

        with mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as ctx:
                check_spec_drift.main([])
        self.assertEqual(ctx.exception.code, 1)

    def test_zero_specs_under_strict_exits_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-zero-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            _commit_all(repo, "Initial commit")

            proc_strict = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc_strict.returncode, 2, proc_strict.stdout)
            payload = json.loads(proc_strict.stdout)
            self.assertEqual(payload["status"], "no_specs")
            self.assertEqual(payload["total_specs"], 0)

            proc_relaxed = _run_cli(["--repo", str(repo)])
            self.assertEqual(proc_relaxed.returncode, 0, proc_relaxed.stdout)
            payload_relaxed = json.loads(proc_relaxed.stdout)
            self.assertEqual(payload_relaxed["status"], "no_specs")

    def test_ambiguous_basename_anchor_fails_under_strict(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-ambig-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "a").mkdir()
            (repo / "b").mkdir()
            (repo / "specs").mkdir()
            (repo / "a" / "index.ts").write_text(
                "export const a = 1;\n", encoding="utf-8"
            )
            (repo / "b" / "index.ts").write_text(
                "export const b = 2;\n", encoding="utf-8"
            )
            (repo / "specs" / "App.tla").write_text(
                "---- MODULE App ----\n\\* @covers: a/index.ts\n\\* index.ts:1\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add ambiguous basename anchor")

            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "failed")
            spec_row = payload["specs"][0]
            self.assertEqual(spec_row["status"], "ambiguous_anchors")
            self.assertEqual(len(spec_row["ambiguous_anchors"]), 1)
            self.assertEqual(spec_row["ambiguous_anchors"][0]["ref"], "index.ts:1")
            self.assertEqual(
                spec_row["ambiguous_anchors"][0]["candidates"],
                ["a/index.ts", "b/index.ts"],
            )

    def test_non_ancestor_sync_commit_fails_closed_exit_two(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-nonanc-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            _commit_all(repo, "Base commit")

            _git(repo, "checkout", "-b", "orphaned-feature")
            (repo / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
            orphan_sha = _commit_all(repo, "Commit only on feature branch")

            _git(repo, "checkout", "main")
            (repo / "specs").mkdir()
            (repo / "specs" / "App.tla").write_text(
                "---- MODULE App ----\n"
                f"\\* @sync-commit: {orphan_sha}\n"
                "\\* @covers: src/app.py\n"
                "\\* src/app.py:1\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec pinning non-ancestor SHA")

            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "failed")
            spec_row = payload["specs"][0]
            self.assertEqual(spec_row["status"], "broken_anchors")
            reason = spec_row["broken_anchors"][0]["reason"]
            self.assertIn("not an ancestor of HEAD", reason)
            self.assertIn("omit @sync-commit", reason)

    def test_arbitrary_tracked_extensions_and_missing_file_anchor(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-ext-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            for rel, body in (
                ("src/Main.kt", "fun main() {\n  println(1)\n}\n"),
                ("infra/main.tf", 'resource "null_resource" "ok" {}\n'),
                ("api/service.proto", 'syntax = "proto3";\nmessage Ping {}\n'),
            ):
                target = repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")

            spec = repo / "specs" / "MultiLang.tla"
            spec.parent.mkdir(parents=True, exist_ok=True)
            spec.write_text(
                "---- MODULE MultiLang ----\n"
                "\\* src/Main.kt:1\n"
                "\\* infra/main.tf:1\n"
                "\\* api/service.proto:1\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add multi-language tracked anchors")

            proc_ok = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            payload_ok = json.loads(proc_ok.stdout)
            self.assertEqual(payload_ok["status"], "in_sync")
            self.assertEqual(
                payload_ok["specs"][0]["covered_files"],
                ["api/service.proto", "infra/main.tf", "src/Main.kt"],
            )
            self.assertEqual(payload_ok["specs"][0]["anchor_count"], 3)

            # Adding a broken anchor to a nonexistent Kotlin file must fail with exit 2.
            spec.write_text(
                spec.read_text(encoding="utf-8").replace(
                    "====",
                    "\\* src/Missing.kt:1\n====",
                ),
                encoding="utf-8",
            )
            _commit_all(repo, "Add missing anchor")

            proc_bad = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc_bad.returncode, 2, proc_bad.stdout + proc_bad.stderr)
            payload_bad = json.loads(proc_bad.stdout)
            self.assertEqual(payload_bad["status"], "failed")
            broken = payload_bad["specs"][0]["broken_anchors"]
            self.assertEqual(len(broken), 1)
            self.assertEqual(broken[0]["ref"], "src/Missing.kt:1")

    def _check_comment(self, comment: str) -> tuple[int, Any]:
        """Check one comment line in a repo with src/app.py (3 lines) and src/lib/."""
        with tempfile.TemporaryDirectory(prefix="tla-drift-ref-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src" / "lib").mkdir(parents=True)
            (repo / "specs").mkdir()
            (repo / "src" / "app.py").write_text("a\nb\nc\n", encoding="utf-8")
            (repo / "src" / "lib" / "x.py").write_text("x\n", encoding="utf-8")
            (repo / "specs" / "Ref.tla").write_text(
                f"---- MODULE Ref ----\n\\* src/lib/x.py:1\n\\* {comment}\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec")
            proc = _run_cli(["--repo", str(repo), "--strict"])
            return proc.returncode, json.loads(proc.stdout)["specs"][0]

    def _check_spec_text(self, repo: Path, *lines: str) -> Any:
        """Commit a spec with these lines beside a few source files, then check it."""
        _init_git_repo(repo)
        for rel in ("app.py", "lock.py", "Makefile", "src/lib/x.py"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("a\nb\nc\n", encoding="utf-8")
        body = "\n".join(("---- MODULE Ref ----", *lines, "===="))
        (repo / "Ref.tla").write_text(body + "\n", encoding="utf-8")
        _commit_all(repo, "Add spec")
        proc = _run_cli(["--repo", str(repo), "--strict"])
        return json.loads(proc.stdout)["specs"][0]

    def test_block_comments_are_read_like_line_comments(self) -> None:
        for lines, covered, broken in (
            (["(* At src/lib/x.py:2 and app.py:9. *)"], 2, ["app.py:9"]),
            (
                ["(* app.py:9", "   (* two *) src/lib/x.py:9", "*)"],
                2,
                ["app.py:9", "src/lib/x.py:9"],
            ),
            (["(* never closed", "app.py:9"], 1, ["app.py:9"]),
            (["(* a *) Init == TRUE (* app.py:9 *)"], 1, ["app.py:9"]),
            (["(* --algorithm A", "  \\* app.py:9", "*)"], 1, ["app.py:9"]),
            (['Init == x = "(*"', "\\* app.py:1", 'Next == x = "app.py:9 *)"'], 1, []),
        ):
            with self.subTest(lines=lines), tempfile.TemporaryDirectory() as td:
                row = self._check_spec_text(Path(td), *lines)
                self.assertEqual([b["ref"] for b in row["broken_anchors"]], broken)
                self.assertEqual(len(row["covered_files"]), covered, row)
                for item in row["broken_anchors"]:
                    text = (Path(td) / "Ref.tla").read_text(encoding="utf-8")
                    line = text.split("\n")[item["spec_line"] - 1]
                    self.assertIn(item["ref"], line)

    def test_covers_line_reads_every_path_or_reports_it(self) -> None:
        for line, covered, broken in (
            ("\\* @covers: app.py", ["app.py"], []),
            ("\\* @covers: app.py:1", ["app.py"], []),
            ("\\* @covers: app.py#L1", ["app.py"], []),
            ("\\* @covers: Makefile", ["Makefile"], []),
            ("\\* @covers: app.py (the lock)", ["app.py"], []),
            ("\\* @covers: app.py - see lock.py", ["app.py"], []),
            ("\\* @covers: app.py, lock.py", ["app.py", "lock.py"], []),
            ("\\* @covers: app.py lock.py", ["app.py", "lock.py"], []),
            ("\\* @covers: app.py, gone.py", ["app.py"], ["gone.py"]),
            (
                "\\* @covers: app.py, Makefile, lock.py",
                ["Makefile", "app.py", "lock.py"],
                [],
            ),
            ("\\* @covers: app.py Makefile", ["Makefile", "app.py"], []),
            ("\\* @covers: app.py gone.py", ["app.py"], ["gone.py"]),
            ("\\* @covers: app.py, Gonefile (old)", ["app.py"], ["Gonefile"]),
            ("\\* @covers: app.py the lock, held", ["app.py"], []),
            ("\\* @covers: app.py,", ["app.py"], []),
            ("\\* @covers: ,", [], ["@covers:"]),
            ("\\* @covers: gone.py - the lock", [], ["gone.py"]),
            ("\\* @covers: src/gone.py (the lock)", [], ["src/gone.py"]),
            ("\\* @covers: the lock", [], ["the"]),
            ("\\* @covers:", [], ["@covers:"]),
            ("(* @covers: app.py *)", ["app.py"], []),
            ("(* @covers: gone.py *)", [], ["gone.py"]),
            ("(***\n * @covers: app.py  *\n ***)", ["app.py"], []),
            ("(*\n  \\* @covers: gone.py\n*)", [], ["gone.py"]),
        ):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as td:
                row = self._check_spec_text(Path(td), line, "\\* src/lib/x.py:1")
                self.assertEqual([b["ref"] for b in row["broken_anchors"]], broken)
                self.assertEqual(row["covered_files"], [*covered, "src/lib/x.py"])

    def test_sync_commit_must_not_move_with_the_code(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-ref-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            base = _commit_all(repo, "Base commit")
            _git(repo, "tag", "v1")
            _git(repo, "tag", "-a", "v1-annotated", "-m", "v1")
            for ref, status in (
                (base, "stale"),
                (base[:10].upper(), "stale"),
                ("v1", "stale"),
                ("tags/v1", "stale"),
                ("refs/tags/v1", "stale"),
                ("v1-annotated", "stale"),
                ("HEAD", "broken_anchors"),
                ("@", "broken_anchors"),
                ("HEAD~0", "broken_anchors"),
                ("main", "broken_anchors"),
                ("refs/heads/main", "broken_anchors"),
            ):
                with self.subTest(ref=ref):
                    (repo / "app.py").write_text(f"x = '{ref}'\n", encoding="utf-8")
                    (repo / "App.tla").write_text(
                        "---- MODULE App ----\n\\* @covers: app.py\n"
                        f"(***\n * @sync-commit: {ref}  *\n ***)\n"
                        f"\\* @sync-commit: {base} is ignored, the first one counts\n"
                        "====\n",
                        encoding="utf-8",
                    )
                    _commit_all(repo, "Change the code and the spec")
                    proc = _run_cli(["--repo", str(repo), "--strict"])
                    row = json.loads(proc.stdout)["specs"][0]
                    self.assertEqual((proc.returncode, row["status"]), (2, status), row)
                    if status == "broken_anchors":
                        reason = row["broken_anchors"][0]["reason"]
                        self.assertIn("commit hash or a tag", reason)

    def test_shallow_clone_is_an_error_unless_it_shows_the_last_spec_change(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-shallow-") as td:
            repo = Path(td) / "full"
            _init_git_repo(repo)
            spec = "---- MODULE App ----\n\\* @covers: app.py\n====\n"
            (repo / "app.py").write_text("x = 0\n", encoding="utf-8")
            _commit_all(repo, "Base commit")
            (repo / "App.tla").write_text(spec, encoding="utf-8")
            _commit_all(repo, "Add spec")
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _commit_all(repo, "Change the code")

            def check(depth: int, *args: str) -> "subprocess.CompletedProcess[str]":
                clone = Path(td) / f"depth-{len(list(Path(td).iterdir()))}"
                _git(repo, "clone", f"--depth={depth}", repo.as_uri(), str(clone))
                return _run_cli(["--repo", str(clone), "--strict", *args])

            # The code changed after the spec, whatever the clone can see.
            for depth in (1, 2):
                proc = check(depth, "--format", "text")
                self.assertEqual(proc.returncode, 1, proc.stdout)
                self.assertIn("git fetch --unshallow", proc.stdout)
            self.assertEqual(check(3).returncode, 2)

            (repo / "App.tla").write_text(spec + "\n(* v2 *)\n", encoding="utf-8")
            _commit_all(repo, "Update the spec")
            self.assertEqual(check(1).returncode, 1)
            self.assertEqual(check(2).returncode, 0)

            # A pinned commit does not depend on the history of the spec.
            pin = _git(repo, "rev-parse", "HEAD")
            (repo / "App.tla").write_text(
                spec + f"\\* @sync-commit: {pin}\n", encoding="utf-8"
            )
            _commit_all(repo, "Pin the spec")
            self.assertEqual(check(2).returncode, 0)
            self.assertEqual(check(1).returncode, 2)

    def test_deleted_covered_file_is_reported_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-deleted-") as td:
            repo = Path(td)
            self._check_spec_text(repo, "\\* @covers: src/lib/x.py")
            _git(repo, "rm", "src/lib/x.py")
            _commit_all(repo, "Delete the file")
            proc = _run_cli(["--repo", str(repo), "--strict"])
            row = json.loads(proc.stdout)["specs"][0]
            self.assertEqual(
                [b["ref"] for b in row["broken_anchors"]], ["src/lib/x.py"]
            )

    def test_text_output_names_every_broken_reference(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-text-") as td:
            repo = Path(td)
            self._check_spec_text(repo, "\\* @covers: gone.py", "\\* app.py:9")
            proc = _run_cli(["--repo", str(repo), "--strict", "--format", "text"])
            self.assertIn("    gone.py: covered file missing or unsafe\n", proc.stdout)
            self.assertIn("    app.py:9: line 9 exceeds file length 3", proc.stdout)

    def test_path_at_the_end_of_a_sentence_is_covered(self) -> None:
        for comment in (
            "Models src/app.py.",
            "Models src/app.py. Then more.",
            "See src/app.py...",
        ):
            with self.subTest(comment=comment):
                code, row = self._check_comment(comment)
                self.assertEqual(code, 0, row)
                self.assertEqual(row["covered_files"], ["src/app.py", "src/lib/x.py"])

    def test_anchor_counts_whatever_follows_the_line_number(self) -> None:
        for suffix in ("-ish", "-", "_x", "b", ""):
            with self.subTest(suffix=suffix):
                code, row = self._check_comment(f"At src/app.py:3{suffix} it starts")
                self.assertEqual((code, row["anchor_count"]), (0, 2), row)
                code, row = self._check_comment(f"At src/app.py:99{suffix} it starts")
                self.assertEqual(code, 2, row)
                self.assertEqual(
                    [b["ref"] for b in row["broken_anchors"]], ["src/app.py:99"]
                )

    def test_image_tags_and_directories_are_not_file_references(self) -> None:
        for comment in (
            "Runs in library/node:20-alpine",
            "Runs in library/node:20",
            "Runs in docker.io/library/python:3.12",
            "Listens on localhost/app:5000",
            "Everything in src/lib is modeled",
            "Everything in src/lib/... is modeled",
        ):
            with self.subTest(comment=comment):
                code, row = self._check_comment(comment)
                self.assertEqual((code, row["anchor_count"]), (0, 1), row)
                self.assertEqual(row["covered_files"], ["src/lib/x.py"])

    def test_missing_file_is_reported_unless_it_looks_like_an_image(self) -> None:
        for comment in (
            "At src/Makefile:3",
            "At src/lib/Makefile:3",
            "At gone/Main.kt:3",
        ):
            with self.subTest(comment=comment):
                code, row = self._check_comment(comment)
                self.assertEqual((code, len(row["broken_anchors"])), (2, 1), row)

    def test_anchor_into_a_folder_deleted_later_is_reported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-folder-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "deploy").mkdir()
            (repo / "deploy" / "Caddyfile").write_text("a\n", encoding="utf-8")
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "App.tla").write_text(
                "---- MODULE App ----\n\\* app.py:1\n\\* deploy/Caddyfile:1\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec")
            _git(repo, "rm", "-r", "deploy")
            _commit_all(repo, "Delete the folder")
            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            row = json.loads(proc.stdout)["specs"][0]
            self.assertEqual(
                [b["ref"] for b in row["broken_anchors"]], ["deploy/Caddyfile:1"]
            )

    def test_spec_edit_does_not_hide_an_anchor_into_a_deleted_folder(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-hidden-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "deploy").mkdir()
            (repo / "deploy" / "Caddyfile").write_text("a\n", encoding="utf-8")
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            spec = repo / "App.tla"
            text = (
                "---- MODULE App ----\n\\* app.py:1\n\\* deploy/Caddyfile:1\n"
                "Init == x = 0\n====\n"
            )
            spec.write_text(text, encoding="utf-8")
            _commit_all(repo, "Add spec")
            _git(repo, "checkout", "-b", "change")
            _git(repo, "rm", "-r", "deploy")
            spec.write_text(text.replace("x = 0", "x = 1"), encoding="utf-8")
            _commit_all(repo, "Edit the spec and delete the folder")
            for extra in ([], ["--pr-base", "main"]):
                proc = _run_cli(["--repo", str(repo), "--strict", *extra])
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                row = json.loads(proc.stdout)["specs"][0]
                self.assertEqual(
                    [b["ref"] for b in row["broken_anchors"]], ["deploy/Caddyfile:1"]
                )

    def test_anchor_into_a_folder_that_is_not_committed_yet_is_checked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-staged-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "App.tla").write_text(
                "---- MODULE App ----\n\\* app.py:1\n\\* deploy/Makefile:99\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec")

            def check() -> tuple[int, list[str]]:
                proc = _run_cli(["--repo", str(repo), "--strict"])
                row = json.loads(proc.stdout)["specs"][0]
                return proc.returncode, [b["reason"] for b in row["broken_anchors"]]

            self.assertEqual(check(), (0, []))
            target = repo / "deploy" / "Makefile"
            target.parent.mkdir()
            target.write_text("all:\n", encoding="utf-8")
            on_disk = check()
            self.assertEqual(on_disk, (2, ["file is not tracked by git"]))
            _git(repo, "add", "deploy")
            staged = check()
            self.assertEqual(staged[0], 2)
            self.assertIn("line", staged[1][0])
            target.unlink()
            target.parent.rmdir()
            self.assertEqual(check(), (2, ["file missing or outside repo"]))

    def test_anchor_into_a_folder_added_after_the_pin_is_reported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-newer-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            pin = _commit_all(repo, "Base")
            (repo / "deploy").mkdir()
            (repo / "deploy" / "Caddyfile").write_text("a\n", encoding="utf-8")
            (repo / "App.tla").write_text(
                f"---- MODULE App ----\n\\* @sync-commit: {pin}\n"
                "\\* app.py:1\n\\* deploy/Makefile:1\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec and folder")
            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            row = json.loads(proc.stdout)["specs"][0]
            self.assertEqual(
                [b["ref"] for b in row["broken_anchors"]], ["deploy/Makefile:1"]
            )

    def test_pr_mode_counts_a_space_inside_a_string_as_an_update(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-string-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            code, spec = repo / "app.py", repo / "App.tla"
            text = (
                '---- MODULE App ----\n\\* app.py:1 "c d"\n(* (* x *) "e f" *)\n'
                '(* 5" wide *) Init == s = "a b" \\* 5" wide\n====\n'
            )
            code.write_text("S = 'a b'\n", encoding="utf-8")
            spec.write_text(text, encoding="utf-8")
            _commit_all(repo, "Add spec")
            _git(repo, "checkout", "-b", "change")
            code.write_text("S = 'ab'\n", encoding="utf-8")
            for new, expected in (
                (text.replace('s = "a b"', 's  =  "a b"'), 2),
                (text.replace('"c d"', '"cd"'), 2),
                (text.replace('"e f"', '"ef"'), 2),
                (text.replace('"a b"', '"ab"'), 0),
            ):
                spec.write_text(new, encoding="utf-8")
                _commit_all(repo, "Edit")
                proc = _run_cli(["--repo", str(repo), "--strict", "--pr-base", "main"])
                self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)

    def test_file_named_in_a_comment_and_deleted_later_is_reported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-gone-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "src" / "old.py").write_text("y = 1\n", encoding="utf-8")
            (repo / "App.tla").write_text(
                "---- MODULE App ----\n\\* src/app.py:1\n\\* Models src/old.py.\n====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add spec")
            _git(repo, "rm", "src/old.py")
            _commit_all(repo, "Delete a covered file")
            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            row = json.loads(proc.stdout)["specs"][0]
            self.assertEqual([b["ref"] for b in row["broken_anchors"]], ["src/old.py"])

    def test_pr_mode_rejects_whitespace_only_spec_edit_and_accepts_substantive_edit(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-pr-ws-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src").mkdir()
            (repo / "specs").mkdir()
            code_file = repo / "src" / "worker.py"
            spec_file = repo / "specs" / "Worker.tla"
            code_file.write_text("STATE = 'idle'\n", encoding="utf-8")
            spec_file.write_text(
                "---- MODULE Worker ----\n"
                "\\* @covers: src/worker.py\n"
                "\\* src/worker.py:1\n"
                "VARIABLE state\n"
                "Init == state = 0\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Initial worker and spec")

            _git(repo, "checkout", "-b", "feat/ws-only")
            code_file.write_text("STATE = 'running'\n", encoding="utf-8")
            # Edit spec with only trailing spaces and blank lines.
            spec_file.write_text(
                "---- MODULE Worker ----   \n"
                "\n"
                "\\* @covers: src/worker.py\n"
                "\\* src/worker.py:1\n"
                "VARIABLE state   \n"
                "\n"
                "Init == state = 0\n"
                "====\n\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Code edit with whitespace-only spec diff")

            proc_ws = _run_cli(["--repo", str(repo), "--strict", "--pr-base", "main"])
            self.assertEqual(proc_ws.returncode, 2, proc_ws.stdout + proc_ws.stderr)
            payload_ws = json.loads(proc_ws.stdout)
            self.assertEqual(payload_ws["status"], "failed")
            self.assertEqual(payload_ws["specs"][0]["status"], "stale")
            self.assertFalse(payload_ws["specs"][0]["pr_spec_updated"])

            # Now make a substantive edit to the spec on the PR branch.
            spec_file.write_text(
                spec_file.read_text(encoding="utf-8").replace(
                    "Init == state = 0",
                    "Init == state = 0\nRunning == state = 1",
                ),
                encoding="utf-8",
            )
            _commit_all(repo, "Substantive spec update")

            proc_ok = _run_cli(["--repo", str(repo), "--strict", "--pr-base", "main"])
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            payload_ok = json.loads(proc_ok.stdout)
            self.assertEqual(payload_ok["status"], "in_sync")
            self.assertTrue(payload_ok["specs"][0]["pr_spec_updated"])

    def test_untracked_tla_file_is_ignored_by_git_ls_files_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-untracked-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "src").mkdir()
            (repo / "specs").mkdir()
            (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "specs" / "Tracked.tla").write_text(
                "---- MODULE Tracked ----\n"
                "\\* @covers: src/app.py\n"
                "\\* src/app.py:1\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Commit tracked spec")

            # Leave an untracked broken spec in the working tree.
            (repo / "specs" / "UntrackedBroken.tla").write_text(
                "---- MODULE UntrackedBroken ----\n\\* src/nonexistent.py:99\n====\n",
                encoding="utf-8",
            )

            proc = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "in_sync")
            self.assertEqual(payload["total_specs"], 1)
            self.assertEqual(payload["specs"][0]["spec"], "specs/Tracked.tla")

    def test_full_squash_merge_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-squash-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            _commit_all(repo, "Initial main commit")

            # Feature branch adds covered code and in-repo spec (without @sync-commit).
            _git(repo, "checkout", "-b", "feat/add-lock")
            (repo / "src").mkdir()
            (repo / "specs").mkdir()
            code = repo / "src" / "lock.py"
            spec = repo / "specs" / "Lock.tla"
            code.write_text("def acquire():\n    return True\n", encoding="utf-8")
            _commit_all(repo, "WIP code")

            spec.write_text(
                "---- MODULE Lock ----\n"
                "\\* @covers: src/lock.py\n"
                "\\* src/lock.py:1-2\n"
                "VARIABLE held\n"
                "Init == held = FALSE\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Add Lock.tla spec")

            # Squash-merge feature branch onto main.
            _git(repo, "checkout", "main")
            _git(repo, "merge", "--squash", "feat/add-lock")
            _git(repo, "commit", "-m", "Squash merge lock implementation and spec")
            _git(repo, "branch", "-D", "feat/add-lock")

            proc_main = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(
                proc_main.returncode, 0, proc_main.stdout + proc_main.stderr
            )
            payload_main = json.loads(proc_main.stdout)
            self.assertEqual(payload_main["status"], "in_sync")
            self.assertEqual(
                payload_main["specs"][0]["sync_commit_source"], "git_last_modified"
            )

            # Next PR edits covered code only -> --pr-base main must fail with exit 2.
            _git(repo, "checkout", "-b", "feat/code-only")
            code.write_text(
                "def acquire():\n    return True\n\ndef release():\n    return None\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Edit covered code without updating spec")

            proc_pr_stale = _run_cli(
                ["--repo", str(repo), "--strict", "--pr-base", "main"]
            )
            self.assertEqual(
                proc_pr_stale.returncode, 2, proc_pr_stale.stdout + proc_pr_stale.stderr
            )
            payload_stale = json.loads(proc_pr_stale.stdout)
            self.assertEqual(payload_stale["status"], "failed")
            self.assertEqual(payload_stale["specs"][0]["status"], "stale")
            self.assertEqual(
                payload_stale["specs"][0]["diff_changed_files"], ["src/lock.py"]
            )

            # Updating the spec substantively makes the PR green and squash-merge green.
            spec.write_text(
                "---- MODULE Lock ----\n"
                "\\* @covers: src/lock.py\n"
                "\\* src/lock.py:1-5\n"
                "VARIABLE held\n"
                "Init == held = FALSE\n"
                "Release == held' = FALSE\n"
                "====\n",
                encoding="utf-8",
            )
            _commit_all(repo, "Sync spec with release()")

            proc_pr_ok = _run_cli(
                ["--repo", str(repo), "--strict", "--pr-base", "main"]
            )
            self.assertEqual(
                proc_pr_ok.returncode, 0, proc_pr_ok.stdout + proc_pr_ok.stderr
            )

            _git(repo, "checkout", "main")
            _git(repo, "merge", "--squash", "feat/code-only")
            _git(repo, "commit", "-m", "Squash merge release support")
            proc_after = _run_cli(["--repo", str(repo), "--strict"])
            self.assertEqual(
                proc_after.returncode, 0, proc_after.stdout + proc_after.stderr
            )

    def test_merge_commit_counts_as_one_change_like_a_squash(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-drift-merge-") as td:
            repo = Path(td)
            _init_git_repo(repo)
            code, spec = repo / "app.py", repo / "App.tla"
            text = "---- MODULE App ----\n\\* @covers: app.py\n====\n"
            code.write_text("x = 0\n", encoding="utf-8")
            spec.write_text(text, encoding="utf-8")
            _commit_all(repo, "Base commit")

            def check(*args: str) -> int:
                return _run_cli(["--repo", str(repo), "--strict", *args]).returncode

            # A PR updates both files. A review fix then changes only the code.
            _git(repo, "checkout", "-b", "feat")
            code.write_text("x = 1\n", encoding="utf-8")
            spec.write_text(text + "\\* v1\n", encoding="utf-8")
            _commit_all(repo, "Change the code and the spec")
            code.write_text("x = 2\n", encoding="utf-8")
            _commit_all(repo, "Review fix")
            self.assertEqual(check("--pr-base", "main"), 0)
            _git(repo, "checkout", "main")
            _git(repo, "merge", "--no-ff", "-m", "Merge feat", "feat")
            self.assertEqual(check(), 0)

            # A merge that brings only code still leaves the spec behind.
            _git(repo, "checkout", "-b", "code-only")
            code.write_text("x = 3\n", encoding="utf-8")
            _commit_all(repo, "Change only the code")
            self.assertEqual(check("--pr-base", "main"), 2)
            _git(repo, "checkout", "main")
            _git(repo, "merge", "--no-ff", "-m", "Merge code-only", "code-only")
            self.assertEqual(check(), 2)


class CheckSpecDriftEnvironmentTests(unittest.TestCase):
    """The result does not depend on the person, the machine or the Git settings."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="tla-drift-env-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "Repo"
        _init_git_repo(self.repo)
        self.code = self.repo / "src" / "app.py"
        self.spec = self.repo / "specs" / "App.tla"
        for path, text in (
            (self.code, "X = 1\n"),
            (self.spec, "---- MODULE App ----\n\\* @covers: src/app.py\n====\n"),
        ):
            path.parent.mkdir()
            path.write_text(text, encoding="utf-8")
        _commit_all(self.repo, "Add app and spec")

    def _drift(
        self, *args: str, env: Optional[Dict[str, str]] = None
    ) -> subprocess.CompletedProcess[str]:
        return _run_cli(["--repo", str(self.repo), "--strict", *args], env)

    def _edit(self, path: Path, line: str) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)

    def test_a_diff_tool_does_not_decide_whether_the_spec_changed(self) -> None:
        _git(self.repo, "checkout", "-b", "feature")
        self._edit(self.code, "Y = 2\n")
        self._edit(self.spec, "   \n")
        _commit_all(self.repo, "Change the code and only a space in the spec")
        tool = self.root / "tool"
        tool.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
        tool.chmod(0o755)
        self.assertEqual(self._drift("--pr-base", "main").returncode, 2)
        with self.subTest("environment"):
            proc = self._drift(
                "--pr-base", "main", env={"GIT_EXTERNAL_DIFF": str(tool)}
            )
            self.assertEqual(proc.returncode, 2, proc.stdout)
        with self.subTest("setting"):
            _git(self.repo, "config", "diff.external", str(tool))
            self.assertEqual(self._drift("--pr-base", "main").returncode, 2)
            _git(self.repo, "config", "--unset", "diff.external")
        with self.subTest("converter that hides the change"):
            _git(self.repo, "config", "diff.tla.textconv", "true")
            (self.repo / ".git" / "info" / "attributes").write_text("*.tla diff=tla\n")
            self._edit(self.spec, "\\* Reviewed for Y.\n")
            _commit_all(self.repo, "Change the spec")
            proc = self._drift("--pr-base", "main")
            self.assertEqual(proc.returncode, 0, proc.stdout)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
    def test_a_shown_signature_is_not_read_as_a_commit(self) -> None:
        key = self.root / "key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True
        )
        signers = self.root / "signers"
        signers.write_text(f"test@example.com {key.with_suffix('.pub').read_text()}")
        for name, value in (
            ("gpg.format", "ssh"),
            ("user.signingkey", str(key)),
            ("gpg.ssh.allowedSignersFile", str(signers)),
            ("log.showSignature", "true"),
        ):
            _git(self.repo, "config", name, value)
        self._edit(self.spec, "\\* Reviewed.\n")
        _git(self.repo, "commit", "-a", "-S", "-m", "Sign this one")
        self.assertIn("Good", _git(self.repo, "log", "-n", "1", "--format=%H"))
        proc = self._drift()
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_a_file_name_that_is_not_utf_8_is_no_problem(self) -> None:
        blob = _git(self.repo, "hash-object", "-w", "src/app.py")
        subprocess.run(
            ["git", "-C", str(self.repo), "update-index", "-z", "--index-info"],
            input=f"100644 {blob}\tdocs/caf".encode() + b"\xe9.txt\0",
            check=True,
        )
        _git(self.repo, "commit", "-m", "Add a Latin-1 file name")
        proc = self._drift()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr[-300:])
        subprocess.run(
            ["git", "-C", str(self.repo), "update-index", "-z", "--index-info"],
            input=f"100644 {blob}\tcaf".encode() + b"\xe9/app.py\0",
            check=True,
        )
        self._edit(self.spec, "\\* `app.py:1`\n")
        _git(self.repo, "add", "specs/App.tla")
        _git(self.repo, "commit", "-m", "Refer to one of two files")
        proc = self._drift("--format", "text")
        self.assertEqual(proc.returncode, 2, proc.stderr[-300:])
        self.assertIn("could be caf\\udce9/app.py or src/app.py", proc.stdout)

    def test_a_git_problem_is_reported_with_its_reason(self) -> None:
        other_owner = {
            "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1",
            # GitHub's runners set safe.directory to "*".
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        cases = {
            "git was not found": (self.repo, {"PATH": str(self.root)}),
            "dubious ownership": (self.repo, other_owner),
            f"inside the Git repository {self.repo}. Pass --repo {self.repo}": (
                self.repo / "src",
                {},
            ),
            "not a git repository": (self.root, {}),
        }
        for expected, (repo, env) in cases.items():
            with self.subTest(expected):
                proc = _run_cli(["--repo", str(repo), "--format", "text"], env)
                self.assertEqual(proc.returncode, 1, proc.stdout)
                self.assertTrue(proc.stderr.startswith("error: "), proc.stderr[-300:])
                self.assertIn(expected, proc.stderr)

    def test_a_git_call_that_hangs_is_an_error(self) -> None:
        with mock.patch.object(
            check_spec_drift.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("git", 15),
        ):
            payload, code = check_spec_drift.run_drift_check(self.repo)
        self.assertEqual(code, 1)
        self.assertIn("longer than 15 seconds", payload["error"])

    def test_the_path_may_be_written_in_another_letter_case(self) -> None:
        other = self.root / "repo"
        if not other.exists():
            self.skipTest("This file system tells Repo and repo apart")
        proc = _run_cli(["--repo", str(other), "--strict"])
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_text_output_says_what_to_look_at(self) -> None:
        (self.repo / "lib").mkdir()
        (self.repo / "lib" / "app.py").write_text("Z = 1\n", encoding="utf-8")
        (self.repo / "specs" / "Loose.tla").write_text("---- MODULE Loose ----\n====\n")
        self._edit(self.spec, "\\* `app.py:1`\n")
        _commit_all(self.repo, "Add a second app.py")
        first = self._drift("--format", "text").stdout
        self.assertIn("app.py:1: could be lib/app.py or src/app.py", first)
        self.assertIn("names no tracked source file", first)
        self._edit(self.code, "Y = 2\n")
        sha = _commit_all(self.repo, "Change the code")
        second = self._drift("--format", "text").stdout
        self.assertIn(f"src/app.py changed after the spec (commit {sha[:12]})", second)


if __name__ == "__main__":
    unittest.main()
