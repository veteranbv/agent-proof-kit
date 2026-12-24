---
name: statechart
description: >-
  Check a TLA+ model with TLC and compile its reachable state graph into a sound
  Mermaid stateDiagram-v2 plus a plain-English report of shortest counterexample
  paths and dead actions. Use when asked to draw a statechart from a TLA+ spec,
  visualize a state machine from TLC, review whether a formal model matches user
  intent, or inspect violated invariants visually.
---

# Statechart

Compile a TLA+ model checked by TLC into a Mermaid `stateDiagram-v2` and a
plain-English report so an operator can review whether the model matches intent
without hand-drawing a diagram that drifts from the spec.

Adapted in design from `cursor/plugins/pstack/skills/statechart` (MIT License;
see [LICENSE](LICENSE)).

## Run

If the target repository has `tools/tla/`, run `python3 -I tools/tla/statechart.py`;
otherwise run the bundled [statechart.py](scripts/statechart.py) in this
skill's `scripts/` directory.

`statechart.py` runs on Python 3.9+ (stdlib only), loads `run_tlc.py` from its
own directory only, and requires a SHA-256-verified `tla2tools.jar` before
running Java. If the jar is missing, add `--fetch-jar` once to download it.
Always pass a new or empty `--out` directory outside the target repository.

```bash
python3 -I tools/tla/statechart.py path/to/Spec.tla \
  --out /tmp/spec-statechart \
  [--config path/to/Spec.cfg] \
  [--vars phase,status] \
  [--view /tmp/view.json] \
  [--max-states 2000] \
  [--timeout 60]
```

Outputs written to `--out`:
- `chart.mmd`: Mermaid `stateDiagram-v2` compiled directly from TLC's DOT export
  (or shortest bug paths only when distinct states exceed `--max-states`).
  Omitted when the spec passes and exceeds `--max-states`.
- `report.md`: verdict, state/depth counts, dead actions (`0` total hits),
  warnings, skipped rules, shortest counterexample paths, and projected
  transitions.
- `summary.json`: machine-readable summary (also printed to stdout).

Exit codes: `0` pass, `2` violation or deadlock found, `1` error, unverified
jar, or unavailable backend.

## Optional Declarative View (`--view`)

Use a plain JSON file (never executable code) to translate model names into
operator-facing words. Supported keys only:

```json
{
  "title": "Atomic file lock",
  "vars": ["lockState"],
  "state_labels": {
    "lockState=\"free\"": "Unlocked",
    "lockState=\"held\"": "Lock held",
    "lockState=\"stale\"": "Stale lock"
  },
  "action_labels": {
    "Acquire": "acquire lock",
    "Release": "release lock",
    "ReclaimStale": "reclaim stale lock"
  },
  "hide_actions": ["Terminated"]
}
```

Aim for 20 arrows or fewer by projecting onto 1 or 2 user-facing lifecycle
variables and merging equivalent action labels.

## Soundness Rules

- **Never hand-edit `chart.mmd` to drop a state or edge.** Change `--vars` or
  `--view` and rerun so the diagram stays tied to TLC.
- **Collect every violated invariant.** When an invariant fails, the script
  records its shortest counterexample, drops that invariant from a temporary
  config copy, and reruns (up to a cap) until no rule breaks. Any unchecked
  rules are listed under `Rules not checked`.
- **Mark only the shortest counterexample endpoint per violated rule.** Concrete
  states that break different rules are never merged into one clean-looking box.
  Error markers reflect only the shortest counterexample endpoint returned by
  TLC for each violated rule, not an exhaustive listing of every failing state
  in the state space.
- **Never hide a bug-path transition.** `hide_actions` skips steps that sit on
  a recorded counterexample path. Always list hidden actions in the handoff.
- **Respect the state budget.** Full-graph DOT export runs only after verifying
  `distinct_states <= --max-states` (default `2000`), so large models cannot fill
  disk. Above the cap, only bug paths are drawn; shrink constants if you need a
  full overview chart.
- **Replay every bug path against real code.** When a TLA+ spec models existing
  code, confirm each violated path with a unit test or live reproduction before
  claiming a product bug.

## Hand Off

Show `chart.mmd` (in a `mermaid` block), summarize each violated rule in one
plain sentence with its shortest numbered path from `report.md`, note any dead
actions, hidden actions, or `Rules not checked`, state what the model leaves
out, and include the exact command to regenerate the output folder.
