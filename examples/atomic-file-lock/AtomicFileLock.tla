---- MODULE AtomicFileLock ----
\* @covers: examples/atomic-file-lock/lock.py
\* Models exclusive file-lock acquisition across concurrent workers.
\* Source: examples/atomic-file-lock/lock.py:11-66
EXTENDS FiniteSets, Naturals

CONSTANTS Workers

VARIABLES
    pc,       \* per-worker lifecycle: "idle", "inside", or "done"
    lockHeld  \* TRUE when the lock file exists on disk

vars == <<pc, lockHeld>>

TypeOK ==
    /\ pc \in [Workers -> {"idle", "inside", "done"}]
    /\ lockHeld \in BOOLEAN

Init ==
    /\ pc = [w \in Workers |-> "idle"]
    /\ lockHeld = FALSE

\* examples/atomic-file-lock/lock.py:38-53: atomic O_CREAT | O_EXCL creation succeeds
AcquireSuccess(w) ==
    /\ pc[w] = "idle"
    /\ ~lockHeld
    /\ lockHeld' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "inside"]

\* examples/atomic-file-lock/lock.py:43-47: existing lock file raises FileExistsError and returns False
AcquireBusy(w) ==
    /\ pc[w] = "idle"
    /\ lockHeld
    /\ pc' = [pc EXCEPT ![w] = "done"]
    /\ UNCHANGED lockHeld

\* examples/atomic-file-lock/lock.py:55-66: owning worker verifies owner and unlinks the lock file
Release(w) ==
    /\ pc[w] = "inside"
    /\ lockHeld' = FALSE
    /\ pc' = [pc EXCEPT ![w] = "done"]

\* Terminal stuttering step once every worker has finished its attempt
AllDone ==
    /\ \A w \in Workers : pc[w] = "done"
    /\ UNCHANGED vars

Next ==
    \/ \E w \in Workers : AcquireSuccess(w)
    \/ \E w \in Workers : AcquireBusy(w)
    \/ \E w \in Workers : Release(w)
    \/ AllDone

Spec == Init /\ [][Next]_vars

\* At most one worker may hold the critical section at a time.
MutualExclusion ==
    Cardinality({w \in Workers : pc[w] = "inside"}) <= 1

\* The lock file exists if and only if some worker currently owns the critical section.
LockConsistency ==
    lockHeld <=> (\E w \in Workers : pc[w] = "inside")

====
