# Fail-Closed Semantics and Limits

Every verifier in `agent-proof-kit` fails closed. Ambiguous output, missing
coverage blocks, unverified binaries, missing lockfile entries, no-op spec
edits, and unkilled demo mutants all fail rather than silently returning green.

## Exit Codes

Every CLI entrypoint (`kit.py`, `run_tlc.py`, `check_spec_drift.py`,
`statechart.py`) uses the same three-way exit contract:

| Exit code | Meaning | Examples |
| --- | --- | --- |
| `0` | Pass | All models passed TLC with complete coverage and zero dead actions; anchors and drift checks passed; `tla.lock.json` matched; demo baselines passed and every mutation was caught; or `--check-only` found a verified backend |
| `1` | Runtime or usage error | Missing or SHA-256-mismatched `tla2tools.jar`, TLA+ syntax or config error, an expression that TLC cannot evaluate, TLC timeout, invalid CLI flags (`--with`, contradictory `--require-lock` + `--allow-missing-lock`), malformed lockfile, or Git failure |
| `2` | Verification or drift finding | Invariant violation, deadlock, dead action (`total == 0`), incomplete or unrecognized strict coverage block, zero models or orphan `.tla`/`.cfg`, untracked `.tla`/`.cfg` files during `verify`, stale covered code, broken or ambiguous `file:line` anchor, unanchored spec under `--strict`, whitespace-only PR spec diff, `tla.lock.json` regression, incomplete or tampered `.vendor-manifest.json`, or a demo mutant that survived testing or failed via syntax/import error instead of an assertion failure |

Scripts and CI jobs can distinguish broken tooling (`1`) from genuine model,
mutation, or drift findings (`2`) without scraping prose logs.

## TLC Execution and Coverage Completeness

When `run_tlc.py` runs in strict mode (`--strict --coverage`, the default under
`kit.py verify`):

1. **Verified jar required by default.** Before spawning Java in any mode
   (`run_tlc.py`, `run_tlc.py --check-only`, `statechart.py`, or `kit.py`),
   the runner hashes the resolved `tla2tools.jar` and compares its SHA-256
   digest against `tools/tla/tla2tools.lock.json` (or `--jar-sha256`), unless
   `--allow-unpinned-jar` is passed explicitly. Any mismatch exits `1`.
   TLC 1.7.4 also stops reading a `.cfg` at some characters without an error and
   ignores the settings after them. The runner rejects such a file first, with
   the line number and exit code `1`.
2. **Deadlock checking stays enabled.** Deadlock detection runs by default.
   Legitimate terminal states should use an explicit `Terminated` stutter
   action instead of disabling deadlock checks globally.
3. **Complete coverage block required.** TLC runs with `-coverage 1`. If the
   coverage statistics section is missing, truncated, or contains zero parsed
   actions, `run_tlc.py --strict` fails closed with exit code `2` (or `1` when
   invoked outside strict coverage mode).
   Only the block that TLC prints after its completion message counts. The
   blocks it prints during a longer run do not.
4. **Unrecognized coverage rows are rejected.** If TLC emits an action-shaped
   row inside the coverage table that the parser does not recognize,
   `run_tlc.py --strict` refuses to guess and fails closed with exit code `2`
   instead of silently ignoring a potentially dead action.
5. **Dead-action check (`total == 0`).** Any top-level action with `0` total
   evaluations triggers status `dead_actions` and exit code `2`. An action that
   never fired usually hides an over-tight guard or unreachable branch.
   Terminal stuttering actions (`total > 0` with `distinct == 0`) are permitted.

## Lockfile Protection (`tla.lock.json`)

Running TLC alone cannot catch someone who silently deletes a failing `.tla`
model, removes an invariant from a `.cfg` file, or strips a failing branch out
of `Next` to get a green build.

`tla.lock.json` pins the expected verification surface of the repository:

- Every tracked model (`.tla` + `.cfg` pair)
- Every action referenced in each model's `Next` relation
- Every invariant listed under `INVARIANTS` (or `INVARIANT`) in each `.cfg`
- The whole `.cfg` as TLC reads it (`cfg_text`), without comments or layout. Any other
  change is a finding, an added `INVARIANT` or `PROPERTY` included. A lock written by
  0.2.0 or older has no `cfg_text`; `verify` still passes and prints a warning until you
  run `kit.py lock`
- Any explicitly declared `helper_modules` (shared `.tla` utility modules that
  have no standalone `.cfg`)

