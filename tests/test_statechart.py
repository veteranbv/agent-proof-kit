"""Tests for tools/tla/statechart.py."""

from __future__ import annotations

import importlib
import importlib.util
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
STATECHART_SCRIPT = TOOLS_DIR / "statechart.py"


def _load_tool(name: str) -> Any:
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    return importlib.import_module(name)


run_tlc: Any = _load_tool("run_tlc")
statechart: Any = _load_tool("statechart")


def _run_cli(
    args: Sequence[str],
    script: Path = STATECHART_SCRIPT,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(script), *args],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _require_verified_tlc(case: unittest.TestCase) -> None:
    probe = run_tlc.check_backend(strict=True)
    if probe.get("status") != "available" or not probe.get("jar_verified"):
        case.skipTest(
            f"Cached verified tla2tools.jar unavailable: {probe.get('error_summary')}"
        )


def _write_dummy_spec(tmp: Path) -> Tuple[Path, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    spec = tmp / "Dummy.tla"
    cfg = tmp / "Dummy.cfg"
    spec.write_text(
        "---- MODULE Dummy ----\n"
        "VARIABLE phase\n"
        'Init == phase = "init"\n'
        'Next == phase\' = "done"\n'
        "Spec == Init /\\ [][Next]_phase\n"
        "====\n",
        encoding="utf-8",
    )
    cfg.write_text(
        "SPECIFICATION Spec\nINVARIANTS\n  TypeOK\n  NoGhost\n",
        encoding="utf-8",
    )
    return spec, cfg


class StatechartUnitTests(unittest.TestCase):
    def test_argparse_error_exits_one(self) -> None:
        for bad_args in (
            [],
            ["Spec.tla"],
            ["Spec.tla", "--out", "/tmp/out", "--max-states", "0"],
            ["Spec.tla", "--out", "/tmp/out", "--timeout", "0"],
            ["--unknown-flag"],
        ):
            with self.subTest(args=bad_args):
                proc = _run_cli(bad_args)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("error:", proc.stderr)

        with mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as ctx:
                statechart.main(["--unknown-flag"])
        self.assertEqual(ctx.exception.code, 1)

    def test_same_directory_only_run_tlc_import_no_external_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-sc-isolated-") as td:
            tmp = Path(td)
            isolated_dir = tmp / "skills" / "statechart" / "scripts"
            isolated_dir.mkdir(parents=True)
            copied_sc = isolated_dir / "statechart.py"
            shutil.copy2(STATECHART_SCRIPT, copied_sc)

            # Create decoy run_tlc.py in sibling skill and in fake HOME/.agents.
            sibling_decoy = (
                tmp / "skills" / "state-machine-audit" / "scripts" / "run_tlc.py"
            )
            sibling_decoy.parent.mkdir(parents=True)
            sibling_decoy.write_text(
                'raise AssertionError("sibling fallback should never be loaded")\n',
                encoding="utf-8",
            )
            fake_home = tmp / "home"
            home_decoy = (
                fake_home
                / ".agents"
                / "skills"
                / "state-machine-audit"
                / "scripts"
                / "run_tlc.py"
            )
            home_decoy.parent.mkdir(parents=True)
            home_decoy.write_text(
                'raise AssertionError("home fallback should never be loaded")\n',
                encoding="utf-8",
            )

            # In-process check on copied statechart._load_run_tlc().
            mod_spec = importlib.util.spec_from_file_location(
                "_isolated_statechart_test", copied_sc
            )
            assert mod_spec is not None and mod_spec.loader is not None
            isolated_mod = importlib.util.module_from_spec(mod_spec)
            mod_spec.loader.exec_module(isolated_mod)
            with self.assertRaises(RuntimeError) as ctx:
                isolated_mod._load_run_tlc()
            self.assertIn("Expected sibling run_tlc.py", str(ctx.exception))

            # Subprocess CLI check with HOME pointing to fake_home.
            spec, _ = _write_dummy_spec(tmp / "work")
            out_dir = tmp / "out"
            env = dict(os.environ)
            env["HOME"] = str(fake_home)
            proc = _run_cli(
                [str(spec), "--out", str(out_dir)],
                script=copied_sc,
                env=env,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "error")
            self.assertIn("Expected sibling run_tlc.py", payload["error_summary"])

    def test_rejects_missing_distinct_states_before_dot_export(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-sc-missing-ds-") as td:
            tmp = Path(td)
            spec, cfg = _write_dummy_spec(tmp)
            calls: List[Dict[str, Any]] = []

            class _FakeTlcPassNoDistinct:
                @staticmethod
                def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                    calls.append(dict(kwargs))
                    if kwargs.get("dump_dot") is not None:
                        raise AssertionError(
                            "DOT export must not be called when distinct_states is None"
                        )
                    return {
                        "status": "pass",
                        "states_generated": 10,
                        "distinct_states": None,
                        "depth": 3,
                        "dead_actions": [],
                        "counterexample": [],
                    }

            out_pass = tmp / "out-pass"
            summary = statechart.compile_statechart(
                spec=spec,
                config=cfg,
                out_dir=out_pass,
                run_tlc_mod=_FakeTlcPassNoDistinct,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(summary["status"], "error")
            self.assertEqual(summary["chart_mode"], "export_failed")
            self.assertFalse(summary["chart_written"])
            self.assertIsNone(summary["distinct_states"])
            self.assertIn("distinct_states", summary["error_summary"])
            self.assertTrue((out_pass / "summary.json").is_file())
            self.assertFalse((out_pass / "chart.mmd").exists())

            # Violation case with distinct_states=None must also skip DOT export.
            viol_calls: List[Dict[str, Any]] = []

            class _FakeTlcViolNoDistinct:
                @staticmethod
                def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                    viol_calls.append(dict(kwargs))
                    if kwargs.get("dump_dot") is not None:
                        raise AssertionError(
                            "DOT export must not be called when distinct_states is None"
                        )
                    if len(viol_calls) == 1:
                        return {
                            "status": "violation",
                            "violated_invariant": "NoGhost",
                            "error_summary": "Error: Invariant NoGhost is violated.",
                            "states_generated": 4,
                            "distinct_states": None,
                            "depth": 1,
                            "counterexample": [
                                'State 1: <Initial predicate>\n/\\ phase = "init"',
                                'State 2: <Step line 4, col 1 of module Dummy>\n/\\ phase = "ghost"',
                            ],
                        }
                    return {
                        "status": "pass",
                        "states_generated": 4,
                        "distinct_states": None,
                        "depth": 1,
                        "dead_actions": [],
                        "counterexample": [],
                    }

            out_viol = tmp / "out-viol"
            viol_summary = statechart.compile_statechart(
                spec=spec,
                config=cfg,
                out_dir=out_viol,
                run_tlc_mod=_FakeTlcViolNoDistinct,
            )
            self.assertEqual(viol_summary["status"], "violation")
            self.assertEqual(viol_summary["chart_mode"], "bug_paths_only")
            self.assertIsNotNone(viol_summary["export_error"])
            self.assertIn("distinct_states", viol_summary["export_error"])

    def test_sanitizes_tla_syntax_in_mermaid_labels(self) -> None:
        raw = '<<a, b>> [k |-> "v"] x -> y a <= b c >= d <tag> `tick`; line1\r\nline2'
        cleaned = statechart._sanitize_mermaid_text(raw)
        for forbidden in ("<<", ">>", "|->", "->", "<", ">", '"', "`", ";", "\r", "\n"):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn("[a, b]", cleaned)
        self.assertIn("[k = 'v']", cleaned)
        self.assertIn("to", cleaned)
        self.assertIn("le", cleaned)
        self.assertIn("ge", cleaned)
        self.assertIn("lt", cleaned)
        self.assertIn("gt", cleaned)
        self.assertIn("'tick',", cleaned)
        self.assertIn("line1 line2", cleaned)

        proj_nodes = {
            "k1": {
                "label": 'pc = <<w1 |-> "in">>, x < 3\n`done`',
                "initial": True,
                "mark": "breaks",
                "broken_rules": {"Rule<1>"},
            },
            "k2": {
                "label": 'next > 0; "ok"',
                "initial": False,
                "mark": None,
                "broken_rules": set(),
            },
        }
        proj_edges = {("k1", "k2", 'Send<<1>> |-> "hi"\n`now`'): True}
        mermaid = statechart.render_mermaid(
            proj_nodes,
            proj_edges,
            title='Title <<with>> `ticks`\n"quotes"',
        )
        for line in mermaid.splitlines():
            self.assertNotIn("<<", line)
            self.assertNotIn(">>", line)
            self.assertNotIn("|->", line)
            self.assertNotIn("`", line)
            if not line.startswith("title:") and "-->" not in line:
                self.assertNotIn("<", line)
                self.assertNotIn(">", line)

    def test_labels_that_mermaid_cannot_parse_are_rewritten(self) -> None:
        """A `::`, a trailing `:` or a `%%{` breaks the whole Mermaid diagram."""
        for raw, expected in (
            ("Lock::acquire", "Lock: :acquire"),
            ("a:::b", "a: : :b"),
            ("waiting:", "waiting"),
            ("done %%{x}", "done %% {x}"),
            ("set direction\tLR", "set direction: LR"),
            ("phase: idle | n: 0", "phase: idle | n: 0"),
            ('(w1 :> "no" @@ w2 :> "yes")', "(w1 = 'no', w2 = 'yes')"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(statechart._sanitize_mermaid_text(raw), expected)

    def test_an_empty_string_is_visible_in_a_state_label(self) -> None:
        for state, expected in (
            ({"owner": '""'}, "''"),
            ({"owner": '" "'}, "' '"),
            ({"owner": '"w1"'}, "w1"),
            ({"phase": '"free"', "owner": '""'}, "phase: free | owner: ''"),
        ):
            with self.subTest(state=state):
                label = statechart._default_display_label(state, list(state))
                self.assertEqual(statechart._sanitize_mermaid_text(label), expected)

    def test_unknown_variable_is_an_error(self) -> None:
        dot = (
            'digraph DiskGraph {\n  1 [label="/\\\\ phase = \\"init\\"\\n'
            '/\\\\ owner = \\"\\"", style = filled];\n}\n'
        )
        trace = ['State 1: <Initial predicate>\n/\\ phase = "init"\n/\\ owner = ""']

        def fake_tlc(violation: bool) -> Any:
            class _FakeTlc:
                @staticmethod
                def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                    if kwargs.get("dump_dot") is not None:
                        kwargs["dump_dot"].write_text(dot, encoding="utf-8")
                    return {
                        "status": "violation" if violation else "pass",
                        "violated_invariant": "TypeOK" if violation else None,
                        "states_generated": 1,
                        "distinct_states": 9999 if violation else 1,
                        "depth": 1,
                        "dead_actions": [],
                        "counterexample": trace if violation else [],
                    }

            return _FakeTlc

        for violation in (False, True):
            for as_view in (False, True):
                with self.subTest(violation=violation, as_view=as_view):
                    with tempfile.TemporaryDirectory() as td:
                        spec, cfg = _write_dummy_spec(Path(td))
                        common: Dict[str, Any] = {
                            "spec": spec,
                            "config": cfg,
                            "run_tlc_mod": fake_tlc(violation),
                        }
                        good: Any = ["owner", "phase"]
                        bad: Any = ["owner", "phse", "x"]
                        key = "view" if as_view else "vars_list"
                        if as_view:
                            good, bad = {"vars": good}, {"vars": bad}
                        summary = statechart.compile_statechart(
                            out_dir=Path(td) / "good", **{key: good}, **common
                        )
                        self.assertTrue(summary["chart_written"])
                        with self.assertRaisesRegex(
                            ValueError, "Unknown variable.*: phse, x. .*: owner, phase"
                        ):
                            statechart.compile_statechart(
                                out_dir=Path(td) / "bad", **{key: bad}, **common
                            )

    def test_view_labels_match_actions_with_and_without_arguments(self) -> None:
        with_args = {'Take("a")': "take", 'Take("b")': "take"}
        per_worker = {'Take("a")': "a takes", 'Take("b")': "b takes"}
        for action, labels, expected in (
            ('Take("a")', with_args, "take"),
            ("Take", with_args, "take"),
            ("Take", {"Take": "take"}, "take"),
            ('Take("a")', {"Take": "take"}, "take"),
            ('Take("b")', per_worker, "b takes"),
            ('Take("b")', {"Take": "take", 'Take("b")': "b takes"}, "b takes"),
            # The label depends on an argument that TLC 1.7.4 does not print.
            ("Take", per_worker, "Take"),
            ('Take("c")', with_args, 'Take("c")'),
            ("Taken", {"Take": "take"}, "Taken"),
        ):
            with self.subTest(action=action, labels=labels):
                self.assertEqual(statechart._view_label(action, labels), expected)

    def test_view_hides_an_action_by_name_or_by_exact_call(self) -> None:
        class _FakeTlc:
            @staticmethod
            def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                dump_dot: Optional[Path] = kwargs.get("dump_dot")
                if dump_dot is not None:
                    dump_dot.write_text(
                        "digraph DiskGraph {\n"
                        '  1 [label="/\\\\ phase = \\"init\\"", style = filled];\n'
                        '  2 [label="/\\\\ phase = \\"done\\""];\n'
                        '  1 -> 2 [label="Take(\\"a\\")"];\n'
                        '  1 -> 2 [label="Take(\\"b\\")"];\n'
                        "}\n",
                        encoding="utf-8",
                    )
                return {
                    "status": "pass",
                    "states_generated": 3,
                    "distinct_states": 2,
                    "depth": 1,
                    "dead_actions": [],
                    "counterexample": [],
                }

        for hidden, expected in (
            ("Take", ['Take("a")', 'Take("b")']),
            ('Take("a")', ['Take("a")']),
            ("Tak", []),
        ):
            with self.subTest(hidden), tempfile.TemporaryDirectory() as td:
                spec, cfg = _write_dummy_spec(Path(td))
                summary = statechart.compile_statechart(
                    spec=spec,
                    config=cfg,
                    out_dir=Path(td) / "out",
                    view={"hide_actions": [hidden]},
                    run_tlc_mod=_FakeTlc,
                )
                self.assertEqual(summary["hidden_actions"], expected)

    def test_emits_unmatched_violation_endpoints_warning(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tla-sc-unmatched-") as td:
            tmp = Path(td)
            spec, cfg = _write_dummy_spec(tmp)
            call_count = 0

            class _FakeTlcUnmatched:
                @staticmethod
                def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                    nonlocal call_count
                    call_count += 1
                    dump_dot: Optional[Path] = kwargs.get("dump_dot")
                    if dump_dot is not None:
                        dump_dot.write_text(
                            "digraph DiskGraph {\n"
                            '  1 [label="/\\\\ phase = \\"init\\"", style = filled];\n'
                            '  2 [label="/\\\\ phase = \\"done\\""];\n'
                            '  1 -> 2 [label="Finish"];\n'
                            "}\n",
                            encoding="utf-8",
                        )
                        return {
                            "status": "pass",
                            "states_generated": 2,
                            "distinct_states": 2,
                            "depth": 1,
                        }
                    if call_count == 1:
                        return {
                            "status": "violation",
                            "violated_invariant": "NoGhost",
                            "error_summary": "Error: Invariant NoGhost is violated.",
                            "states_generated": 3,
                            "distinct_states": 2,
                            "depth": 1,
                            "counterexample": [
                                'State 1: <Initial predicate>\n/\\ phase = "init"',
                                'State 2: <EnterGhost line 7, col 1 of module Dummy>\n/\\ phase = "ghost"',
                            ],
                        }
                    return {
                        "status": "pass",
                        "states_generated": 2,
                        "distinct_states": 2,
                        "depth": 1,
                        "dead_actions": [],
                        "counterexample": [],
                    }

            out_dir = tmp / "out"
            summary = statechart.compile_statechart(
                spec=spec,
                config=cfg,
                out_dir=out_dir,
                run_tlc_mod=_FakeTlcUnmatched,
            )
            self.assertEqual(summary["status"], "violation")
            unmatched = summary["unmatched_violation_endpoints"]
            self.assertEqual(len(unmatched), 1)
            self.assertEqual(unmatched[0]["rules"], ["NoGhost"])
            self.assertEqual(unmatched[0]["state"], {"phase": '"ghost"'})
            self.assertTrue(
                any(
                    "could not be matched to any DOT graph node" in w and "NoGhost" in w
                    for w in summary["warnings"]
                ),
                f"Expected unmatched warning in {summary['warnings']!r}",
            )
            report = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("## Unmatched Violation Endpoints", report)
            self.assertIn("NoGhost", report)

    def test_liveness_stuttering_and_back_to_state_preserved(self) -> None:
        stutter_blocks = [
            'State 1: <Initial predicate>\n/\\ phase = "init"',
            'State 2: <Wait line 10, col 1 of module Live>\n/\\ phase = "waiting"',
            "State 3: Stuttering",
        ]
        stutter_states, stutter_loops = statechart._parse_counterexample_trace(
            stutter_blocks
        )
        self.assertEqual(len(stutter_states), 2)
        self.assertEqual(
            stutter_loops,
            [
                {
                    "kind": "stuttering",
                    "from_step": 2,
                    "to_step": 2,
                    "action": "Stuttering",
                }
            ],
        )

        lasso_blocks = [
            'State 1: <Initial predicate>\n/\\ phase = "init"',
            'State 2: <Retry line 15, col 1 of module Live>\n/\\ phase = "retrying"',
            "Back to state 1: <Reset line 20, col 1 of module Live>",
        ]
        lasso_states, lasso_loops = statechart._parse_counterexample_trace(lasso_blocks)
        self.assertEqual(len(lasso_states), 2)
        self.assertEqual(
            lasso_loops,
            [
                {
                    "kind": "cycle",
                    "from_step": 2,
                    "to_step": 1,
                    "action": "Reset",
                }
            ],
        )

        bare_back_blocks = [
            "State 1: <Initial predicate>\n/\\ x = 0",
            "State 2: <Step line 5, col 1 of module Live>\n/\\ x = 1",
            "Back to state 1",
        ]
        _, bare_loops = statechart._parse_counterexample_trace(bare_back_blocks)
        self.assertEqual(bare_loops[0]["action"], "Back to state 1")
        self.assertEqual(bare_loops[0]["to_step"], 1)

        # End-to-end compile_statechart preserves both stuttering and cycle loops.
        with tempfile.TemporaryDirectory(prefix="tla-sc-liveness-") as td:
            tmp = Path(td)
            spec, cfg = _write_dummy_spec(tmp)

            class _FakeTlcLiveness:
                @staticmethod
                def run_model_check(**kwargs: Any) -> Dict[str, Any]:
                    return {
                        "status": "violation",
                        "violated_invariant": None,
                        "error_summary": "Error: Temporal properties were violated.",
                        "states_generated": 3,
                        "distinct_states": 2,
                        "depth": 2,
                        "counterexample": [
                            'State 1: <Initial predicate>\n/\\ phase = "init"',
                            'State 2: <Retry line 15, col 1 of module Live>\n/\\ phase = "retrying"',
                            "State 3: Stuttering",
                            "Back to state 1: <Reset line 20, col 1 of module Live>",
                        ],
                    }

            out_dir = tmp / "out"
            summary = statechart.compile_statechart(
                spec=spec,
                config=cfg,
                out_dir=out_dir,
                run_tlc_mod=_FakeTlcLiveness,
            )
            self.assertEqual(summary["status"], "violation")
            self.assertTrue(summary["chart_written"])
            loops = summary["findings"][0]["loops"]
            self.assertEqual([item["kind"] for item in loops], ["stuttering", "cycle"])
            chart = (out_dir / "chart.mmd").read_text(encoding="utf-8")
            self.assertIn(": Stuttering", chart)
            self.assertIn(": Reset", chart)
            report = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("Stutters forever at step 2 (`Stuttering`)", report)
            self.assertIn("Loops back to step 1 via `Reset`", report)


class StatechartLiveGoldenTests(unittest.TestCase):
    def setUp(self) -> None:
        _require_verified_tlc(self)

    def test_live_golden_diff_both_examples(self) -> None:
        cases = (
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
        for spec_path, view_path, expected_path in cases:
            with self.subTest(spec=spec_path.name):
                with tempfile.TemporaryDirectory(prefix="tla-sc-golden-") as td:
                    out_dir = Path(td) / "out"
                    proc = _run_cli(
                        [
                            str(spec_path),
                            "--view",
                            str(view_path),
                            "--out",
                            str(out_dir),
                        ]
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    summary = json.loads(proc.stdout)
                    self.assertEqual(summary["status"], "pass")
                    self.assertTrue(summary["chart_written"])
                    self.assertEqual(summary["dead_actions"], [])
                    self.assertTrue((out_dir / "report.md").is_file())
                    self.assertEqual(
                        (out_dir / "chart.mmd").read_bytes(),
                        expected_path.read_bytes(),
                    )


if __name__ == "__main__":
    unittest.main()
