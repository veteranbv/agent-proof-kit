---
name: create-formal-verification-skill
description: >-
  Generate a project-local living verification skill under
  .agents/skills/verify-<area>/ that formally verifies one high-risk subsystem
  or invariant, pins covered files and lockfile expectations, proves the check
  can fail on a broken variant, and keeps the next agent checking changes
  against the property. Use when asked to create a formal verification skill,
  add a permanent TLA+ verify skill for a subsystem, or prove an invariant for
  races, retries, locks, or cross-host protocols.
---

# Create a Formal Verification Skill

A test checks the cases someone thought to write. Formal verification checks
every case inside a stated scope: every interleaving of steps in a model, or
every input up to a bound. This skill picks the highest-risk promise in a repo
(or the subsystem the user named), verifies it with the right tool, and leaves
a project-local skill under `.agents/skills/verify-<area>/` that a cold agent
can run mid-change without having seen your work.

Adapted from `cursor/plugins/pstack/skills/create-formal-verification-skill`
(MIT License; see [LICENSE](LICENSE)).

## Script Invocation

This skill does not ship standalone scripts inside its own directory. It
requires either `tools/tla/` vendored into the target repository (recommended,
via `kit.py init`) or the companion `state-machine-audit` (and `statechart`)
skills installed alongside it.

When `tools/tla/` is present, run `python3 -I tools/tla/<script>.py` and
`python3 -I tools/tla/kit.py` to lock and verify. Every generated project-local
`verify-<area>` skill must invoke the repository's vendored
`python3 -I tools/tla/...` commands directly, with zero unexpanded placeholders
and zero machine-local paths.

## 1. Choose the Target From the Code

Answer from the repository; ask the user only what you cannot observe. If the
user named an area, bug, or existing `.tla` spec, start there. Otherwise check
recent git history (`fix`, `revert`, `race`, `lock`, `wedge`, `retry`,
`signal`, `timeout`) and troubleshooting notes to pick a promise where a break
hurts users and unit tests rarely reach the failing path.

Do not touch production hosts or edit product code during this workflow unless
the user asks.

## 2. Let the Question Choose the Tool

Pick the lowest-cost tool that answers the question:
- **Event ordering, races, retries, locks, crashes, cross-host flows**: TLA+
  with TLC (default, run via `python3 -I tools/tla/run_tlc.py` and
  `python3 -I tools/tla/kit.py verify`).
- **Data-structure invariants, parsers, serializers**: property-based testing
  against the real code (Hypothesis, fast-check, proptest) instead of a hand
  model.
- **Memory safety, overflow, Rust unsafe code**: bounded model checking (Kani,
  CBMC) or Verus.
- **Arithmetic or policy constraints**: Z3 / SMT solver.
- **Unbounded properties**: Lean 4 or Dafny.

Prefer a tool the repo's developers and CI can run reproducibly, and state why
you chose it.

## 3. Quality Bar

- **True to the code.** Every action points to real code using a repo-relative
  anchor (`\* src/lock.py:42`, never a bare basename like `\* lock.py:42`,
  which fails `--strict`). What the model treats as one atomic step must be one
  atomic step in the code.
- **Able to fail.** A check you have never seen fail proves nothing. Show each
  property failing on a temporary broken variant (a removed guard or reordered
  step).
- **Zero hidden dead actions.** Run TLC with `--strict --coverage` and
  investigate any action with `0` total hits.
- **Findings stay findings.** If current code breaks the property, report it
  with the counterexample in the code's words. Never weaken a property or model
  to make it pass, and do not silently edit product code.
- **Honest about scope.** State the exact bounds, assumptions, and what is left
  out (such as `SIGKILL`, `finally:` handler restores, or external APIs).
- **Readable without the tool.** State the property and the harm in one plain
  sentence each, and describe counterexamples as numbered steps in code terms.
- **Cheap to rerun.** One command, a SHA-256-pinned `tla2tools.jar`
  (`tools/tla/tla2tools.lock.json`), fast enough to run on every relevant change.
- **Squash-merge safe tracking.** Include `\* @covers: <repo-relative-path>` in
  the `.tla` header and **omit `\* @sync-commit:` by default** for in-repo
  specs. GitHub squash-merge rewrites commit SHAs, so a hardcoded
  `@sync-commit:` breaks `main` on the next clone. When omitted, drift checking
  uses the last commit touching the `.tla` file on `main` and `--pr-base` on
  pull requests. Use `@sync-commit:` only as an optional header for out-of-repo
  specs.
- **Locked in `tla.lock.json`.** After creating or updating the spec, run
  `python3 -I tools/tla/kit.py lock` so CI detects deleted models, dropped
  `Next` actions, or dropped `INVARIANTS`.

## 4. Generate the Project-Local Skill

Create `.agents/skills/verify-<area>/SKILL.md` with YAML frontmatter
`name: verify-<area>` and a concise `description` stating when to reach for it.

From the generated `SKILL.md` alone, a cold agent must be able to:
1. Check whether a change touches covered files, functions, or shared state by
   reading the repo-relative coverage list and running
   `python3 -I tools/tla/check_spec_drift.py --repo . --spec <spec.tla> --strict --format text`.
2. Run the exact repo-local verification commands using
   `python3 -I tools/tla/kit.py verify --format text` (and single-spec
   `python3 -I tools/tla/run_tlc.py <spec.tla> --strict --coverage --format text`)
   with zero placeholders and zero machine-local paths.
3. Read the exit code (`0` pass, `2` finding, `1` runtime/config error) and
   tell a real code bug from a modeling error.
4. For TLA+ models, inspect results with the `statechart` skill by name (do not
   hardcode `statechart`'s internal flags into the generated skill, in case
   they evolve).
5. Refresh `tla.lock.json` via `python3 -I tools/tla/kit.py lock` only after
   confirming intentional action or invariant changes match the code.

## 5. Prove It Before Handing Off

Follow the generated skill once on a temporary scratch change that breaks the
guarded property (for example in a disposable copy of the spec or a scratch
worktree). Confirm the check catches the break. Drop the scratch change, run
`python3 -I tools/tla/kit.py lock` if needed, and confirm
`python3 -I tools/tla/kit.py verify --format text` returns to its baseline
(passing, or failing only on the reported findings). A verify skill that was
never run is a draft.

## 6. Hand Off

Tell the user what you verified, which tool you chose and why, the bounds and
exclusions, any findings in plain words, the exact command to run it, and the
path of the new skill. Point to the `maintain-formal-verification-skill` skill
for keeping it synced after future merges.
