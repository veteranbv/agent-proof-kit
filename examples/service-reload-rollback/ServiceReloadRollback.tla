---- MODULE ServiceReloadRollback ----
\* @covers: examples/service-reload-rollback/reloader.mjs
\* Models live configuration reload, concurrent stop requests, and rollback preservation.
\* Source: examples/service-reload-rollback/reloader.mjs:8-95

CONSTANTS
    Configs,
    InitialConfig,
    None

VARIABLES
    activeConfig,     \* currently serving configuration
    candidateConfig,  \* staged configuration awaiting activation
    rollbackTarget,   \* saved known-good configuration for rollback
    phase,            \* "steady", "reloading", "candidate_active", "rolling_back", "stopped"
    stopRequested,    \* TRUE once a stop signal has arrived
    reloadSucceeded   \* TRUE after the latest reload was confirmed

vars == <<activeConfig, candidateConfig, rollbackTarget, phase, stopRequested, reloadSucceeded>>

TypeOK ==
    /\ activeConfig \in Configs \cup {None}
    /\ candidateConfig \in Configs \cup {None}
    /\ rollbackTarget \in Configs \cup {None}
    /\ phase \in {"steady", "reloading", "candidate_active", "rolling_back", "stopped"}
    /\ stopRequested \in BOOLEAN
    /\ reloadSucceeded \in BOOLEAN

\* examples/service-reload-rollback/reloader.mjs:9-19: initial steady state
Init ==
    /\ activeConfig = InitialConfig
    /\ candidateConfig = None
    /\ rollbackTarget = None
    /\ phase = "steady"
    /\ stopRequested = FALSE
    /\ reloadSucceeded = FALSE

\* examples/service-reload-rollback/reloader.mjs:21-38: save activeConfig into rollbackTarget and stage candidate
StartReload(cfg) ==
    /\ phase = "steady"
    /\ ~stopRequested
    /\ cfg \in Configs
    /\ cfg /= activeConfig
    /\ rollbackTarget' = activeConfig
    /\ candidateConfig' = cfg
    /\ phase' = "reloading"
    /\ reloadSucceeded' = FALSE
    /\ UNCHANGED <<activeConfig, stopRequested>>

\* examples/service-reload-rollback/reloader.mjs:40-48: swap activeConfig while preserving rollbackTarget
ActivateCandidate ==
    /\ phase = "reloading"
    /\ candidateConfig /= None
    /\ activeConfig' = candidateConfig
    /\ candidateConfig' = None
    /\ phase' = "candidate_active"
    /\ UNCHANGED <<rollbackTarget, stopRequested, reloadSucceeded>>

\* examples/service-reload-rollback/reloader.mjs:50-55: record stop signal before service stops
RequestStop ==
    /\ phase /= "stopped"
    /\ ~stopRequested
    /\ stopRequested' = TRUE
    /\ UNCHANGED <<activeConfig, candidateConfig, rollbackTarget, phase, reloadSucceeded>>

\* examples/service-reload-rollback/reloader.mjs:57-64: confirm candidate and clear rollbackTarget
ConfirmReload ==
    /\ phase = "candidate_active"
    /\ rollbackTarget' = None
    /\ reloadSucceeded' = TRUE
    /\ phase' = "steady"
    /\ UNCHANGED <<activeConfig, candidateConfig, stopRequested>>

\* examples/service-reload-rollback/reloader.mjs:66-72: candidate health check fails, begin rollback
FailReload ==
    /\ phase = "candidate_active"
    /\ reloadSucceeded' = FALSE
    /\ phase' = "rolling_back"
    /\ UNCHANGED <<activeConfig, candidateConfig, rollbackTarget, stopRequested>>

\* examples/service-reload-rollback/reloader.mjs:74-84: restore activeConfig from rollbackTarget
Rollback ==
    /\ phase = "rolling_back"
    /\ activeConfig' = rollbackTarget
    /\ rollbackTarget' = None
    /\ phase' = "steady"
    /\ UNCHANGED <<candidateConfig, stopRequested, reloadSucceeded>>

\* examples/service-reload-rollback/reloader.mjs:86-94: complete stop once back in steady phase
FinishStop ==
    /\ phase = "steady"
    /\ stopRequested
    /\ phase' = "stopped"
    /\ UNCHANGED <<activeConfig, candidateConfig, rollbackTarget, stopRequested, reloadSucceeded>>

\* Terminal stuttering step once stopped
Stopped ==
    /\ phase = "stopped"
    /\ UNCHANGED vars

Next ==
    \/ \E cfg \in Configs : StartReload(cfg)
    \/ ActivateCandidate
    \/ RequestStop
    \/ ConfirmReload
    \/ FailReload
    \/ Rollback
    \/ FinishStop
    \/ Stopped

Spec == Init /\ [][Next]_vars

\* The service must never serve the sentinel None configuration.
ActiveConfigNeverNone ==
    activeConfig /= None

\* While a candidate is unconfirmed or rolling back, the known-good rollback target must remain saved.
KnownGoodRollbackPreserved ==
    (phase \in {"candidate_active", "rolling_back"}) => (rollbackTarget /= None)

====
