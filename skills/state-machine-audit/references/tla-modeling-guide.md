# TLA+ Modeling Guide for Codebase Audits

Use this guide in Phase 3 to turn an extracted code state machine into a small,
high-signal TLA+ specification that catches real bugs instead of proving
tautologies.

## Core Modeling Principle

Model **what the code actually does**, not what the comments wish it did.

- If the code stores `status`, `is_retrying`, and `completed_at` as three
  separate fields, declare all three in `VARIABLES`. If you clean them into a
  single enum before modeling, you hide the exact illegal-state bugs you are
  trying to find.
- Keep the model small enough for fast finite-state exploration (typically 2 to
  3 workers, 1 to 2 items/jobs, retry bound 2). Most real protocol, race, and
  crash bugs appear in small scopes.
- Map every TLA+ action back to a real function or branch with a
  **repo-relative** `\* dir/file.ext:line` comment (for example
  `\* src/lock.py:42`, never a bare basename like `\* lock.py:42`). Bare
  basenames become ambiguous across subdirectories and fail `--strict` drift
  checks.

## Standard Module Skeleton

Include `\* @covers: <repo-relative-path>` header comments so
`check_spec_drift.py` can flag stale specs and broken anchors automatically.

**Omit `\* @sync-commit:` by default for in-repo specs.** GitHub squash-merge
rewrites commit SHAs, so a hardcoded `@sync-commit:` breaks `main` on the next
clone. When `@sync-commit:` is omitted, `check_spec_drift.py` compares covered
files against the last commit touching the `.tla` file on `main`, and against
`--pr-base` on pull requests. Only add `\* @sync-commit: <full-sha>` as an
optional header for out-of-repo specs that live outside the audited repo's git
history.

```tla
---- MODULE CheckoutLifecycle ----
\* @covers: src/checkout.py
EXTENDS Naturals

CONSTANTS Workers, MaxRetries

VARIABLES
    status,        \* {"draft", "authorizing", "paid", "failed", "cancelled"}
    charges,       \* 0..2 (count of external payment captures)
    retries,       \* 0..MaxRetries
    workerState    \* [Workers -> {"idle", "read_draft", "charging", "done"}]

vars == <<status, charges, retries, workerState>>

TypeOK ==
    /\ status \in {"draft", "authorizing", "paid", "failed", "cancelled"}
    /\ charges \in 0..2
    /\ retries \in 0..MaxRetries
    /\ workerState \in [Workers -> {"idle", "read_draft", "charging", "done"}]

Init ==
    /\ status = "draft"
    /\ charges = 0
    /\ retries = 0
    /\ workerState = [w \in Workers |-> "idle"]

\* Model check-then-act as TWO steps (read, then write) when the code has no
\* atomic lock or CAS between reading state and mutating it.
ReadDraft(w) == \* src/checkout.py:112
    /\ workerState[w] = "idle"
    /\ status = "draft"
    /\ workerState' = [workerState EXCEPT ![w] = "read_draft"]
    /\ UNCHANGED <<status, charges, retries>>

StartCharge(w) == \* src/checkout.py:124
    /\ workerState[w] = "read_draft"
    /\ workerState' = [workerState EXCEPT ![w] = "charging"]
    /\ UNCHANGED <<status, charges, retries>>

FinishCharge(w) == \* src/checkout.py:132
    /\ workerState[w] = "charging"
    /\ charges < 2
    /\ charges' = charges + 1
    /\ status' = "paid"
    /\ workerState' = [workerState EXCEPT ![w] = "done"]
    /\ UNCHANGED retries

\* Crash after external side effect before persisting local state.
CrashAfterCharge(w) == \* src/checkout.py:128-134
    /\ workerState[w] = "charging"
    /\ charges < 2
    /\ charges' = charges + 1
    /\ workerState' = [workerState EXCEPT ![w] = "idle"]
    /\ UNCHANGED <<status, retries>>

\* Intentional terminal stutter so TLC still catches genuine deadlocks elsewhere.
Terminated ==
    /\ status \in {"paid", "failed", "cancelled"}
    /\ \A w \in Workers : workerState[w] \in {"idle", "done"}
    /\ UNCHANGED vars

Next ==
    \/ (\E w \in Workers :
            \/ ReadDraft(w)
            \/ StartCharge(w)
            \/ FinishCharge(w)
            \/ CrashAfterCharge(w))
    \/ Terminated

\* Safety invariants
NoDoubleCharge == charges <= 1
PaidMatchesCharge == (status = "paid") <=> (charges = 1)
====
```

Matching `CheckoutLifecycle.cfg`:

```text
INIT Init
NEXT Next
CONSTANTS
    Workers = {w1, w2}
    MaxRetries = 2
INVARIANTS
    TypeOK
    NoDoubleCharge
    PaidMatchesCharge
```

## Six Bug Patterns to Always Model Explicitly

1. **Split read-then-write (TOCTOU)**: whenever code reads state, does work
   (HTTP call, DB query, file I/O), and writes state without an atomic CAS,
   transaction lock, or single-writer guard, split it into two TLA+ actions.
