---
name: verify-atomic-file-lock
description: >-
  Verify the atomic file lock example (examples/atomic-file-lock/lock.py)
  against its TLA+ specification, safety invariants, action coverage, and
  source anchors before or after changing lock acquisition or release logic.
---

# Verify Atomic File Lock

Keep `examples/atomic-file-lock/lock.py` and its TLA+ model in sync whenever
lock acquisition, contention handling, or owner-checked release changes.

## Covered Files

| Role | Repo-relative path |
| --- | --- |
| Implementation | `examples/atomic-file-lock/lock.py` (`acquire` lines `29-53`, `release` lines `55-66`) |
| TLA+ specification | `examples/atomic-file-lock/AtomicFileLock.tla` |
| TLC configuration | `examples/atomic-file-lock/AtomicFileLock.cfg` |
| Integrity lockfile | `tla.lock.json` |

This in-repo spec relies on Git history rather than a hardcoded commit SHA
header so GitHub squash-merge does not break `main` after merge. Drift is
tracked against the last commit touching
`examples/atomic-file-lock/AtomicFileLock.tla` on `main` and against
`--pr-base` on pull requests.

## Promise and Harm

- **Promise**: Under `MutualExclusion` and `LockConsistency`, at most one
  worker enters the critical section at a time (`Cardinality({w \in Workers : pc[w] = "inside"}) <= 1`),
  and `lockHeld` is `TRUE` if and only if some worker currently holds the lock.
- **Harm if broken**: Splitting existence check and file creation allows two
  workers to observe a free lock, overwrite the lock file, and run inside the
  protected critical section simultaneously.

## Modeled Actions, Bounds, and Exclusions

- **Actions**: `AcquireSuccess(w)` (`examples/atomic-file-lock/lock.py:38-53`),
  `AcquireBusy(w)` (`examples/atomic-file-lock/lock.py:43-47`), `Release(w)`
  (`examples/atomic-file-lock/lock.py:55-66`), and terminal stutter `AllDone`.
- **Bounds**: `Workers = {"w1", "w2"}` in `AtomicFileLock.cfg`, checking
  `TypeOK`, `MutualExclusion`, and `LockConsistency`.
- **Exclusions**: Assumes local POSIX atomic `os.O_CREAT | os.O_EXCL`
  semantics. Leaves out crashed owners leaving stale lock files on disk,
  stale-lock reclamation, NFS advisory locking quirks, and external deletion of
  the lock file.

## Commands

Run the full repository verification gate (TLC with coverage, strict drift
checks, and `tla.lock.json` integrity):

```sh
python3 -I tools/tla/kit.py verify --format text
```

Run the atomic file lock demo (verifies the fixed model passes and tests the
split-acquisition mutation):

```sh
python3 -I tools/tla/kit.py demo --example atomic-file-lock
```

For targeted debugging of only this spec or its source anchors:

```sh
python3 -I tools/tla/run_tlc.py examples/atomic-file-lock/AtomicFileLock.tla --strict --coverage --format text
python3 -I tools/tla/check_spec_drift.py --repo . --spec examples/atomic-file-lock/AtomicFileLock.tla --strict --format text
```

If `tla2tools.jar` is not cached locally yet, fetch and verify it first with
`./bin/proof-kit doctor --fetch` (or `python3 -I tools/tla/kit.py doctor --fetch`).

## Reading Results

- **Exit `0`**: `TypeOK`, `MutualExclusion`, and `LockConsistency` hold, no
  deadlock occurred, every modeled action fired (`dead_actions` is empty),
  repo-relative source anchors resolve, and `tla.lock.json` matches.
- **Exit `2`**: Verification or drift finding.
  - If TLC reports a violation or deadlock, replay each counterexample step
    against `examples/atomic-file-lock/lock.py`. If every step is reachable in
    the code, treat it as a real code bug rather than weakening an invariant.
    If a step is blocked by a real guard omitted from the model, fix the model
    and rerun.
  - If TLC reports `dead_actions`, inspect why the guarded action never fired;
    an over-tight guard can mask broken interleavings.
  - If drift checking flags stale covered code or broken anchors, read the
    diff in `examples/atomic-file-lock/lock.py`, update
    `examples/atomic-file-lock/AtomicFileLock.tla` from the code, and keep
    every inline anchor repo-relative
    (`\* examples/atomic-file-lock/lock.py:38-53`).
- **Exit `1`**: Runtime, syntax, config, timeout, or unverified `tla2tools.jar`
  error. Fix the environment or syntax issue and rerun.

To visualize the reachable graph or inspect violated transitions, run the
`statechart` skill against `examples/atomic-file-lock/AtomicFileLock.tla`.

## Updating the Lockfile

Whenever you intentionally add, rename, or remove a `Next` action or
`INVARIANT` in `examples/atomic-file-lock/AtomicFileLock.tla` or `.cfg`, update
`tla.lock.json` and re-verify:

```sh
python3 -I tools/tla/kit.py lock
python3 -I tools/tla/kit.py verify --format text
```
