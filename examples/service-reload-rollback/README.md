# Service Reload and Rollback (Node ESM)

This example models a live configuration reloader
(`examples/service-reload-rollback/reloader.mjs`) that handles concurrent stop
requests and failed candidate activations, proving why `rollbackTarget` must
remain intact until the reload is confirmed or rolled back.

## 1. Defect

During a live reload, a service saves the currently serving configuration in
`rollbackTarget`, stages a candidate configuration, and activates the
candidate before running post-activation health checks.

A subtle lifecycle bug clears `rollbackTarget` right inside
`activateCandidate()` instead of waiting for `confirmReload()`. Happy-path
reloads hide the defect. If the candidate fails validation (including when a
stop request arrives mid-reload), `rollback()` has no known-good configuration
to restore and either crashes or leaves `activeConfig` set to `null`.

## 2. TLA+ Actions

`ServiceReloadRollback.tla` models configuration versions `Configs = {"v1", "v2"}`,
initial active configuration `InitialConfig = "v1"`, and sentinel `None = "none"`
over six state variables (`activeConfig`, `candidateConfig`, `rollbackTarget`,
`phase`, `stopRequested`, `reloadSucceeded`).

Eight actions cover the full lifecycle with zero dead actions:

- `StartReload(cfg)`: saves `activeConfig` into `rollbackTarget`, stages
  `candidateConfig`, and moves `phase` from `"steady"` to `"reloading"`
  (`reloader.mjs:21-38`).
- `ActivateCandidate`: promotes `candidateConfig` to `activeConfig` and enters
  `"candidate_active"` while keeping `rollbackTarget` unchanged
  (`reloader.mjs:40-48`).
- `RequestStop`: sets `stopRequested = TRUE` from any non-stopped phase
  (`reloader.mjs:50-55`).
- `ConfirmReload`: clears `rollbackTarget`, records `reloadSucceeded = TRUE`,
  and returns to `"steady"` (`reloader.mjs:57-64`).
- `FailReload`: records `reloadSucceeded = FALSE` and enters `"rolling_back"`
  (`reloader.mjs:66-72`).
- `Rollback`: restores `activeConfig = rollbackTarget`, clears
  `rollbackTarget`, and returns to `"steady"` (`reloader.mjs:74-84`).
- `FinishStop`: enters `"stopped"` once `"steady"` and `stopRequested = TRUE`
  (`reloader.mjs:86-94`).
- `Stopped`: terminal stuttering step once stopped.

The `clear-rollback-early` mutation in `mutations.json` sets
`rollbackTarget' = None` inside `ActivateCandidate` and inserts
`this.rollbackTarget = null;` into `activateCandidate()`.

## 3. Invariants

`ServiceReloadRollback.cfg` checks three safety invariants across every
reachable state:

- `TypeOK`: all six variables stay within their typed domains.
- `ActiveConfigNeverNone`: `activeConfig /= None`.
- `KnownGoodRollbackPreserved`:
  `(phase \in {"candidate_active", "rolling_back"}) => (rollbackTarget /= None)`.

## 4. Counterexample Snippet

When `clear-rollback-early` is applied, TLC immediately finds a 3-state
counterexample that violates `KnownGoodRollbackPreserved`:

```text
Error: Invariant KnownGoodRollbackPreserved is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\ reloadSucceeded = FALSE
/\ activeConfig = "v1"
/\ stopRequested = FALSE
/\ candidateConfig = "none"
/\ phase = "steady"
/\ rollbackTarget = "none"
State 2: <StartReload("v2")>
/\ reloadSucceeded = FALSE
/\ activeConfig = "v1"
/\ stopRequested = FALSE
/\ candidateConfig = "v2"
/\ phase = "reloading"
/\ rollbackTarget = "v1"
State 3: <ActivateCandidate>
/\ reloadSucceeded = FALSE
/\ activeConfig = "v2"
/\ stopRequested = FALSE
/\ candidateConfig = "none"
/\ phase = "candidate_active"
/\ rollbackTarget = "none"
```

If execution continues from State 3 through `RequestStop`, `FailReload`, and
`Rollback`, `activeConfig` becomes `"none"`, violating `ActiveConfigNeverNone`
as well.

## 5. Statechart Reference

`view.json` projects `(phase, stopRequested)` onto operator-facing labels and
hides the terminal `Stopped` stutter step. Generate the full chart and report
with:

```bash
python3 -I tools/tla/statechart.py examples/service-reload-rollback/ServiceReloadRollback.tla \
  --view examples/service-reload-rollback/view.json \
  --out /tmp/service-reload-rollback-chart
```

Projected graph of the fixed model (24 distinct states, depth 10):

```mermaid
---
title: "Service reload and rollback lifecycle"
---
stateDiagram-v2
    S1 : Candidate active (stop requested)
    S2 : Candidate active
    S3 : Reloading (stop requested)
    S4 : Reloading
    S5 : Rolling back (stop requested)
    S6 : Rolling back
    S7 : Steady (stop requested)
    S8 : Steady
    S9 : Stopped
    [*] --> S8
    S1 --> S5 : fail reload
    S1 --> S7 : confirm reload
    S2 --> S1 : request stop
    S2 --> S6 : fail reload
    S2 --> S8 : confirm reload
    S3 --> S1 : activate candidate
    S4 --> S2 : activate candidate
    S4 --> S3 : request stop
    S5 --> S7 : rollback
    S6 --> S5 : request stop
    S6 --> S8 : rollback
    S7 --> S9 : finish stop
    S8 --> S4 : start reload
    S8 --> S7 : request stop
```

## 6. Deterministic Reproduction

`reloader.test.mjs` uses Node's built-in `node:test` and `node:assert/strict`
with zero external npm packages. It tests three flows:

- Happy path reload (`startReload` -> `activateCandidate` -> `confirmReload`).
- Failed reload (`startReload` -> `activateCandidate` -> `failReload` -> `rollback`).
- Interleaved stop request (`startReload` -> `activateCandidate` ->
  `requestStop` -> `failReload` -> `rollback` -> `finishStop`).

When the `clear-rollback-early` mutation is applied, `activateCandidate()`
clears `rollbackTarget` to `null` and both the rollback-preservation
assertions and `rollback()` fail deterministically.

## 7. Fix

Preserve `this.rollbackTarget` inside `activateCandidate()` and clear it only
in `confirmReload()` (once the candidate is confirmed) or in `rollback()`
(after restoring `this.activeConfig`):

```js
activateCandidate() {
  if (this.phase !== "reloading" || this.candidateConfig === null) {
    throw new Error(`Cannot activate candidate from phase "${this.phase}"`);
  }
  this.activeConfig = this.candidateConfig;
  this.candidateConfig = null;
  this.phase = "candidate_active";
}
```

## 8. Verification Commands

Run the end-to-end mutation demo (checks fixed TLC, fixed Node tests, mutated
TLC violation, and mutated Node test failure):

```bash
python3 -I tools/tla/kit.py demo --example service-reload-rollback
```

Run standalone checks:

```bash
node --test examples/service-reload-rollback/reloader.test.mjs
python3 -I tools/tla/kit.py verify --format text
```

## 9. Limits and Scope Exclusions

This model checks only the reloader state machine transitions. The following
concerns remain outside the model:

- OS signal delivery semantics (for example `SIGHUP` or `SIGTERM` coalescing,
  masking, or delivery order).
- Filesystem durability, atomic config file renames, and `fsync` guarantees
  when reading or persisting configuration files.
- Process manager behavior such as supervisor watchdogs, restart backoff, or
  hard `SIGKILL` termination during rollback.
- In-flight request draining or multi-worker configuration synchronization.
