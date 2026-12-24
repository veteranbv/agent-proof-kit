#!/usr/bin/env python3
"""Compile a TLA+ spec checked by TLC into a sound Mermaid stateDiagram-v2.

Runs TLC with one worker, collects every violated invariant (by dropping each
failing invariant from a temporary config copy and rerunning up to a cap),
exports the reachable state graph via TLC's DOT backend, and projects it onto
operator-facing state labels. Uses Python stdlib only and accepts only a
declarative JSON view file (no user code execution).

Usage:
    python3 statechart.py path/to/Spec.tla --out /tmp/out-dir
                          [--config path/to/Spec.cfg]
                          [--vars var1,var2]
                          [--view path/to/view.json]
                          [--max-states 2000] [--timeout 60]
                          [--jar path/to/tla2tools.jar]
                          [--tla-version V] [--jar-sha256 HEX]
                          [--fetch-jar] [--allow-unpinned-jar]

Exit codes:
    0  Model passed (no broken invariants or deadlocks); chart/report written.
    2  At least one invariant violation or deadlock found; report written.
    1  Invalid arguments, TLC unavailable, unverified jar, timeout, or runtime error.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Set, Tuple

DEFAULT_MAX_STATES = 2000
DEFAULT_MAX_RERUNS = 15
DEFAULT_MAX_RERUN_STATES = 100_000
RECOMMENDED_MAX_EDGES = 20

_DOT_ATTRS_PAT = r'(?:[^"\]\\]|\\.|"(?:\\.|[^"\\])*")*'
DOT_NODE_RE = re.compile(rf"^\s*(-?\d+)\s*\[({_DOT_ATTRS_PAT})\]\s*;?\s*$")
DOT_EDGE_RE = re.compile(
    rf"^\s*(-?\d+)\s*->\s*(-?\d+)\s*\[({_DOT_ATTRS_PAT})\]\s*;?\s*$"
)
DOT_ATTR_KV_RE = re.compile(
    r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^,\s\]]+))'
)
TRACE_STATE_HDR_RE = re.compile(r"^State\s+(\d+):\s*<(.+)>\s*$")
TRACE_STUTTER_HDR_RE = re.compile(r"^State\s+(\d+):\s*<?Stuttering>?\s*$")
TRACE_BACK_TO_RE = re.compile(r"^Back to state\s+(\d+)(?::\s*(.*?))?\s*$")
TRACE_GENERIC_STATE_HDR_RE = re.compile(r"^State\s+(\d+):\s*(.+?)\s*$")
PREFERRED_LIFECYCLE_VARS = (
    "phase",
    "status",
    "state",
    "stage",
    "mode",
    "step",
    "currentStep",
    "pc",
)
INVARIANTS_KEYWORD_RE = re.compile(r"^\s*INVARIANTS?\b(.*)$")
CFG_SECTION_RE = re.compile(
    r"^\s*(?:INIT|NEXT|SPECIFICATION|INVARIANT|INVARIANTS|PROPERTY|PROPERTIES|"
    r"CONSTANT|CONSTANTS|CONSTRAINT|CONSTRAINTS|ACTION_CONSTRAINT|"
    r"ACTION_CONSTRAINTS|SYMMETRY|VIEW|CHECK_DEADLOCK|ALIAS|POSTCONDITION|"
    r"TERMINAL)\b"
)


class KitArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that normalizes CLI usage errors to exit code 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def _load_run_tlc() -> Any:
    """Load run_tlc.py strictly from this script's directory (no external fallback)."""
    candidate = Path(__file__).resolve().parent / "run_tlc.py"
    if not candidate.is_file():
        raise RuntimeError(f"Expected sibling run_tlc.py at {candidate}")
    spec = importlib.util.spec_from_file_location("_statechart_run_tlc", candidate)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load run_tlc.py from {candidate}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _invoke_run_model_check(
    tlc_mod: Any,
    base_kwargs: Dict[str, Any],
    extra_kwargs: Dict[str, Any],
) -> Dict[str, Any]:
    """Call tlc_mod.run_model_check, passing extended kwargs only when supported."""
    fn = tlc_mod.run_model_check
    call_kwargs = dict(base_kwargs)
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        call_kwargs.update(extra_kwargs)
    else:
        has_var_kw = any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in sig.parameters.values()
        )
        for key, value in extra_kwargs.items():
            if has_var_kw or key in sig.parameters:
                call_kwargs[key] = value
    result: Dict[str, Any] = fn(**call_kwargs)
    return result