During `kit.py verify`, `tla.lock.json` is required by default (pass
`--allow-missing-lock` only for pre-lock ad-hoc runs). Deleting `tla.lock.json`,
deleting a locked model, dropping a `Next` action, dropping an `INVARIANT`, or
leaving an unregistered tracked model fails with exit code `2`. A malformed
`tla.lock.json` schema fails with exit code `1`. Intentional changes require
running `python3 -I tools/tla/kit.py lock` and committing the updated
`tla.lock.json`, making every relaxation visible in the pull request diff.

The lock does not stop a pull request that edits the lock itself. Review changes to
`tla.lock.json` as you would a change to the specs.

## Drift Detection and PR Rules

`check_spec_drift.py` links each `.tla` spec back to source code through
`\* @covers: <repo-relative-path>` headers and inline `\* dir/file.ext:line`
anchors. It reads line comments and block comments (`(* ... *)`) alike:

- **Strict anchoring (`--strict`).** Every runnable spec must declare at least
  one covered source path. Bare basenames without a directory prefix (for
  example `\* lock.py:42`) are rejected when ambiguous or under strict path
  resolution; always write repo-relative paths (`\* src/lock.py:42`).
- **Path containment.** Anchors containing `..`, absolute paths, or symlink
  escapes outside the repository root are rejected.
- **Line range checks.** Every `file:line` and `file:start-end` anchor must
  point to an existing file and valid line numbers within that file.
- **`@covers:` lines.** One path, or more with commas between them, and then
  ordinary text if you like. The first word, and the first word after a comma in
  the list, has to be a tracked file. If it is not, that is a broken anchor.