2. **Crash between side effect and state write**: if code performs an external
   effect (charge, email, delete, subprocess, remote API) and then updates
   status, add a crash transition between the two steps.
3. **Duplicate / replayed events**: webhooks, queues, retries, and user double
   clicks deliver the same event twice. Allow any external event action to fire
   again unless deduplicated by a persisted idempotency key.
4. **Timeout and cancellation races**: model cancel/timeout firing while work
   is already in flight or right before completion commits.
5. **Process restart**: add a `Restart` action that wipes in-memory variables
   back to their defaults while keeping persisted (DB/disk) variables intact.
   This immediately exposes split-brain state between memory and disk.
6. **Signal-teardown and process-exit windows**: for CLI wrappers, daemons, and
   subprocess managers, model the boundary across `Popen`/fork, PID/PGID file
   write, `finally:` cleanup, handler restoration (`SIG_DFL` vs `SIG_IGN`),
   final output flush, and interpreter exit. A spec that stops before `finally:`
   restores `SIG_DFL` will miss fatal `SIGTERM` kills right before exit.

## State-Space Budget and Mutation Check

- Start with minimal bounds (2 workers, 1 to 2 items, retry bound 1 to 2). Keep
  distinct states under `2000` when you also want a full compiled statechart, and
  prefer total run times of a few seconds so CI and local checks stay cheap.
- Always run with `--coverage` (or `--strict`) and inspect `dead_actions`. An
  action with `0` total hits usually means an overly tight guard is hiding a
  bug. Note that `distinct = 0` with `total > 0` is normal for terminal
  stuttering actions.
- **Able-to-fail check**: before trusting a passing post-fix spec, introduce one
  temporary broken variant (drop a guard or reorder two steps) in a scratch copy
  and confirm TLC rejects it with a counterexample. Discard the scratch copy.

## Safety vs Liveness Checklist

- **Safety invariants (`INVARIANTS` in `.cfg`)**:
  - `TypeOK`: every variable stays in its expected domain.
  - Mutual exclusion: two workers never both hold an active lease or mutate the
    same entity concurrently.
  - Side-effect consistency: external side effects match recorded state (no
    charged-but-cancelled, no committed-but-unlogged).
  - Illegal-combination ban: paired booleans and nullable fields stay coherent.
  - Monotonicity: terminal states (`paid`, `deleted`, `merged`) never revert.
- **Liveness and deadlock checks**:
  - Leave deadlock checking enabled by default so TLC catches non-terminal
    states with no outgoing transition.
  - Add an explicit `Terminated` stutter action for legitimate terminal states
    instead of disabling deadlock checking globally.
  - When adding temporal properties (`<>`), specify weak fairness (`WF_vars`)
    only for actions the runtime actually guarantees will run (reaper timers,
    retry schedulers), never for arbitrary user input.

## Running TLC via `run_tlc.py`

If the target repository has `tools/tla/`, run `python3 -I tools/tla/run_tlc.py`;
otherwise run the bundled `scripts/run_tlc.py` inside this skill's directory.

Check availability:

```bash
python3 -I tools/tla/run_tlc.py --check-only
```

Run a strict model check with coverage (uses a temporary metadir plus
`-cleanup`, verifies the `tla2tools.jar` SHA-256 digest, and handles TLC
versions lacking `-noGenerateSpecTE`):

```bash
python3 -I tools/tla/run_tlc.py path/to/CheckoutLifecycle.tla --strict --coverage --timeout 60
```

Key flags:
- `--strict`: fail closed on dead actions, incomplete coverage, or unverified
  setup.
- `--coverage`: collect TLC action coverage (`-coverage 1`) and reject
  incomplete or unrecognized coverage output.
- `--fail-on-dead-actions`: return exit code `2` if any action has `0` total
  hits.
- `--dump-dot /tmp/graph.dot`: export the TLC reachable state graph for
  `statechart`.
- `--fetch-jar`: download the pinned `tla2tools.jar` into the local cache if it is
  missing there, and verify it.
- `--jar-sha256 <64-hex>`: override or enforce the expected `tla2tools.jar`
  SHA-256 digest before invoking Java.

Exit codes from `run_tlc.py`:
- `0`: `pass` (model checked with zero errors) or `available` (`--check-only`)
- `2`: `violation`, `deadlock`, or `dead_actions`
- `1`: `syntax_error`, `timeout`, `unavailable`, unverified jar, or runtime error

When committing specs into a repo using `agent-proof-kit`, run
`python3 -I tools/tla/kit.py lock` to record the model, `Next` actions, and
`INVARIANTS` in `tla.lock.json`, then verify with
`python3 -I tools/tla/kit.py verify --format text`.

If TLC returns `violation`, verify every step in the counterexample corresponds
to a real reachable path in the codebase. If a step is impossible due to a real
lock, transaction, or guard that you omitted, tighten the TLA+ action guard and
rerun so you never report false positives.
