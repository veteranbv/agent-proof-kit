"""Unit tests for templates/guardrails/worktree_preflight.py and check_rollout_watermark.py."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARDRAILS_DIR = REPO_ROOT / "templates" / "guardrails"
PREFLIGHT_SCRIPT = GUARDRAILS_DIR / "worktree_preflight.py"
WATERMARK_SCRIPT = GUARDRAILS_DIR / "check_rollout_watermark.py"


def _load_guardrail(name: str) -> Any:
    if str(GUARDRAILS_DIR) not in sys.path:
        sys.path.insert(0, str(GUARDRAILS_DIR))
    return importlib.import_module(name)


wp: Any = _load_guardrail("worktree_preflight")
rw: Any = _load_guardrail("check_rollout_watermark")


def _git(repo: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(repo.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "HEAD")


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


class WorktreePreflightTests(unittest.TestCase):
    def test_secondary_worktree_counting_excludes_primary_and_prunable_and_dedupes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="wp-wt-") as td:
            root = Path(td).resolve()
            scan_root = root / "repos"
            repo_a = scan_root / "repo-a"
            _init_repo(repo_a)

            # Repo A: 2 active secondary worktrees + 1 prunable (deleted directory).
            wt_a1 = root / "wt-a1"
            wt_a2 = root / "wt-a2"
            wt_prunable = root / "wt-prunable"
            _git(repo_a, "worktree", "add", "-b", "feat/a1", str(wt_a1), "main")
            _git(repo_a, "worktree", "add", "-b", "feat/a2", str(wt_a2), "main")
            _git(repo_a, "worktree", "add", "-b", "feat/gone", str(wt_prunable), "main")
            shutil.rmtree(wt_prunable)

            # Repo B: initialized with --separate-git-dir + 1 active secondary worktree.
            repo_b = scan_root / "repo-b"
            sep_gitdir = root / "gitdirs" / "repo-b.git"
            repo_b.mkdir(parents=True)
            sep_gitdir.parent.mkdir(parents=True)
            _git(repo_b, "init", "-b", "main", "--separate-git-dir", str(sep_gitdir))
            _git(repo_b, "config", "user.name", "Test User")
            _git(repo_b, "config", "user.email", "test@example.com")
            _git(repo_b, "config", "commit.gpgsign", "false")
            _commit_file(repo_b, "app.txt", "hello\n", "init b")
            wt_b1 = root / "wt-b1"
            _git(repo_b, "worktree", "add", "-b", "feat/b1", str(wt_b1), "main")

            # Passing both repo_a AND its secondary wt_a1 plus scan_root must dedupe cleanly.
            report = wp.count_secondary_worktrees(
                repos=[repo_a, wt_a1],
                scan_roots=[scan_root],
            )
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["repos_checked"], 2)
            self.assertEqual(report["existing_active"], 3)
            self.assertEqual(report["prunable_excluded"], 1)

            # Under default cap 6: 3 existing + 3 planned == 6 passes; + 4 planned == 7 fails (exit 2).
            def healthy_disk(
                paths: Sequence[str],
            ) -> List[Tuple[str, Optional[int], Optional[str]]]:
                return [(p, 200 * wp.GIB, None) for p in paths]

            def healthy_swap() -> int:
                return int(0.5 * wp.GIB)

            ok_payload, ok_rc = wp.run_preflight(
                repos=[repo_a],
                scan_roots=[scan_root],
                planned=3,
                disk_probe_fn=healthy_disk,
                swap_probe_fn=healthy_swap,
            )
            self.assertEqual(ok_rc, 0, ok_payload)
            self.assertTrue(ok_payload["ok"])
            self.assertEqual(ok_payload["worktrees"]["total"], 6)

            over_payload, over_rc = wp.run_preflight(
                repos=[repo_a],
                scan_roots=[scan_root],
                planned=4,
                disk_probe_fn=healthy_disk,
                swap_probe_fn=healthy_swap,
            )
            self.assertEqual(over_rc, 2, over_payload)
            self.assertFalse(over_payload["ok"])
            self.assertEqual(over_payload["status"], "fail")
            self.assertEqual(over_payload["worktrees"]["status"], "fail")

    def test_swap_parsers_and_disk_and_swap_thresholds(self) -> None:
        self.assertEqual(
            wp.parse_macos_swapusage(
                "vm.swapusage: total = 2048.00M  used = 512.50M  free = 1535.50M  (encrypted)"
            ),
            int(round(512.5 * wp.MIB)),
        )
        self.assertEqual(
            wp.parse_macos_swapusage(
                "vm.swapusage: total = 4.00G  used = 2.50G  free = 1.50G"
            ),
            int(round(2.5 * wp.GIB)),
        )
        with self.assertRaises(ValueError):
            wp.parse_macos_swapusage("vm.swapusage: unavailable")

        linux_meminfo = (
            "MemTotal:       16384000 kB\n"
            "SwapTotal:       4194304 kB\n"
            "SwapFree:        1048576 kB\n"
        )
        self.assertEqual(
            wp.parse_linux_meminfo_swap(linux_meminfo),
            (4194304 - 1048576) * wp.KIB,
        )
        with self.assertRaises(ValueError):
            wp.parse_linux_meminfo_swap("MemTotal: 16384000 kB\n")

        # Low disk exits 2.
        def low_disk(
            paths: Sequence[str],
        ) -> List[Tuple[str, Optional[int], Optional[str]]]:
            return [(p, 5 * wp.GIB, None) for p in paths]

        payload_disk, rc_disk = wp.run_preflight(
            min_disk_free_gib=20.0,
            disk_probe_fn=low_disk,
            swap_probe_fn=lambda: 0,
        )
        self.assertEqual(rc_disk, 2)
        self.assertEqual(payload_disk["disk"][0]["status"], "fail")

        # Swap warning exits 0 by default, 2 with --fail-on-warn; swap > max exits 2.
        def ok_disk(
            paths: Sequence[str],
        ) -> List[Tuple[str, Optional[int], Optional[str]]]:
            return [(p, 100 * wp.GIB, None) for p in paths]

        warn_payload, warn_rc = wp.run_preflight(
            disk_probe_fn=ok_disk,
            swap_probe_fn=lambda: int(3.0 * wp.GIB),
            swap_warn_gib=2.0,
            swap_max_gib=4.0,
        )
        self.assertEqual(warn_rc, 0)
        self.assertEqual(warn_payload["status"], "warn")
        self.assertEqual(warn_payload["swap"]["status"], "warn")

        strict_warn_payload, strict_warn_rc = wp.run_preflight(
            disk_probe_fn=ok_disk,
            swap_probe_fn=lambda: int(3.0 * wp.GIB),
            swap_warn_gib=2.0,
            swap_max_gib=4.0,
            fail_on_warn=True,
        )
        self.assertEqual(strict_warn_rc, 2)
        self.assertEqual(strict_warn_payload["status"], "fail")

        high_swap_payload, high_swap_rc = wp.run_preflight(
            disk_probe_fn=ok_disk,
            swap_probe_fn=lambda: int(5.0 * wp.GIB),
            swap_warn_gib=2.0,
            swap_max_gib=4.0,
        )
        self.assertEqual(high_swap_rc, 2)
        self.assertEqual(high_swap_payload["swap"]["status"], "fail")

    def test_fail_closed_probe_errors_and_cli_smoke(self) -> None:
        def ok_disk(
            paths: Sequence[str],
        ) -> List[Tuple[str, Optional[int], Optional[str]]]:
            return [(p, 100 * wp.GIB, None) for p in paths]

        # Disk probe error fails closed (exit 1).
        def err_disk(
            paths: Sequence[str],
        ) -> List[Tuple[str, Optional[int], Optional[str]]]:
            return [(p, None, "EIO disk read failed") for p in paths]

        p_derr, rc_derr = wp.run_preflight(
            disk_probe_fn=err_disk,
            swap_probe_fn=lambda: 0,
        )
        self.assertEqual(rc_derr, 1)
        self.assertEqual(p_derr["status"], "error")
        self.assertEqual(p_derr["disk"][0]["status"], "error")

        # Swap probe error fails closed (exit 1).
        def broken_swap() -> int:
            raise RuntimeError("sysctl vm.swapusage failed")

        p_serr, rc_serr = wp.run_preflight(
            disk_probe_fn=ok_disk,
            swap_probe_fn=broken_swap,
        )
        self.assertEqual(rc_serr, 1)
        self.assertEqual(p_serr["status"], "error")
        self.assertEqual(p_serr["swap"]["status"], "error")

        # Unsupported platform swap probe fails closed.
        p_plat, rc_plat = wp.run_preflight(
            disk_probe_fn=ok_disk,
            platform="plan9",
        )
        self.assertEqual(rc_plat, 1)
        self.assertEqual(p_plat["swap"]["status"], "error")

        # Missing repo directory fails closed (exit 1), never counts 0.
        with tempfile.TemporaryDirectory(prefix="wp-missing-") as td:
            p_repo, rc_repo = wp.run_preflight(
                repos=[Path(td) / "does-not-exist"],
                disk_probe_fn=ok_disk,
                swap_probe_fn=lambda: 0,
            )
            self.assertEqual(rc_repo, 1)
            self.assertEqual(p_repo["worktrees"]["status"], "error")

            # Live subprocess CLI smoke (with generous floor/swap limits so CI hosts pass).
            repo = Path(td) / "live-repo"
            _init_repo(repo)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(PREFLIGHT_SCRIPT),
                    "--repo",
                    str(repo),
                    "--min-disk-free-gib",
                    "0.01",
                    "--swap-warn-gib",
                    "512",
                    "--swap-max-gib",
                    "1024",
                    "--format",
                    "json",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            cli_data = json.loads(proc.stdout)
            self.assertTrue(cli_data["ok"])
            self.assertEqual(cli_data["worktrees"]["existing_active"], 0)


class RolloutWatermarkTests(unittest.TestCase):
    def test_pending_count_independent_of_list_limit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rw-count-") as td:
            repo = Path(td) / "repo"
            base = _init_repo(repo)
            shas = [
                _commit_file(repo, "deploy/app", str(i), f"deploy {i}")
                for i in range(5)
            ]
            _commit_file(repo, "docs/guide", "notes", "docs only")

            for since in (base, "2000-01-01T00:00:00Z"):
                for limit in (1, 5):
                    with self.subTest(since=since, limit=limit):
                        payload, rc = rw.check_rollout_watermark(
                            repo,
                            deployable_paths=["deploy"],
                            since=since,
                            threshold=1,
                            limit=limit,
                        )
                        self.assertEqual(payload["pending_count"], 5)
                        self.assertEqual(
                            [c["sha"] for c in payload["commits"]], shas[::-1][:limit]
                        )
                        self.assertEqual(payload["truncated"], limit < 5)
                        self.assertTrue(payload["pause_recommended"])
                        self.assertEqual(rc, 2)
                        text = rw._format_text(payload)
                        self.assertIn("pending=5,", text)
                        if limit < 5:
                            self.assertIn("Showing 1 of 5 pending commits", text)
                        else:
                            self.assertNotIn("Showing", text)

    def test_in_sync_first_parent_merges_prefix_boundaries_and_pause_threshold(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="rw-core-") as td:
            root = Path(td).resolve()
            repo = root / "repo"
            base_sha = _init_repo(repo)
            _commit_file(repo, "deploy/app.yml", "version: 1\n", "seed deploy")
            wm_sha = _git(repo, "rev-parse", "HEAD")

            wm_file = root / "watermark.json"
            wm_file.write_text(
                json.dumps(
                    {
                        "commit": wm_sha,
                        "deployed_at": "2026-12-28T12:00:00.123456+00:00",
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            self.assertTrue(rw._is_valid_iso_date("2026-12-28T12:00:00.5Z"))
            self.assertTrue(rw._is_valid_iso_date("2026-12-28T12:00:00.123456789Z"))
            self.assertTrue(rw._is_valid_iso_date("2026-12-28T12:00:00+0000"))
            self.assertFalse(rw._is_valid_iso_date("2026-02-30T12:00:00Z"))

            # Non-deployable commits (including prefix lookalike deployment-notes.md) stay in_sync.
            _commit_file(repo, "docs/guide.md", "notes\n", "docs update")
            _commit_file(
                repo, "deployment-notes.md", "not under deploy/\n", "notes lookalike"
            )
            sync_payload, sync_rc = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy", "infra/"),
                watermark_file=wm_file,
                ref="main",
            )
            self.assertEqual(sync_rc, 0, sync_payload)
            self.assertEqual(sync_payload["status"], "in_sync")
            self.assertFalse(sync_payload["incomplete"])
            self.assertEqual(sync_payload["pending_count"], 0)
            self.assertFalse(sync_payload["pause_recommended"])

            # A --no-ff merge commit bringing two feature commits touching deploy/ counts ONCE.
            _git(repo, "checkout", "-b", "feat/rollout-merge")
            _commit_file(repo, "deploy/app.yml", "version: 2\n", "feat commit 1")
            _commit_file(repo, "deploy/extra.yml", "enabled: true\n", "feat commit 2")
            _git(repo, "checkout", "main")
            _git(
                repo,
                "merge",
                "--no-ff",
                "feat/rollout-merge",
                "-m",
                "Merge deploy change (#42)",
            )

            one_payload, one_rc = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy", "infra/"),
                watermark_file=wm_file,
                ref="main",
                threshold=2,
            )
            self.assertEqual(one_rc, 0, one_payload)
            self.assertEqual(one_payload["status"], "pending")
            self.assertFalse(one_payload["incomplete"])
            self.assertEqual(one_payload["pending_count"], 1)
            self.assertFalse(one_payload["pause_recommended"])
            self.assertEqual(one_payload["commits"][0]["pr"], 42)
            self.assertEqual(
                one_payload["commits"][0]["files"],
                ["deploy/app.yml", "deploy/extra.yml"],
            )

            # --fail-on-pending turns 1 pending commit (below threshold) into exit 2.
            _, fail_pending_rc = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy", "infra/"),
                watermark_file=wm_file,
                ref="main",
                threshold=2,
                fail_on_pending=True,
            )
            self.assertEqual(fail_pending_rc, 2)

            # Add 2 more deployable commits -> total 3 > threshold 2 -> pause_recommended + exit 2.
            _commit_file(repo, "infra/net.tf", "v=1\n", "infra change (#43)")
            _commit_file(repo, "deploy/app.yml", "version: 3\n", "deploy bump (#44)")

            # Even with --limit 1 < threshold 2, pause_recommended stays accurate!
            pause_payload, pause_rc = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy", "infra/"),
                watermark_file=wm_file,
                ref="main",
                threshold=2,
                limit=1,
            )
            self.assertEqual(pause_rc, 2, pause_payload)
            self.assertEqual(pause_payload["status"], "pending")
            self.assertEqual(pause_payload["pending_count"], 3)
            self.assertTrue(pause_payload["pause_recommended"])
            self.assertTrue(pause_payload["truncated"])
            self.assertEqual(len(pause_payload["commits"]), 1)
            self.assertNotEqual(base_sha, wm_sha)

            # Repository-root prefixes '.' and './' match tracked files instead of false in_sync.
            root_repo = root / "root-prefix-repo"
            root_wm_sha = _init_repo(root_repo)
            _commit_file(root_repo, "app.py", "print('v2')\n", "root change (#99)")
            root_wm_file = root / "root-wm.json"
            root_wm_file.write_text(
                json.dumps({"commit": root_wm_sha}), encoding="utf-8"
            )
            for root_prefix in (".", "./"):
                with self.subTest(root_prefix=root_prefix):
                    root_payload, root_rc = rw.check_rollout_watermark(
                        root_repo,
                        deployable_paths=(root_prefix,),
                        watermark_file=root_wm_file,
                        ref="main",
                        fail_on_pending=True,
                    )
                    self.assertEqual(root_rc, 2, root_payload)
                    self.assertEqual(root_payload["status"], "pending")
                    self.assertEqual(root_payload["pending_count"], 1)
                    self.assertEqual(root_payload["commits"][0]["files"], ["app.py"])

            # Special filenames (quotes, backslashes, tabs) are parsed via -z without false in_sync.
            special_repo = root / "special-names-repo"
            special_wm_sha = _init_repo(special_repo)
            special_name = 'deploy/a"b.yaml'
            tab_name = "deploy/tab\tfile.yaml"
            _commit_file(special_repo, special_name, "k: 1\n", "quoted name (#101)")
            _commit_file(special_repo, tab_name, "k: 2\n", "tab name (#102)")
            special_wm = root / "special-wm.json"
            special_wm.write_text(
                json.dumps({"commit": special_wm_sha}), encoding="utf-8"
            )
            sp_payload, sp_rc = rw.check_rollout_watermark(
                special_repo,
                deployable_paths=("deploy/",),
                watermark_file=special_wm,
                ref="main",
                fail_on_pending=True,
            )
            self.assertEqual(sp_rc, 2, sp_payload)
            self.assertEqual(sp_payload["status"], "pending")
            self.assertEqual(sp_payload["pending_count"], 2)
            reported_files = {
                path for commit in sp_payload["commits"] for path in commit["files"]
            }
            self.assertEqual(reported_files, {special_name, tab_name})

    def test_incomplete_evidence_never_collapses_into_in_sync(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rw-inc-") as td:
            root = Path(td).resolve()
            repo = root / "repo"
            _init_repo(repo)
            _commit_file(repo, "deploy/svc.yml", "v1\n", "initial deploy")
            head_sha = _git(repo, "rev-parse", "HEAD")

            # 1. Missing watermark file -> incomplete (exit 1), never in_sync.
            p_missing, rc_missing = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=root / "absent.json",
                ref="main",
            )
            self.assertEqual(rc_missing, 1)
            self.assertEqual(p_missing["status"], "incomplete")
            self.assertTrue(p_missing["incomplete"])

            # 2. Date-only watermark JSON with 0 subsequent commits -> incomplete (exit 1).
            date_wm = root / "date-only.json"
            date_wm.write_text(
                json.dumps({"deployed_at": "2099-01-01T00:00:00Z"}), encoding="utf-8"
            )
            p_date, rc_date = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=date_wm,
                ref="main",
            )
            self.assertEqual(rc_date, 1)
            self.assertEqual(p_date["status"], "incomplete")
            self.assertTrue(p_date["incomplete"])
            self.assertEqual(p_date["pending_count"], 0)

            # 3. Non-ancestor commit (diverged branch) -> incomplete (exit 1), never in_sync.
            _git(repo, "checkout", "-b", "other-branch")
            diverged_sha = _commit_file(repo, "docs/other.md", "x\n", "diverged")
            _git(repo, "checkout", "main")
            div_wm = root / "diverged.json"
            div_wm.write_text(json.dumps({"commit": diverged_sha}), encoding="utf-8")
            p_div, rc_div = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=div_wm,
                ref="main",
            )
            self.assertEqual(rc_div, 1)
            self.assertEqual(p_div["status"], "incomplete")
            self.assertTrue(p_div["incomplete"])
            self.assertTrue(
                any(
                    "not an ancestor" in reason
                    for reason in p_div["incomplete_reasons"]
                )
            )

            # 4. Exact commit watermark + unavailable live probe -> incomplete (exit 1), never in_sync.
            exact_wm = root / "exact.json"
            exact_wm.write_text(json.dumps({"commit": head_sha}), encoding="utf-8")
            p_live_inc, rc_live_inc = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=exact_wm,
                ref="main",
                live_probe_statuses={"healthz": "ok", "stacks": "unavailable"},
            )
            self.assertEqual(rc_live_inc, 1)
            self.assertEqual(p_live_inc["status"], "incomplete")
            self.assertTrue(p_live_inc["incomplete"])

            # 4b. Exact commit watermark + unhealthy/drifted live probe -> pending (exit 2), never in_sync.
            p_live_drift, rc_live_drift = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=exact_wm,
                ref="main",
                live_probe_statuses={"healthz": "ok", "stacks": "drift"},
            )
            self.assertEqual(rc_live_drift, 2)
            self.assertEqual(p_live_drift["status"], "pending")
            self.assertFalse(p_live_drift["incomplete"])
            self.assertEqual(len(p_live_drift["live_drift_reasons"]), 1)

            # 5. Same watermark + all live probes ok -> in_sync (exit 0) via CLI too.
            live_file = root / "live.json"
            live_file.write_text(
                json.dumps({"healthz": {"status": "ok"}, "stacks": "in_sync"}),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(WATERMARK_SCRIPT),
                    "--repo",
                    str(repo),
                    "--watermark",
                    str(exact_wm),
                    "--path",
                    "deploy/",
                    "--ref",
                    "main",
                    "--live-status-file",
                    str(live_file),
                    "--format",
                    "json",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            cli_payload = json.loads(proc.stdout)
            self.assertEqual(cli_payload["status"], "in_sync")
            self.assertFalse(cli_payload["incomplete"])

            # 6. Malformed JSON watermark -> incomplete (exit 1).
            bad_wm = root / "bad.json"
            bad_wm.write_text("{not json", encoding="utf-8")
            p_bad, rc_bad = rw.check_rollout_watermark(
                repo,
                deployable_paths=("deploy/",),
                watermark_file=bad_wm,
                ref="main",
            )
            self.assertEqual(rc_bad, 1)
            self.assertEqual(p_bad["status"], "incomplete")
            self.assertTrue(p_bad["incomplete"])

            # Verify --format text works cleanly on CLI.
            proc_txt = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(WATERMARK_SCRIPT),
                    "--repo",
                    str(repo),
                    "--watermark",
                    str(exact_wm),
                    "--path",
                    "deploy/",
                    "--ref",
                    "main",
                    "--format",
                    "text",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc_txt.returncode, 0, proc_txt.stdout + proc_txt.stderr)
            self.assertIn("IN_SYNC", proc_txt.stdout)


if __name__ == "__main__":
    unittest.main()