- **Main branch baseline.** For in-repo specs without `@sync-commit:`, drift is
  checked against the last change to the `.tla` file on the first-parent history. A
  squash commit or a merge commit counts as one change there, so both stay green
  without hardcoded SHAs. A rebase merge does not, see
  [Merge Behavior in CI](adopting.md#merge-behavior-in-ci). Optional
  `@sync-commit:` remains available for out-of-repo specs. It takes a commit hash
  or a tag. A branch or `HEAD` moves along with the code, so it is rejected.
- **Full history.** A shallow clone can hide when a spec last changed. The check
  then exits `1` instead of guessing. Use `fetch-depth: 0` in
  `actions/checkout`, as `templates/workflows/tla.yml` does.
- **PR mode (`--pr-base`) and whitespace-only rejection.** On a pull request,
  if any covered file changed in `merge-base..HEAD`, the corresponding `.tla`
  spec must also carry a non-whitespace change in that PR. Whitespace-only diffs on the `.tla`
  file (such as adding a trailing space or blank line) are rejected with exit
  code `2` so a contributor or agent cannot bypass the drift check without a
  substantive spec review.
- **File-level `@covers:` granularity and pure-helper separation.** Drift
  checking intentionally operates at file granularity rather than guessing
  which functions affect modeled state. Keep pure formatting, naming, and
  display helpers outside state-machine modules listed in `@covers:` so pure
  helper edits do not trigger noisy spec-drift alerts while state transitions
  stay strictly guarded.

## Property-Based Testing and Mutant-Kill Semantics

Layer 2 (`property-based-testing`) and `examples/redactor-pbt/` follow four
rules so property tests stay fast, deterministic, and trustworthy:

- **Deterministic PR CI profile:** Fix the RNG seed and example budget in pull
  request CI so runs are reproducible and never flake due to random exploration
  or wall-clock deadlines.
- **Weekly rotating-seed exploration:** Run wider budgets on a scheduled
  workflow (`templates/workflows/property-explore.yml`) and pin every newly
  discovered shrunk counterexample permanently in the deterministic PR suite.
- **Collection guards:** Assert the test harness actually collects and runs a
  non-zero example count so empty or skipped property suites cannot silently
  pass.
- **Mutant-kill proof:** Before trusting any new property test, introduce a
  realistic 1-line bug (mutant) and prove the property fails with an assertion
  failure (not a `SyntaxError` or `ImportError`!) before reverting the mutant.
  In `kit.py demo`, a surviving mutant, missing required baseline test, or
  syntax/import error exits `2`.

## Statechart Soundness Boundaries

`statechart.py` loads `run_tlc.py` strictly from its own directory and enforces
the same verified-jar check. When invariants fail, it records the shortest
counterexample per violated rule and marks only that shortest counterexample
endpoint in `chart.mmd`, rather than claiming to enumerate every failing state
in the state space. Full-graph DOT export runs only when distinct states stay
at or below `--max-states` (default `2000`).

## Guardrail and Verification Harness Template Contracts

The reusable stdlib-only templates under `templates/verify/` and
`templates/guardrails/` follow the same fail-closed design:

- **Empirical verification harness (`templates/verify/verify_harness.py`):**
  - Exits `2` before creating any scratch state if `--evidence-dir` is
    non-empty, is a file or broken symlink, or if an explicit `--jar` path is
    missing. Writes every probe log and `summary.json` exclusively via
    `open(..., "x")`.
  - Removes scratch directories without `ignore_errors=True`, records
    `cleanup_error`, and requires `scratch_cleaned` inside `summary["ok"]`.
  - Uses `require(cond, msg)` (always raising `AssertionError` even under
    `python3 -O` / `PYTHONOPTIMIZE=1`) and strips `PYTHONOPTIMIZE` plus
    sensitive credential variables from child environments.
  - Normalizes jars, files, and evidence dirs via `.expanduser().resolve()`
    before `chdir`, normalizes Python interpreters via `os.path.abspath` (never
    `.resolve()`) so `.venv/bin/python` symlinks preserve `pyvenv.cfg`, and
    resolves `tempfile.mkdtemp(...)` for macOS `/var -> /private/var`
    `O_NOFOLLOW` compatibility.
  - Prepends external CLI blocker shims (`exit 97` plus log file) ahead of
    preserved runtime parent dirs (`node`, venv `python`) on an isolated
    `PATH`, failing the run (`exit 1`) if any blocker fires.
  - Runs children in isolated process groups with bounded timeouts and
    process-group teardown (`SIGTERM` then `SIGKILL`).
- **Worktree and host pre-flight (`templates/guardrails/worktree_preflight.py`):**
  - Counts secondary Git worktrees across `--repo` and `--scan-root`
    (deduplicated by `--git-common-dir`, excluding primary checkouts and
    prunable entries) against `--max-worktrees` (default `6`), checks free disk
    floors, and probes swap usage via macOS `sysctl vm.swapusage` or Linux
    `/proc/meminfo`.
  - Exits `0` on pass, `2` on guardrail breach, and `1` on fail-closed probe or
    usage errors (unreadable disk, failing Git/sysctl, missing `/proc/meminfo`
    fields, or unsupported swap platforms).
- **Merged-vs-deployed rollout watermark (`templates/guardrails/check_rollout_watermark.py`):**
  - Walks `git log --first-parent -m` for configurable `--path` prefixes
    against a JSON deploy watermark.
  - Reports `status: "in_sync"` (exit `0`) only when an exact commit watermark
    is verified as an ancestor of the target ref, zero matching commits follow
    it, and optional live probes report no incomplete states.
  - Reports `incomplete: true` (and `status: "incomplete"` with exit `1` when
    zero commits are observed) for missing/invalid watermarks, date-only
    watermarks, `--since-days` fallbacks, shallow/non-ancestor boundaries, or
    unavailable live probes so unproven parity never looks like `in_sync`.
  - Sets `pause_recommended: true` and exits `2` whenever `pending_count`
    exceeds `--threshold` (default `5`).

## Honest Limits

Be clear about what a green run across these layers does and does not establish:

- **Bounded model checking checks the model you wrote against a finite state
  space.** Passing TLC means no violation exists inside the configured
  `CONSTANTS` bounds for the actions you modeled. It does not prove your Python,
  TypeScript, or Go implementation is equivalent to the TLA+ spec, nor does it
  rule out bugs that appear only beyond your bounds or in unmodeled layers like
  OS signals or network partitions.
- **Drift detection is a co-change review trigger, not semantic proof.**
  Updating a `.tla` file in the same pull request as covered source code clears
  the drift gate (assuming the diff is not whitespace-only and all anchors
  resolve). A human or agent still has to inspect the diff to verify that the
  model accurately reflects the new code.
- **Property-based testing searches within your generator's domain.** If your
  strategy cannot generate an adversarial shape (for example deeply nested
  escapes or overlapping prefixes), PBT will not find bugs in that shape.
- **Empirical verification proves observed behavior in the exercised runtime.**
  An isolated `verify-<app>` pass proves real code works against its tested
  fixtures and boundaries; it does not replace concurrency modeling or fuzzing.
- **Proof-layer tiering is an explicit risk scope, not universal coverage.**
  Intentionally skipping `tla` or `pbt` on a stateless site or small script
  avoids ceremony while the repo stays simple; record intentional skips in
  `AGENTS.md` and upgrade tiers as soon as concurrency, persistence, or
  untrusted parsing is introduced.
- **POSIX-only runner.** `tools/tla/` targets macOS and Linux POSIX shells and
  filesystem semantics. Native Windows paths and shells are not supported.