def unescape_dot_label(raw: str) -> str:
    """Decode TLC's double-quoted DOT string escapes."""
    out: List[str] = []
    idx = 0
    length = len(raw)
    while idx < length:
        ch = raw[idx]
        if ch == "\\" and idx + 1 < length:
            nxt = raw[idx + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == '"':
                out.append('"')
            elif nxt == "\\":
                out.append("\\")
            elif nxt == "t":
                out.append("\t")
            else:
                out.append(ch)
                out.append(nxt)
            idx += 2
        else:
            out.append(ch)
            idx += 1
    return "".join(out)


def parse_state_assignments(label: str) -> Dict[str, str]:
    """Parse TLA+ conjunction state text into {var_name: value_text}."""
    assignments: Dict[str, str] = {}
    current_key: Optional[str] = None
    current_val: List[str] = []
    for raw_line in label.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("/\\"):
            line = line[2:].strip()
            if "=" in line:
                if current_key is not None:
                    assignments[current_key] = " ".join(current_val).strip()
                key, val = line.split("=", 1)
                current_key = key.strip()
                current_val = [val.strip()]
            elif current_key is not None:
                current_val.append(line)
        elif "=" in line and current_key is None and not assignments:
            key, val = line.split("=", 1)
            current_key = key.strip()
            current_val = [val.strip()]
        elif current_key is not None:
            current_val.append(line)
    if current_key is not None:
        assignments[current_key] = " ".join(current_val).strip()
    return assignments


def _parse_dot_attrs(attrs_text: str) -> Dict[str, str]:
    """Parse DOT key=value attributes while ignoring delimiters inside quotes."""
    parsed: Dict[str, str] = {}
    for match in DOT_ATTR_KV_RE.finditer(attrs_text):
        key, quoted_val, bare_val = match.groups()
        if quoted_val is not None:
            parsed[key] = unescape_dot_label(quoted_val)
        elif bare_val is not None:
            parsed[key] = bare_val
    return parsed


def parse_dot_graph(
    dot_text: str,
) -> Tuple[Dict[str, Dict[str, str]], Set[str], List[Tuple[str, str, str]]]:
    """Parse TLC DOT output into (nodes, initial_node_ids, edges)."""
    nodes: Dict[str, Dict[str, str]] = {}
    initials: Set[str] = set()
    edges: List[Tuple[str, str, str]] = []
    for line in dot_text.splitlines():
        m_edge = DOT_EDGE_RE.match(line)
        if m_edge:
            src, dst, attrs_text = m_edge.groups()
            attrs = _parse_dot_attrs(attrs_text)
            if "label" in attrs:
                edges.append((src, dst, attrs["label"].strip()))
            continue
        m_node = DOT_NODE_RE.match(line)
        if m_node:
            node_id, attrs_text = m_node.groups()
            attrs = _parse_dot_attrs(attrs_text)
            if "label" not in attrs:
                continue
            nodes[node_id] = parse_state_assignments(attrs["label"])
            if attrs.get("style", "").strip() == "filled":
                initials.add(node_id)
    return nodes, initials, edges


def remove_invariant_from_cfg(cfg_text: str, invariant: str) -> str:
    """Return a copy of a TLC .cfg with the named invariant removed."""
    out_lines: List[str] = []
    in_invariants = False
    for line in cfg_text.splitlines():
        stripped = line.strip()
        if stripped.startswith(r"\*"):
            out_lines.append(line)
            continue
        code_part, sep, comment_part = line.partition(r"\*")
        m_inv = INVARIANTS_KEYWORD_RE.match(code_part)
        if m_inv:
            in_invariants = True
            rest_tokens = [t for t in m_inv.group(1).split() if t != invariant]
            if rest_tokens:
                rebuilt = "INVARIANT " + " ".join(rest_tokens)
                out_lines.append(f"{rebuilt} {sep}{comment_part}".rstrip())
            else:
                out_lines.append("INVARIANTS")
            continue
        if CFG_SECTION_RE.match(code_part):
            in_invariants = False
            out_lines.append(line)
            continue
        if in_invariants:
            tokens = [t for t in code_part.split() if t != invariant]
            if tokens:
                rebuilt = "  " + " ".join(tokens)
                out_lines.append(f"{rebuilt} {sep}{comment_part}".rstrip())
            continue
        out_lines.append(line)

    cleaned: List[str] = []
    idx = 0
    while idx < len(out_lines):
        cur = out_lines[idx]
        if cur.strip() == "INVARIANTS":
            j = idx + 1
            while j < len(out_lines) and (
                not out_lines[j].strip() or out_lines[j].strip().startswith(r"\*")
            ):
                j += 1
            if j >= len(out_lines) or CFG_SECTION_RE.match(out_lines[j]):
                idx += 1
                continue
        cleaned.append(cur)
        idx += 1
    return "\n".join(cleaned) + "\n"


def choose_projection_vars(
    nodes: Dict[str, Dict[str, str]],
    explicit_vars: Optional[List[str]],
    edges: Optional[List[Tuple[str, str, str]]] = None,
) -> List[str]:
    if explicit_vars:
        return list(explicit_vars)
    if not nodes:
        return []
    sample_keys = sorted(next(iter(nodes.values())).keys())
    changing: Set[str] = set()
    if edges:
        for src, dst, _ in edges:
            st_s = nodes.get(src)
            st_d = nodes.get(dst)
            if not st_s or not st_d:
                continue
            for key in sample_keys:
                if st_s.get(key) != st_d.get(key):
                    changing.add(key)

    preferred = [v for v in PREFERRED_LIFECYCLE_VARS if v in sample_keys]
    if preferred:
        if changing:
            preferred_changing = [v for v in preferred if v in changing]
            if preferred_changing:
                return preferred_changing[:2]
        return preferred[:2]

    cardinalities: List[Tuple[int, int, int, str]] = []
    for key in sample_keys:
        vals = {state.get(key, "") for state in nodes.values()}
        edge_rank = 0 if (not edges or key in changing) else 1
        varying_rank = 0 if 1 < len(vals) <= 12 else 1
        cardinalities.append((edge_rank, varying_rank, len(vals), key))
    cardinalities.sort()
    return [key for _, _, _, key in cardinalities[:2]]


def _canonical_state_key(state: Dict[str, str], proj_vars: List[str]) -> str:
    if not proj_vars:
        return "state"
    parts = [f"{v}={state.get(v, '?')}" for v in proj_vars]
    return ", ".join(parts)


def _strip_quotes(val: str) -> str:
    """Drop the quotes of a TLA+ string, unless nothing visible would be left."""
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"' and val[1:-1].strip():
        return val[1:-1]
    return val


def _default_display_label(state: Dict[str, str], proj_vars: List[str]) -> str:
    if len(proj_vars) == 1:
        return _strip_quotes(state.get(proj_vars[0], "?"))
    return " | ".join(f"{v}: {_strip_quotes(state.get(v, '?'))}" for v in proj_vars)


def _extract_action_name(raw_action: str) -> str:
    cleaned = raw_action.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    if " line " in cleaned:
        cleaned = cleaned.split(" line ", 1)[0].strip()
    return cleaned


def _parse_counterexample_trace(
    blocks: List[str],
) -> Tuple[List[Tuple[str, Dict[str, str]]], List[Dict[str, Any]]]:
    """Parse TLC counterexample blocks into (concrete_states, loop_markers).

    Stuttering ('State N: Stuttering') and lasso ('Back to state K') blocks
    carry no variable assignments; they are returned as loop references to
    previously parsed concrete states rather than empty states.
    """
    parsed: List[Tuple[str, Dict[str, str]]] = []
    loops: List[Dict[str, Any]] = []
    state_num_to_step: Dict[int, int] = {}

    for block in blocks:
        lines = block.splitlines()
        if not lines:
            continue
        header = lines[0].strip()
        assignments = parse_state_assignments("\n".join(lines[1:]))

        m_stutter = TRACE_STUTTER_HDR_RE.match(header)
        if m_stutter and not assignments:
            if parsed:
                last_step = len(parsed)
                loops.append(
                    {
                        "kind": "stuttering",
                        "from_step": last_step,
                        "to_step": last_step,
                        "action": "Stuttering",
                    }
                )
            continue

        m_back = TRACE_BACK_TO_RE.match(header)
        if m_back and not assignments:
            target_num = int(m_back.group(1))
            raw_act = m_back.group(2)
            extracted = _extract_action_name(raw_act) if raw_act else ""
            action = extracted or f"Back to state {target_num}"
            target_step = state_num_to_step.get(target_num)
            if parsed and target_step is not None:
                loops.append(
                    {
                        "kind": "cycle",
                        "from_step": len(parsed),
                        "to_step": target_step,
                        "action": action,
                    }
                )
            continue

        m_hdr = TRACE_STATE_HDR_RE.match(header)
        if m_hdr:
            state_num = int(m_hdr.group(1))
            action = _extract_action_name(m_hdr.group(2))
        else:
            m_gen = TRACE_GENERIC_STATE_HDR_RE.match(header)
            if m_gen:
                state_num = int(m_gen.group(1))
                action = _extract_action_name(m_gen.group(2))
            else:
                state_num = len(parsed) + 1
                action = _extract_action_name(header)
        parsed.append((action, assignments))
        state_num_to_step[state_num] = len(parsed)

    return parsed, loops


def _state_fingerprint(state: Dict[str, str]) -> Tuple[Tuple[str, str], ...]:
    return tuple(sorted(state.items()))


def load_view(path: Optional[Path]) -> Dict[str, Any]:
    if path is None:
        return {}
    if path.is_symlink():
        raise ValueError(f"View file must not be a symlink: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("View file must contain a JSON object.")
    allowed = {"title", "vars", "state_labels", "action_labels", "hide_actions"}
    unknown = set(data.keys()) - allowed
    if unknown:
        raise ValueError(f"Unknown keys in view file: {sorted(unknown)}")
    for map_key in ("state_labels", "action_labels"):
        val = data.get(map_key, {})
        if not isinstance(val, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in val.items()
        ):
            raise ValueError(f"View '{map_key}' must map strings to strings.")
    for list_key in ("vars", "hide_actions"):
        if list_key in data:
            val = data[list_key]
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ValueError(f"View '{list_key}' must be a list of strings.")
    if "title" in data and not isinstance(data["title"], str):
        raise ValueError("View 'title' must be a string.")
    return data


def _view_label(action: str, labels: Dict[str, str]) -> str:
    """TLC 1.8.0 calls an edge `Take("w1")` and 1.7.4 calls it `Take`. A view may use either."""
    name = action.split("(", 1)[0]
    if action == name and name not in labels:
        shared = {v for k, v in labels.items() if k.split("(", 1)[0] == name}
        return shared.pop() if len(shared) == 1 else action
    return labels.get(action, labels.get(name, action))


def _sanitize_mermaid_text(text: str) -> str:
    """Sanitize TLA+ syntax so Mermaid stateDiagram-v2 parses labels cleanly."""
    cleaned = (
        text.replace("<<", "[")
        .replace(">>", "]")
        .replace("|->", "=")
        .replace(":>", "=")
        .replace(" @@ ", ", ")
        .replace("->", " to ")
        .replace("<=", " le ")
        .replace(">=", " ge ")
        .replace("<", " lt ")
        .replace(">", " gt ")
        .replace('"', "'")
        .replace("`", "'")
        .replace(";", ",")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    # Mermaid rejects the diagram on "::" and on a colon at the end, reads "%%{" as a
    # directive, and drops an arrow whose label contains "direction LR".
    cleaned = re.sub(r":(?=:)", ": ", cleaned).replace("%%{", "%% {")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(": ")
    return re.sub(r"direction (?=TB|BT|LR|RL)", "direction: ", cleaned)


def render_mermaid(
    proj_nodes: Dict[str, Dict[str, Any]],
    proj_edges: Dict[Tuple[str, str, str], bool],
    title: Optional[str] = None,
) -> str:
    lines: List[str] = []
    if title:
        lines.append("---")
        lines.append(f"title: {json.dumps(_sanitize_mermaid_text(title))}")
        lines.append("---")
    lines.append("stateDiagram-v2")

    ordered_keys = sorted(proj_nodes.keys())
    id_map = {key: f"S{idx}" for idx, key in enumerate(ordered_keys, 1)}

    for key in ordered_keys:
        meta = proj_nodes[key]
        sid = id_map[key]
        label = _sanitize_mermaid_text(str(meta["label"]))
        mark = meta.get("mark")
        if mark == "breaks":
            rules = ", ".join(sorted(meta["broken_rules"]))
            label = f"{label} [BREAKS: {_sanitize_mermaid_text(rules)}]"
        elif mark == "mayBreak":
            rules = ", ".join(sorted(meta["broken_rules"]))
            label = f"{label} [MAY BREAK: {_sanitize_mermaid_text(rules)}]"
        lines.append(f"    {sid} : {label}")

    for key in ordered_keys:
        if proj_nodes[key].get("initial"):
            lines.append(f"    [*] --> {id_map[key]}")

    for src, dst, action in sorted(proj_edges.keys()):
        lines.append(
            f"    {id_map[src]} --> {id_map[dst]} : {_sanitize_mermaid_text(action)}"
        )

    break_ids = [
        id_map[k] for k in ordered_keys if proj_nodes[k].get("mark") == "breaks"
    ]
    may_ids = [
        id_map[k] for k in ordered_keys if proj_nodes[k].get("mark") == "mayBreak"
    ]
    if break_ids or may_ids:
        lines.append("    classDef breaks fill:#fee2e2,stroke:#b91c1c,stroke-width:2px")
        lines.append(
            "    classDef mayBreak fill:#fef3c7,stroke:#b45309,stroke-width:2px"
        )
        if break_ids:
            lines.append(f"    class {','.join(break_ids)} breaks")
        if may_ids:
            lines.append(f"    class {','.join(may_ids)} mayBreak")

    return "\n".join(lines) + "\n"


def compile_statechart(
    spec: Path,
    out_dir: Path,
    config: Optional[Path] = None,
    vars_list: Optional[List[str]] = None,
    view: Optional[Dict[str, Any]] = None,
    max_states: int = DEFAULT_MAX_STATES,
    timeout: int = 60,
    jar: Optional[Path] = None,
    tla_version: Optional[str] = None,
    jar_sha256: Optional[str] = None,
    fetch_jar: bool = False,
    allow_unpinned_jar: bool = False,
    run_tlc_mod: Any = None,
) -> Dict[str, Any]:
    view = view or {}
    if out_dir.is_symlink():
        raise ValueError(f"Output directory must not be a symlink: {out_dir}")
    if out_dir.exists():
        if not out_dir.is_dir():
            raise ValueError(f"Output path exists and is not a directory: {out_dir}")
        if any(out_dir.iterdir()):
            raise ValueError(f"Output directory must be new or empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    resolved_spec = spec.resolve()
    resolved_cfg = (
        config.resolve() if config is not None else resolved_spec.with_suffix(".cfg")
    )
    if not resolved_cfg.is_file():
        raise ValueError(f"Config file not found: {resolved_cfg}")

    tlc = run_tlc_mod if run_tlc_mod is not None else _load_run_tlc()
    initial_cfg_text = resolved_cfg.read_text(encoding="utf-8")

    jar_extra_kwargs: Dict[str, Any] = {
        "verify_jar": not allow_unpinned_jar,
        "jar": jar,
        "tla_version": tla_version,
        "jar_sha256": jar_sha256,
        "fetch_jar": fetch_jar,
        "allow_unpinned_jar": allow_unpinned_jar,
    }

    findings: List[Dict[str, Any]] = []
    skipped_rules: List[str] = []
    dropped: Set[str] = set()
    violating_fingerprints: Dict[Tuple[Tuple[str, str], ...], Set[str]] = {}
    bug_path_transitions: Set[
        Tuple[Tuple[Tuple[str, str], ...], Tuple[Tuple[str, str], ...]]
    ] = set()

    with tempfile.TemporaryDirectory(prefix="statechart-") as td:
        tmp = Path(td)
        dot_path = tmp / "graph.dot"
        cur_cfg_text = initial_cfg_text
        check_deadlock = True
        first_result: Optional[Dict[str, Any]] = None
        clean_result: Optional[Dict[str, Any]] = None

        for attempt in range(DEFAULT_MAX_RERUNS + 1):
            cur_cfg = tmp / f"attempt_{attempt}.cfg"
            cur_cfg.write_text(cur_cfg_text, encoding="utf-8")
            # Do not pass --dump-dot yet so huge specs cannot fill disk before
            # we know distinct_states <= max_states.
            res = _invoke_run_model_check(
                tlc,
                {
                    "spec": resolved_spec,
                    "config": cur_cfg,
                    "workers": "1",
                    "timeout": timeout,
                    "check_deadlock": check_deadlock,
                    "coverage": True,
                },
                jar_extra_kwargs,
            )
            if first_result is None:
                first_result = res
            status = res.get("status")
            if status in ("unavailable", "error", "syntax_error", "timeout"):
                if not findings:
                    summary: Dict[str, Any] = {
                        "spec": resolved_spec.name,
                        "status": status,
                        "error_summary": res.get("error_summary"),
                    }
                    (out_dir / "summary.json").write_text(
                        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
                    )
                    return summary
                skipped_rules.append(
                    f"Stopped reruns after {len(findings)} violation(s): subsequent TLC "
                    f"run returned {status} ({res.get('error_summary') or 'no details'})."
                )
                break

            if status == "pass":
                clean_result = res
                break

            rule_name = (
                res.get("violated_invariant") if status == "violation" else "NoDeadlock"
            ) or "UnknownProperty"
            trace, loops = _parse_counterexample_trace(res.get("counterexample") or [])
            truncated = bool(res.get("counterexample_truncated"))
            findings.append(
                {
                    "rule": rule_name,
                    "status": status,
                    "summary": res.get("error_summary"),
                    "truncated": truncated,
                    "steps": [
                        {"step": i + 1, "action": act, "state": st}
                        for i, (act, st) in enumerate(trace)
                    ],
                    "loops": loops,
                }
            )
            prev_fp: Optional[Tuple[Tuple[str, str], ...]] = None
            for _, st in trace:
                cur_fp = _state_fingerprint(st)
                if prev_fp is not None:
                    bug_path_transitions.add((prev_fp, cur_fp))
                prev_fp = cur_fp
            if trace and not truncated:
                violating_fingerprints.setdefault(
                    _state_fingerprint(trace[-1][1]), set()
                ).add(rule_name)

            distinct_now = res.get("distinct_states")
            if (
                distinct_now is not None
                and int(distinct_now) > DEFAULT_MAX_RERUN_STATES
            ):
                skipped_rules.append(
                    f"Stopped reruns after {distinct_now} distinct states "
                    f"(cap {DEFAULT_MAX_RERUN_STATES})."
                )
                break
            if status == "deadlock":
                if not check_deadlock:
                    break
                check_deadlock = False
            elif rule_name in dropped or rule_name == "UnknownProperty":
                skipped_rules.append(
                    f"Could not isolate further rules after {rule_name}."
                )
                break
            else:
                dropped.add(rule_name)
                new_cfg = remove_invariant_from_cfg(cur_cfg_text, rule_name)
                if new_cfg == cur_cfg_text:
                    skipped_rules.append(
                        f"Could not drop {rule_name} from config "
                        "(may be temporal property)."
                    )
                    break
                cur_cfg_text = new_cfg
        else:
            skipped_rules.append(
                f"Reached rerun limit ({DEFAULT_MAX_RERUNS}); "
                "later rules may not be checked."
            )

        assert first_result is not None
        final_res = clean_result or first_result
        raw_distinct = final_res.get("distinct_states")
        raw_generated = final_res.get("states_generated")
        depth = final_res.get("depth")
        dead_actions = (clean_result or first_result).get("dead_actions") or []

        export_error: Optional[str] = None
        distinct_states: Optional[int]
        states_generated: Optional[int] = (
            int(raw_generated) if raw_generated is not None else None
        )

        # Fail closed when distinct_states is missing rather than silently
        # treating None as 0 and exporting a potentially unbounded DOT graph.
        if raw_distinct is None:
            distinct_states = None
            export_error = (
                "TLC did not report distinct_states; refusing DOT export for "
                "unbounded or incomplete state count."
            )
            if not findings:
                err_summary: Dict[str, Any] = {
                    "spec": resolved_spec.name,
                    "status": "error",
                    "chart_mode": "export_failed",
                    "chart_written": False,
                    "states_generated": states_generated,
                    "distinct_states": None,
                    "depth": depth,
                    "error_summary": export_error,
                }
                (out_dir / "summary.json").write_text(
                    json.dumps(err_summary, indent=2) + "\n", encoding="utf-8"
                )
                return err_summary
            over_budget = True
        else:
            distinct_states = int(raw_distinct)
            over_budget = distinct_states > max_states

        explicit_vars = vars_list if vars_list is not None else view.get("vars")
        state_labels: Dict[str, str] = view.get("state_labels") or {}
        action_labels: Dict[str, str] = view.get("action_labels") or {}
        hide_actions: Set[str] = set(view.get("hide_actions") or [])

        nodes: Dict[str, Dict[str, str]] = {}
        initials: Set[str] = set()
        edges: List[Tuple[str, str, str]] = []
        if (
            not over_budget
            and distinct_states is not None
            and clean_result is not None
            and not skipped_rules
        ):
            dump_cfg = tmp / "dump_graph.cfg"
            dump_cfg.write_text(cur_cfg_text, encoding="utf-8")
            dump_res = _invoke_run_model_check(
                tlc,
                {
                    "spec": resolved_spec,
                    "config": dump_cfg,
                    "workers": "1",
                    "timeout": timeout,
                    "check_deadlock": False,
                    "dump_dot": dot_path,
                },
                jar_extra_kwargs,
            )
            if dump_res.get("status") == "pass" and dot_path.is_file():
                nodes, initials, edges = parse_dot_graph(
                    dot_path.read_text(encoding="utf-8")
                )
            else:
                dump_status = dump_res.get("status") or "error"
                dump_detail = dump_res.get("error_summary") or "DOT file not produced"
                export_error = f"DOT graph export failed ({dump_status}): {dump_detail}"
                if not findings:
                    err_summary = {
                        "spec": resolved_spec.name,
                        "status": dump_status if dump_status != "pass" else "error",
                        "chart_mode": "export_failed",
                        "chart_written": False,
                        "states_generated": states_generated,
                        "distinct_states": distinct_states,
                        "depth": depth,
                        "error_summary": export_error,
                    }
                    (out_dir / "summary.json").write_text(
                        json.dumps(err_summary, indent=2) + "\n", encoding="utf-8"
                    )
                    return err_summary

        known_vars = {name for state in nodes.values() for name in state}
        for f in findings:
            known_vars.update(name for step in f["steps"] for name in step["state"])
        unknown_vars = [v for v in explicit_vars or [] if v not in known_vars]
        if known_vars and unknown_vars:
            raise ValueError(
                f"Unknown variable(s) for the chart: {', '.join(unknown_vars)}. "
                f"This spec has: {', '.join(sorted(known_vars))}."
            )

        proj_vars = choose_projection_vars(nodes, explicit_vars, edges=edges)
        if not proj_vars and findings:
            sample_trace_state = (
                findings[0]["steps"][0]["state"] if findings[0]["steps"] else {}
            )
            proj_vars = choose_projection_vars({"0": sample_trace_state}, explicit_vars)

        proj_nodes: Dict[str, Dict[str, Any]] = {}
        proj_edges: Dict[Tuple[str, str, str], bool] = {}
        hidden_used: Set[str] = set()
        unmatched_violation_endpoints: List[Dict[str, Any]] = []
        chart_mode = "full"

        if nodes and not over_budget:
            node_to_key: Dict[str, str] = {}
            matched_violation_fps: Set[Tuple[Tuple[str, str], ...]] = set()
            for nid, st in nodes.items():
                raw_key = _canonical_state_key(st, proj_vars)
                label = state_labels.get(raw_key) or _default_display_label(
                    st, proj_vars
                )
                fp = _state_fingerprint(st)
                broken_here = frozenset(violating_fingerprints.get(fp, set()))
                if broken_here:
                    matched_violation_fps.add(fp)
                bucket_key = json.dumps([label, sorted(broken_here)])
                entry = proj_nodes.setdefault(
                    bucket_key,
                    {
                        "label": label,
                        "initial": False,
                        "concrete_count": 0,
                        "broken_count": 0,
                        "broken_rules": set(),
                        "mark": None,
                    },
                )
                entry["concrete_count"] += 1
                if nid in initials:
                    entry["initial"] = True
                if broken_here:
                    entry["broken_count"] += 1
                    entry["broken_rules"].update(broken_here)
                node_to_key[nid] = bucket_key

            for fp, rules in sorted(violating_fingerprints.items()):
                if fp not in matched_violation_fps:
                    unmatched_violation_endpoints.append(
                        {
                            "rules": sorted(rules),
                            "state": dict(fp),
                        }
                    )

            for entry in proj_nodes.values():
                if entry["broken_count"] == 0:
                    entry["mark"] = None
                elif entry["broken_count"] == entry["concrete_count"]:
                    entry["mark"] = "breaks"
                else:
                    entry["mark"] = "mayBreak"

            for src, dst, raw_act in edges:
                src_fp = _state_fingerprint(nodes.get(src, {}))
                dst_fp = _state_fingerprint(nodes.get(dst, {}))
                on_bug_path = (src_fp, dst_fp) in bug_path_transitions
                if not on_bug_path and hide_actions & {
                    raw_act,
                    raw_act.split("(", 1)[0],
                }:
                    hidden_used.add(raw_act)
                    continue
                sk = node_to_key.get(src)
                dk = node_to_key.get(dst)
                if sk is None or dk is None:
                    continue
                if sk == dk and not on_bug_path:
                    continue
                act_label = _view_label(raw_act, action_labels)
                proj_edges[(sk, dk, act_label)] = True

            fp_to_keys: Dict[Tuple[Tuple[str, str], ...], Set[str]] = {}
            for nid, st in nodes.items():
                bk = node_to_key.get(nid)
                if bk is not None:
                    fp_to_keys.setdefault(_state_fingerprint(st), set()).add(bk)
            for f in findings:
                steps_by_num = {s["step"]: s["state"] for s in f["steps"]}
                for loop in f.get("loops") or []:
                    src_st = steps_by_num.get(loop["from_step"])
                    dst_st = steps_by_num.get(loop["to_step"])
                    if src_st is None or dst_st is None:
                        continue
                    loop_act = _view_label(loop["action"], action_labels)
                    for sk in fp_to_keys.get(_state_fingerprint(src_st), ()):
                        for dk in fp_to_keys.get(_state_fingerprint(dst_st), ()):
                            proj_edges[(sk, dk, loop_act)] = True
        elif findings:
            chart_mode = "bug_paths_only"
            for f in findings:
                rule = f["rule"]
                is_truncated = bool(f.get("truncated"))
                prev_key: Optional[str] = None
                step_keys: Dict[int, str] = {}
                for idx, step in enumerate(f["steps"]):
                    st = step["state"]
                    raw_key = _canonical_state_key(st, proj_vars)
                    label = state_labels.get(raw_key) or _default_display_label(
                        st, proj_vars
                    )
                    fp = _state_fingerprint(st)
                    broken_here = frozenset(violating_fingerprints.get(fp, set()))
                    if idx == len(f["steps"]) - 1 and not is_truncated:
                        broken_here = broken_here | {rule}
                    bucket_key = json.dumps([list(fp), sorted(broken_here)])
                    entry = proj_nodes.setdefault(
                        bucket_key,
                        {
                            "label": label,
                            "initial": idx == 0,
                            "concrete_count": 0,
                            "broken_count": 0,
                            "broken_rules": set(),
                            "mark": None,
                        },
                    )
                    if idx == 0:
                        entry["initial"] = True
                    if broken_here:
                        entry["broken_rules"].update(broken_here)
                        entry["mark"] = "mayBreak" if over_budget else "breaks"
                    if prev_key is not None:
                        act = _view_label(step["action"], action_labels)
                        proj_edges[(prev_key, bucket_key, act)] = True
                    step_keys[step["step"]] = bucket_key
                    prev_key = bucket_key
                for loop in f.get("loops") or []:
                    src_key = step_keys.get(loop["from_step"])
                    dst_key = step_keys.get(loop["to_step"])
                    if src_key is not None and dst_key is not None:
                        loop_act = _view_label(loop["action"], action_labels)
                        proj_edges[(src_key, dst_key, loop_act)] = True
        elif over_budget:
            chart_mode = "omitted_over_budget"
        else:
            chart_mode = "empty"

    chart_written = False
    warnings: List[str] = []
    if export_error:
        warnings.append(export_error)
    if unmatched_violation_endpoints:
        unmatched_rules = sorted(
            {rule for item in unmatched_violation_endpoints for rule in item["rules"]}
        )
        warnings.append(
            f"{len(unmatched_violation_endpoints)} counterexample violation endpoint(s) "
            f"could not be matched to any DOT graph node (rules: "
            f"{', '.join(unmatched_rules)}); red highlight omitted for unmatched state(s)."
        )
    for f in findings:
        if f.get("truncated"):
            warnings.append(
                f"Counterexample for {f['rule']} was truncated at {len(f['steps'])} states; "
                "final retained state is not marked as the violation endpoint."
            )
    if len(proj_edges) > RECOMMENDED_MAX_EDGES:
        warnings.append(
            f"Chart has {len(proj_edges)} edges (recommended <= {RECOMMENDED_MAX_EDGES}); "
            "consider fewer --vars or merging action labels in --view."
        )
    if over_budget and distinct_states is not None:
        warnings.append(
            f"Distinct state count ({distinct_states}) exceeds chart budget ({max_states}); "
            f"mode={chart_mode}. Shrink constants to draw the full graph."
        )
    if dead_actions:
        warnings.append(f"Dead actions (0 hits): {', '.join(dead_actions)}")

    if chart_mode in ("full", "bug_paths_only") and proj_nodes:
        title = view.get("title") or f"{resolved_spec.stem} ({chart_mode})"
        mermaid_text = render_mermaid(proj_nodes, proj_edges, title=title)
        (out_dir / "chart.mmd").write_text(mermaid_text, encoding="utf-8")
        chart_written = True

    report_lines = [
        f"# Statechart Report: {resolved_spec.stem}",
        "",
        f"- **Spec:** `{resolved_spec.name}`",
        f"- **Config:** `{resolved_cfg.name}`",
        f"- **Verdict:** {'FAIL (' + str(len(findings)) + ' rule(s) violated)' if findings else 'PASS'}",
        f"- **States:** {states_generated} generated, {distinct_states} distinct, depth {depth}",
        f"- **Projection variables:** `{', '.join(proj_vars) if proj_vars else '(none)'}`",
        f"- **Chart mode:** `{chart_mode}` ({len(proj_nodes)} states, {len(proj_edges)} transitions)",
        f"- **Dead actions (0 hits):** {', '.join(dead_actions) if dead_actions else 'none'}",
        "- **Highlighting scope:** Only the shortest counterexample endpoint returned by TLC per violated rule is highlighted in the chart.",
    ]
    if hidden_used:
        report_lines.append(
            f"- **Hidden actions (via view):** {', '.join(sorted(hidden_used))}"
        )
    if warnings:
        report_lines.extend(["", "## Warnings", ""])
        for w in warnings:
            report_lines.append(f"- {w}")
    if unmatched_violation_endpoints:
        report_lines.extend(["", "## Unmatched Violation Endpoints", ""])
        for item in unmatched_violation_endpoints:
            rules_str = ", ".join(item["rules"])
            report_lines.append(
                f"- Rules `{rules_str}`: state `{json.dumps(item['state'], sort_keys=True)}` "
                "was not present in the exported DOT graph."
            )
    if skipped_rules:
        report_lines.extend(["", "## Rules not checked", ""])
        for sr in skipped_rules:
            report_lines.append(f"- {sr}")
    if findings:
        report_lines.extend(["", "## Violated Rules and Shortest Paths", ""])
        report_lines.append(
            "Only the shortest counterexample endpoint per violated rule is "
            "highlighted in the diagram. Other concrete states may also violate "
            "the same rule. States breaking different rule sets are kept separate."
        )
        report_lines.append("")
        for f in findings:
            report_lines.append(f"### {f['rule']} ({f['status']})")
            report_lines.append("")
            for step in f["steps"]:
                st_text = _canonical_state_key(step["state"], proj_vars)
                report_lines.append(
                    f"{step['step']}. `{step['action']}` -> `{st_text}`"
                )
            for loop in f.get("loops") or []:
                if loop["kind"] == "stuttering":
                    report_lines.append(
                        f"- Stutters forever at step {loop['to_step']} (`{loop['action']}`)"
                    )
                else:
                    report_lines.append(
                        f"- Loops back to step {loop['to_step']} via `{loop['action']}`"
                    )
            if f.get("truncated"):
                report_lines.append(
                    f"*(Trace truncated at {len(f['steps'])} states; "
                    "re-run TLC directly to inspect the violating terminal state.)*"
                )
            report_lines.append("")
    report_lines.extend(["", "## Projected Transitions", ""])
    if proj_edges:
        for src, dst, act in sorted(proj_edges.keys()):
            sl = proj_nodes[src]["label"]
            dl = proj_nodes[dst]["label"]
            report_lines.append(f"- `{sl}` -> `{dl}` (`{act}`)")
    else:
        report_lines.append("- (none)")
    report_lines.append("")
    (out_dir / "report.md").write_text("\n".join(report_lines), encoding="utf-8")

    summary = {
        "spec": resolved_spec.name,
        "status": "violation" if findings else "pass",
        "chart_mode": chart_mode,
        "chart_written": chart_written,
        "states_generated": states_generated,
        "distinct_states": distinct_states,
        "depth": depth,
        "projection_vars": proj_vars,
        "projected_states": len(proj_nodes),
        "projected_transitions": len(proj_edges),
        "dead_actions": dead_actions,
        "hidden_actions": sorted(hidden_used),
        "findings_count": len(findings),
        "findings": findings,
        "unmatched_violation_endpoints": unmatched_violation_endpoints,
        "skipped_rules": skipped_rules,
        "export_error": export_error,
        "warnings": warnings,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = KitArgumentParser(
        description="Compile a TLA+ spec checked by TLC into a Mermaid stateDiagram-v2."
    )
    parser.add_argument("spec", type=Path, help="Path to the .tla file.")
    parser.add_argument("--config", type=Path, default=None, help="Optional .cfg path.")
    parser.add_argument(
        "--out", type=Path, required=True, help="New or empty output directory."
    )
    parser.add_argument(
        "--vars",
        type=str,
        default=None,
        help="Comma-separated state variables to project onto.",
    )
    parser.add_argument(
        "--view",
        type=Path,
        default=None,
        help=(
            "Optional declarative JSON view file "
            "(title, vars, state_labels, action_labels, hide_actions)."
        ),
    )
    parser.add_argument(
        "--max-states",
        type=int,
        default=DEFAULT_MAX_STATES,
        help=f"Maximum distinct states for a full chart (default: {DEFAULT_MAX_STATES}).",
    )
    parser.add_argument(
        "--timeout", type=int, default=60, help="Per-run TLC timeout in seconds."
    )
    parser.add_argument(
        "--jar", type=Path, default=None, help="Explicit path to tla2tools.jar."
    )
    parser.add_argument(
        "--tla-version",
        type=str,
        default=None,
        help="Pinned TLC version from tla2tools.lock.json (for example 1.7.4 or 1.8.0).",
    )
    parser.add_argument(
        "--jar-sha256",
        type=str,
        default=None,
        help="Require tla2tools.jar to match this 64-hex SHA-256 digest.",
    )
    parser.add_argument(
        "--fetch-jar",
        action="store_true",
        help="Download and SHA-256-verify the locked tla2tools.jar if missing.",
    )
    parser.add_argument(
        "--allow-unpinned-jar",
        action="store_true",
        help="Skip lockfile SHA-256 verification for tla2tools.jar.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_states < 1:
        parser.error("--max-states must be at least 1")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1")
    vars_list = (
        [v.strip() for v in args.vars.split(",") if v.strip()] if args.vars else None
    )
    try:
        view = load_view(args.view)
        summary = compile_statechart(
            spec=args.spec,
            out_dir=args.out,
            config=args.config,
            vars_list=vars_list,
            view=view,
            max_states=args.max_states,
            timeout=args.timeout,
            jar=args.jar,
            tla_version=args.tla_version,
            jar_sha256=args.jar_sha256,
            fetch_jar=args.fetch_jar,
            allow_unpinned_jar=args.allow_unpinned_jar,
        )
    except (ValueError, OSError, json.JSONDecodeError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error_summary": str(exc)}))
        return 1

    print(json.dumps(summary, indent=2))
    if summary["status"] == "pass":
        return 0
    if summary["status"] == "violation":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
