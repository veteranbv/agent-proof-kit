---
name: maintain-formal-verification-skill
description: >-
  Bring a repository's TLA+ specs and formal-verification skills back in sync
  with code after merges or refactors: find commits touching covered files,
  check broken file:line anchors, update models from code (not from results),
  rerun with coverage and mutation checks, and separate verification drift from
  real code bugs. Use when asked whether a TLA+ model is still true to the code,
  to check spec drift, or to maintain a formal verification skill.
---

# Maintain a Formal Verification Skill

A formal check proves a property of what it describes. When code changes and
the spec does not, the check keeps passing against code that no longer exists.
That green pass is the dangerous case. This skill handles the drift that builds
up from merges, edits made without the subsystem verify skill, and refactors.

Adapted from `cursor/plugins/pstack/skills/maintain-formal-verification-skill`
(MIT License; see [LICENSE](LICENSE)).

Drift checking is a co-change review trigger, not semantic proof. It flags when
covered code changed without a substantive spec edit or when `file:line`
anchors broke, and a human or agent still has to read the diff to confirm the
model matches the code.

## Script Invocation

This skill does not ship standalone scripts inside its own directory. It
requires either `tools/tla/` vendored into the target repository (recommended,
via `kit.py init`) or the companion `state-machine-audit` skill installed
alongside it.

When `tools/tla/` is present, run `python3 -I tools/tla/kit.py`,
`python3 -I tools/tla/check_spec_drift.py`, and `python3 -I tools/tla/run_tlc.py`.
If `tools/tla/` is not vendored yet, run the bundled `scripts/check_spec_drift.py`
and `scripts/run_tlc.py` copies from an installed `state-machine-audit` skill.

## Outcomes

Assign each checked spec or verify skill one outcome (or `updated` + `bug` when
updating the spec to match code exposes a real defect):

- **in sync**: no change since the last baseline alters what the check
  describes, anchors resolve, and the check passes with zero dead actions.
- **updated**: the code changed, the verification now describes the new code,
  and the check passes.
- **bug**: the verification describes the current code, and the code breaks the
  property. This is a product finding, not drift.
- **blocked**: the check could not be brought back in line or could not run.
  State exactly why.

## Edit Scope

Edit only verification artifacts (specs, configs, lockfiles, harnesses, and the
verify skill itself). Never edit product code or touch production hosts during
a maintenance run unless the user asks. Put verification updates in their own
PR, separate from any product fix. Never weaken a property or model just to
make a check pass.

## Pass

1. **Find the checks and run drift detection.** Locate project-local verify
   skills under `.agents/skills/` (or `.claude/skills/`) plus tracked `.tla`
   specs. Run drift checks against the repo root:

```bash
python3 -I tools/tla/check_spec_drift.py --repo . --strict --format json
```

   Record the baseline commit used for each spec. For in-repo specs,
   `@sync-commit:` should be **omitted by default** because GitHub squash-merge
   rewrites commit SHAs and breaks `main` on the next clone; `check_spec_drift.py`
   uses the last commit that modified the `.tla` file on `main` and `--pr-base`
   on pull requests. If an out-of-repo spec sets optional `@sync-commit:`,
   record that SHA.

2. **Run it as it is.** Run full verification (`python3 -I tools/tla/kit.py verify --format text`)
   or strict single-spec TLC before editing anything:

```bash
python3 -I tools/tla/run_tlc.py path/to/Spec.tla --strict --coverage --format text
```

   A pass here proves only that the old description still holds.

3. **Read every change to covered code.** Diff the covered files from the
   baseline commit to `HEAD` and read commit messages. Also inspect moved or
   renamed functions, broken or bare-basename `file:line` anchors (rewrite bare
   basenames to repo-relative paths such as `\* src/lock.py:42`), and **new
   callers** writing the same guarded state or lockfile. Classify each change:
   - **No effect**: formatting, comments, or paths outside the modeled scope
     (verify against the model, not just the commit message).
   - **Verification no longer describes the code**: an atomic step split into
     two, a branch or signal-handler transition changed, a guard moved, or a
     new path reaches guarded state. Update the model or harness.
   - **Promise changed on purpose**: doc comment, tests, ADR, or commit message
     shows the intended guarantee changed. Update the property and cite that
     evidence.
   - **Promise may be broken**: behavior changed with no evidence the promise
     changed. Treat any resulting failure as a bug candidate.

4. **Update from the code, not from the result.** Update the model, repo-relative
   anchors, and `@covers:` list from the actual code *before* rerunning. Do not
   make whitespace-only edits to silence drift checks (CI rejects whitespace-only
   PR spec diffs), and do not tune the spec to chase a green badge. Keep bounds
   unchanged unless the code change requires adjusting them (if you shrink a
   bound, state it explicitly).

5. **Rerun and judge each result.**
   - **Pass**: inspect `dead_actions`. Then prove the updated check can still
     fail by introducing one temporary break in a scratch copy (removing a
     guard or reordering a step) and confirming TLC fails with exit code `2`.
     Drop the break.
   - **Fail**: replay the counterexample step by step against the real code. If
     a step is impossible in code, fix the model and say what was wrong. If
     every step is real, report a `bug`: name the introducing commit, state the
     counterexample in the code's words, state the harm in one sentence, and
     add a cheap local reproduction or test outline (do not commit product code
     here). If you want to review the graph, run the `statechart` skill.

6. **Update the lockfile and verify cold.** Whenever you intentionally added,
   renamed, or removed a model, `Next` action, or `INVARIANT`, run:

```bash
python3 -I tools/tla/kit.py lock
python3 -I tools/tla/kit.py verify --format text
```

   For in-repo specs, keep `@sync-commit:` omitted; the commit updating the
   spec becomes the new baseline on `main`. Only update `@sync-commit:` if an
   out-of-repo spec explicitly declares it, and never advance it on a `blocked`
   check. Re-run the subsystem verify skill's exact command once to confirm it
   works cold.

## Report

For each check, report:
- outcome and commits inspected;
- what changed in the verification and why (code shape vs. intended promise
  change with cited evidence);
- rerun result (states, depth, dead actions) and the temporary mutation used to
  confirm the check can still fail;
- whether `tla.lock.json` was updated via `kit.py lock`;
- each bug in plain words (counterexample steps, harm, introducing commit);
- what the check still leaves out, including new callers it does not cover.

If a check passed *before* you updated it and failed *after*, state plainly
that the earlier pass was on a stale description.
