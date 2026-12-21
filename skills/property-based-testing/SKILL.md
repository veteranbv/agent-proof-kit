---
name: property-based-testing
description: >-
  Write deterministic, zero-cost CI property-based tests and fuzzers for
  parsers, serializers, redactors, validators, merge logic, and policy
  evaluators across Python (Hypothesis), JS/TS (fast-check), and Go
  (testing.F). Covers deterministic CI profiles, permanent regression pinning,
  weekly rotating-seed exploration, and mutant-kill verification.
---

# Property-Based Testing

Use property-based testing whenever correctness depends on holding an invariant
across a wide input space: parsers, serializers, canonicalizers, redactors,
validators, merge or reconciliation functions, and policy evaluators.

For stateful interleavings, locks, retries, or crash/signal lifecycles, pair
this with `state-machine-audit` and TLA+.

## Core Rules (All Languages)

1. **Test invariants, not re-implementations.** Good properties check
   crash-freedom on arbitrary inputs, round-trip preservation, idempotency
   (`f(f(x)) == f(x)`), monotonicity (wrappers never weaken a deny/ask policy),
   non-destructive merges (unmanaged keys survive), and redaction (secrets
   never leak to output). Never duplicate production logic inside the test.
2. **Constrain generators to valid semantic contracts.** If a property wraps a
   command or payload to test preservation, keep wrappers execution-preserving.
   Do not generate wrappers (such as inert single-quoting around a shell
   command) that disable execution and create false positives.
3. **Never skip silently.** Import the property library directly so a missing
   dependency fails CI loudly. Fail CI if 0 property tests are collected.
4. **Fast deterministic PR CI, deeper weekly exploration.** Keep PR CI
   deterministic (`$0` extra infrastructure, fixed seed/derandomized, bounded
   example count) so flakes never block merges. Run a weekly scheduled job with
   a higher example count and a logged rotating seed.
5. **Pin real failures permanently.** Every shrunk counterexample found locally
   or in weekly exploration gets pinned as a permanent explicit regression
   example alongside the property.
6. **Prove every property kills a mutant before merge.** Introduce a realistic
   1-line mutant that breaks the guarded invariant, confirm the new property
   fails on it, then restore clean code and confirm the suite passes.

## Python (`Hypothesis`)

- **Imports:** Always use plain `import hypothesis` (never `pytest.importorskip`
  or `try/except ImportError` skipping).
- **CI profile:** Register and load a deterministic `ci` profile for PR runs:
  ```python
  from hypothesis import settings

  settings.register_profile(
      "ci",
      derandomize=True,
      database=None,
      deadline=None,
      print_blob=True,
      max_examples=100,  # 50..200 depending on per-example cost
  )
  settings.register_profile(
      "explore",
      derandomize=False,
      database=None,
      deadline=None,
      print_blob=True,
      max_examples=500,
  )
  ```
- **Collection guard:** In CI, verify collected test count is greater than 0
  before declaring success.
- **Pinning counterexamples:** Pin shrunk failures with `@example(...)` so they
  always execute first. Never commit `@reproduce_failure(...)` to the repo.
- **Weekly exploration:** Run a scheduled workflow with `HYPOTHESIS_PROFILE=explore`,
  `max_examples=500`, and a rotating integer seed printed to the workflow log
  (supporting `workflow_dispatch` with an optional `seed` input to reproduce a
  prior run).
- **Dependency pinning:** Pin `hypothesis` (and transitive packages) in the
  repo's lockfile or hash-pinned CI requirements file.
- **Mutant-kill proof:** Confirm each property fails against a temporary 1-line
  mutant before committing.

## JavaScript / TypeScript (`fast-check`)

- **PR CI:** Fix a deterministic `seed` and set `numRuns: 100` in
  `fc.assert(fc.property(...), { seed, numRuns: 100 })`.
- **Weekly exploration:** Run with `numRuns: 500` and a rotating seed printed
  before execution (accepting an override env var to replay a failing seed).
- **Pinning counterexamples:** Pin shrunk counterexamples via the `examples`
  option on `fc.assert(...)` or dedicated regression test cases.
- **Collection guard and mutant-kill proof:** Fail if 0 property tests run,
  and prove each property fails on a real 1-line mutant before merge.

## Go (Native `testing.F` Fuzzing)

- **Seed corpus:** Seed inputs with `f.Add(...)` and commit regression entries
  discovered by fuzzing under `testdata/fuzz/<FuzzTestName>/`.
- **PR CI:** Run the committed corpus deterministically (`go test ./...`) plus
  a fast bounded fuzz smoke (`go test -run=^$ -fuzz=^Fuzz... -fuzztime=3s`).
- **Weekly exploration:** Run a scheduled workflow with a longer fuzz budget
  (for example `-fuzztime=60s` per target) and commit any new crashing corpus
  file alongside the fix.
- **Mutant-kill proof:** Confirm the fuzz target fails on a temporary 1-line
  mutant before merging.

## Workflow Checklist

When adding property tests to a repo:

1. Pin the test dependency cleanly (with hashes if CI uses `--require-hashes`).
2. Add focused `test_*_properties.py` (or language equivalent) covering real
   boundary invariants, with at least one pinned regression example per
   property.
3. Run the mutant-kill check against a temporary 1-line mutant for each
   property and record which mutant each property caught.
4. Wire deterministic PR CI (`max_examples=50..200` / `numRuns: 100` /
   `-fuzztime=3s`, failing on 0 collected tests).
5. Wire a weekly rotating-seed exploration workflow with SHA-pinned actions,
   `permissions: {}` at top level, job `contents: read`, and
   `persist-credentials: false`.
