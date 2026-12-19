# State Machine Audit Report Template

Use this structure for the final report. Keep every claim tied to repo-relative
`file:line` evidence and its proof level.

````markdown
# State Machine Audit: <Repo or Subsystem Name>

- **Scope**: <paths/subsystems audited; excluded paths>
- **Commit / Ref**: <git SHA or working tree state>
- **Verification Mode**: <TLC executed (version) | Symbolic + static only (TLC unavailable)>
- **Artifacts**: <path to generated .tla / .cfg files, if any>

## Executive Summary

- **State machines found**: X total (Y explicit, Z implicit)
- **Modeled in TLA+**: N machines (M TLC-verified)
- **Findings**: A critical, B high, C medium, D low
- **Top 3 risks**:
  1. <Short concrete statement of highest-impact failure mode>
  2. <Second highest>
  3. <Third highest>

## State Machine Inventory

| ID | Machine | Kind | Subsystem | State Representation (`file:line`) | Risk | Modeled in TLA+? |
| --- | --- | --- | --- | --- | --- | --- |
| SM-01 | <Name> | implicit | <subsystem> | `<dir/file.ext:line>` (`flag_a`, `flag_b`, `status`) | critical | yes (TLC) |

## Priority Findings

Repeat this block per finding, sorted by severity (`critical` -> `low`).

### [SEVERITY] F-01: <Concrete bug title> (`SM-01`)

- **Failure class**: <illegal-state | unhandled-transition | stuck-state | race-toctou | signal-teardown | split-brain | hidden-abstraction>
- **Proof level**: <`tlc-verified` | `symbolic-trace` | `static-inspection`>
- **Empirical confirmation**: <confirmed via reproducer/test | pending local repro | static only>
- **Code locations**:
  - State: `<dir/file.ext:line>`
  - Mutators/guards: `<dir/file.ext:line>`, `<dir/file.ext:line>`
- **Broken invariant**: <Plain-English statement + TLA+ invariant name if modeled>
- **Failing trace**:
  1. Initial state: `...`
  2. Event / action (`<dir/file.ext:line>`): `...`
  3. Interleaving / failure (`<dir/file.ext:line>`): `...`
  4. Result: `...` (violates invariant)
- **Fix**: <Specific state-type / transition-table / atomic guard change>
- **Regression constraint**: <Specific linter rule, compiler check, DB constraint, or property test>

## Explicit State Models and TLA+ Results

For each modeled machine:

### SM-01: <Machine Name>

- **Actual vs intended states**: <Brief note on representable illegal states>
- **TLA+ files**: `<output_dir>/<Machine>.tla`, `<output_dir>/<Machine>.cfg`
- **Sync baseline & bounds**: <last spec commit on main / `--pr-base` on PRs (or optional `@sync-commit` for out-of-repo specs)>; constants `<...>`; excluded outside-model boundary `<...>`
- **Check status**: <TLC pass/fail + states generated, distinct states, depth, dead actions count; OR symbolic check + exact `run_tlc.py` command>
- **Able-to-fail mutation check**: <temporary break tested on passing spec and resulting counterexample, or n/a for pre-fix failing spec>
- **Statechart**: <paste compiled `chart.mmd` from `statechart.py` or note omitted-over-budget; do not hand-draw>

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Authorizing : submit
    Authorizing --> Paid : capture_ok
    Authorizing --> Failed : capture_err
```

## Architectural Hardening Plan

1. **Collapse implicit state into explicit types**: <ordered list of machines>
2. **Tighten mechanical constraints (linters, schemas, types)**: <exact rules to add>
3. **Verification tests**: <state-machine/property tests or CI `kit.py verify` target>
4. **Follow-up recommendations**:
   - **Security review**: <specific boundary machines recommended for dedicated security review>
   - **Spec-driven rewrite candidates**: <only when an abstraction layer hides too much state to patch cleanly>

## Limits and Coverage Gaps

- <Files, external services, or runtime behaviors not inspected>
- <Assumptions made about concurrency, persistence, or deployment>
````
