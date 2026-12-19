# Atomic File Lock (Python)

This example models a classic check-then-create race condition in an advisory
file lock (`examples/atomic-file-lock/lock.py`) and proves why collapsing the
existence check and file creation into a single kernel operation restores
mutual exclusion.

## 1. Defect

A common lock-file mistake splits acquisition into two separate filesystem
operations:

1. Check whether the lock file exists (`self.path.exists()`).
2. Create and write the lock file (`self.path.write_text(...)`).

When two workers run concurrently, both can observe that the file does not
exist before either creates it. Both then write the file, both return `True`,
and both enter the critical section at the same time.

## 2. TLA+ Actions

`AtomicFileLock.tla` models two workers (`Workers = {"w1", "w2"}`) with state
variables `pc` (each worker's phase) and `lockHeld` (whether the lock file
exists).

In the fixed model, four actions cover the full lifecycle with zero dead
actions:

- `AcquireSuccess(w)`: atomically checks `~lockHeld`, sets `lockHeld' = TRUE`,
  and transitions `pc[w]` from `"idle"` to `"inside"` (`lock.py:38-53`).
- `AcquireBusy(w)`: observes `lockHeld` and transitions `pc[w]` from `"idle"`
  to `"done"` (`lock.py:43-47`).
- `Release(w)`: clears `lockHeld` and transitions `pc[w]` from `"inside"` to
  `"done"` (`lock.py:55-66`).
- `AllDone`: terminal stuttering step once every worker reaches `"done"`.

The `split-acquisition` mutation in `mutations.json` replaces
`AcquireSuccess(w)` with two separate steps (`CheckFree(w)` and
`CreateLock(w)`), adding a `"checked"` intermediate phase that mirrors the
check-then-create race.

## 3. Invariants

`AtomicFileLock.cfg` checks three invariants on every reachable state:

- `TypeOK`: `pc` maps every worker to a valid phase and `lockHeld` is boolean.
- `MutualExclusion`: `Cardinality({w \in Workers : pc[w] = "inside"}) <= 1`.
- `LockConsistency`: `lockHeld <=> (\E w \in Workers : pc[w] = "inside")`.

## 4. Counterexample Snippet

When the `split-acquisition` mutation is applied, TLC finds a 5-state
counterexample that violates `MutualExclusion`:

```text
Error: Invariant MutualExclusion is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\ lockHeld = FALSE
/\ pc = [w1 |-> "idle", w2 |-> "idle"]
State 2: <CheckFree("w1")>
/\ lockHeld = FALSE
/\ pc = [w1 |-> "checked", w2 |-> "idle"]
State 3: <CheckFree("w2")>
/\ lockHeld = FALSE
/\ pc = [w1 |-> "checked", w2 |-> "checked"]
State 4: <CreateLock("w1")>
/\ lockHeld = TRUE
/\ pc = [w1 |-> "inside", w2 |-> "checked"]
State 5: <CreateLock("w2")>
/\ lockHeld = TRUE
/\ pc = [w1 |-> "inside", w2 |-> "inside"]
```

## 5. Statechart Reference

`view.json` projects `(pc, lockHeld)` onto symmetric operator-facing labels
and hides the terminal `AllDone` stutter step. Generate the full chart and
plain-English report with:

```bash
python3 -I tools/tla/statechart.py examples/atomic-file-lock/AtomicFileLock.tla \
  --view examples/atomic-file-lock/view.json \
  --out /tmp/atomic-file-lock-chart
```

Projected graph of the fixed model (8 distinct states, depth 4):

```mermaid
---
title: "Atomic file lock lifecycle"
---
stateDiagram-v2
    S1 : All done (lock free)
    S2 : Both idle (lock free)
    S3 : One done, one idle (lock free)
    S4 : One inside, one done (lock held)
    S5 : One inside, one idle (lock held)
    [*] --> S2
    S2 --> S5 : acquire lock
    S3 --> S4 : acquire lock
    S4 --> S1 : release lock
    S5 --> S3 : release lock
    S5 --> S4 : observe busy
```

## 6. Deterministic Reproduction

`test_lock.py` reproduces the interleaving without `time.sleep` flakiness.
`AtomicFileLock` accepts an optional `on_before_create` hook that runs right
at the acquisition boundary. `test_concurrent_acquire_enforces_mutual_exclusion`
passes a `threading.Barrier(2, timeout=5.0)` into that hook so both worker
threads synchronize right before file creation:

- Under the mutated check-then-create code, both threads pass `path.exists()`,
  meet at the barrier, write the file, and return `True`. The assertion
  `len(winners) == 1` fails deterministically on every run.
- Under the fixed code, both threads meet at the barrier and enter
  `os.open(..., os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)` together. Only
  one wins.

## 7. Fix

Replace the two-step check-then-create sequence with a single exclusive
creation call:

```python
fd = os.open(
    self.path,
    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
    0o600,
)
```

If the file already exists, the kernel rejects the call with `FileExistsError`
(`EEXIST`) and `acquire()` returns `False`.

## 8. Verification Commands

Run the end-to-end mutation demo (checks fixed TLC, fixed unit tests, mutated
TLC violation, and mutated unit-test failure):

```bash
python3 -I tools/tla/kit.py demo --example atomic-file-lock
```

Run standalone checks:

```bash
python3 -m unittest discover -s examples/atomic-file-lock -p "test_*.py" -v
python3 -I tools/tla/kit.py verify --format text
```

## 9. Limits and Scope Exclusions

This model proves mutual exclusion only under its stated assumptions. The
following concerns remain outside the model and require separate operational
controls:

- Stale lock recovery if the owning process crashes before calling `release()`.
- Non-atomic `O_EXCL` semantics on legacy network filesystems such as NFSv2
  or misconfigured distributed mounts.
- Advisory cooperation: any process that ignores the lock file can still touch
  the protected resource.
- Filesystem error paths such as out-of-space, read-only mounts, or directory
  permission changes between runs.
