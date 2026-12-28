---
name: hardening-blitz
description: >-
  Coordinate a multi-role Hardening Blitz across one or more repositories:
  Phase 0 live provider headroom and host pre-flight with owner approval,
  read-only Hunter defect discovery, Independent Confirmer false-positive
  filtering, Orchestrator triage, isolated Fixer worktrees with 4-layer proof
  and mutant-kill checks, serialized exact-SHA merge gates with immediate
  cleanup, and bounded live deploy waves with an operational pause rule.
---

# Hardening Blitz

Run a high-signal hardening wave across one or more repositories without
burning provider quota blindly, overloading host resources with worktrees, or
merging unverified fixes.

## Core Rules

1. **Never hardcode a vendor or model preference.** Do not assume one coding
   agent vendor always hunts, confirms, or fixes. Phase 0 must inspect live
   provider usage headroom first, recommend a concrete role-to-vendor and model
   split backed by current numbers, and wait for explicit owner confirmation
   before launching workers.
2. **Confirm before branching.** Hunters are strictly read-only. Never create a
   branch or worktree for a finding until an Independent Confirmer reproduces
   or proves it against real code.
3. **Security and data loss first.** Triage puts security boundaries and
   data-loss or state-wedge bugs ahead of reliability fixes and hygiene drift.
4. **Prove every fix across four layers.** No fix leaves its worktree without
   static checks, a targeted regression test, a negative/mutant check proving
   the test fails on the bug, and the failure-mode-appropriate formal,
   property, empirical, or blast-radius proof.
5. **Enforce host and deploy budgets.** Check concurrent secondary worktrees
   (default cap `6`), free disk, and swap before launching fixers, reuse shared
   virtualenvs and package caches, and pause fixers whenever pending undeployed
   merges exceed the configured threshold (default `5`) or host health
   degrades.
6. **Serialize review and merge per repository.** Carry one exact head SHA
   through review and CI, resolve findings on that branch, merge only qualified
   heads, and remove merged worktrees immediately.

## Proof-Layer Tiering Rubric

Route each repository to the right proof depth so intentional skips are
explicit rather than accidental omissions:

| Tier | Repository profile | Required proof layers | Intentional skips |
| :--- | :--- | :--- | :--- |
| Tier 1 | Production services, multi-host ops, deploy pipelines, stateful workers, security boundaries | All 4 layers (`tla`, `pbt`, `verify`, `guardrails`) | None; every failure mode uses its matching layer |
| Tier 2 | Libraries, CLIs, and stateless APIs without concurrency or crash-recovery protocols | `pbt`, `verify`, `guardrails` (`--with pbt,verify,guardrails`) | Intentionally skips `tla` until locks, retries, or crash windows are introduced |
| Tier 3 | Static sites, docs-only repositories, or small one-off scripts | Standard CI plus lightweight smoke (`verify` if user-facing) | Intentionally skips `tla` and `pbt`; add `correct` (`guardrails`) only if a mistake class recurs twice |

Record intentional layer skips in the repository `AGENTS.md` so later audits
distinguish deliberate tiering from forgotten coverage.

## Phase 0: Pre-Flight (Mandatory Owner Approval Gate)

Run all three checks before proposing a blitz roster. Launch zero workers until
the owner confirms or adjusts the split.

1. **Inspect live provider headroom.** Check current session utilization,
   weekly or daily quota, reset windows, and available models across every
   configured provider. Never assume a static vendor assignment.
2. **Run host and worktree pre-flight.** Run a host pre-flight check (see
   `templates/guardrails/worktree_preflight.py`) across target repositories to
   verify:
   - Concurrent secondary worktrees: `existing_active + planned <= 6`
     (excluding primary checkouts and prunable entries).
   - Free disk above the configured floor.
   - Swap usage below warning and hard-stop limits (macOS `sysctl vm.swapusage`
     or Linux `/proc/meminfo`).
   - Fail-closed probe handling: treat unreadable or failing probes as a block,
     never a silent pass.
3. **Check undeployed rollout backlog.** For repositories that deploy to live
   targets, check merged-vs-deployed status (see
   `templates/guardrails/check_rollout_watermark.py`). If `pause_recommended`
   is true or evidence is `incomplete`, resolve the backlog or watermark before
   launching fixers.
4. **Present the plan and stop for approval.** Show the owner:
   - Live usage headroom and reset windows per configured provider.
   - Current host health (disk, swap) and secondary worktree count vs cap.
   - Target repositories, scope boundaries, and proof tier per repository.
   - Recommended role-to-vendor and model split derived strictly from live
     headroom (preferring a distinct provider for the Independent Confirmer
     when two or more providers have healthy headroom).

Wait for explicit owner confirmation before entering Phase 1.

## Phase 1: Hunter (Read-Only Defect Discovery)

Launch read-only Hunters scoped to disjoint subsystems or failure classes
(auth/security boundaries, locks/state/recovery, parsers/validators/redactors,
deploy/config drift). Hunters create zero branches, zero worktrees, and zero
file edits.

Discard any finding at intake unless it carries all four fields:

- **Severity and class:** `P0-security`, `P0-data-loss`, `P1-reliability`, or
  `P2-hygiene`.
- **Exact location:** concrete repo-relative `file:line` references.
- **Concrete failure path:** exact trigger, call chain, and observable bad
  outcome.
- **Minimal reproducer:** a focused command, failing test snippet, or exact
  input/state trace another agent can run directly.

## Phase 2: Independent Confirmer (False-Positive Gate)

Before creating any fix branch or worktree, hand every Hunter finding to an
Independent Confirmer in a fresh context (using a different provider from the
Hunter whenever live headroom allows).

The Confirmer must:

1. Read the cited files and callers directly rather than trusting the summary.
2. Execute the minimal reproducer or a read-only proof script against real
   code.
3. Emit a verdict for each finding:
   - `confirmed`: exact command run, observed failing output, and blast radius.
   - `rejected`: concrete `file:line` evidence explaining why the path is
     guarded, unreachable, or already handled.

Create zero branches for unconfirmed or rejected findings.

## Phase 3: Orchestrator Triage

Collect all `confirmed` findings and shape the Fixer wave:

1. **Deduplicate and group** findings sharing one root cause into one coherent
   pull request.
2. **Prioritize strictly:**
   1. Security vulnerabilities, secret exposure, and privilege or sandbox
      boundary leaks.
   2. Data loss, corruption, lock or state wedges, and silent failure paths.
   3. Availability, retry, or operational regressions.
   4. Test, lint, and documentation drift.
3. **Assign disjoint file ownership.** Give each concurrent Fixer explicit
   files, acceptance checks, and proof tier so parallel branches do not collide.
4. **Re-check wave caps before launching:**
   - Secondary worktrees (`existing_active + planned <= cap`, default `6`).
   - Pending undeployed merges within threshold (default `<= 5`).

## Phase 4: Fixer (Isolated Worktree + 4-Layer Proof + Mutant Kill)

Run each Fixer in an isolated linked Git worktree branched from the default
branch (`origin/main`). Never switch branches in the primary checkout.

### Shared Virtualenv and Cache Discipline

Do not create a fresh virtualenv or full package cache inside every linked
worktree. Reuse the primary checkout's virtualenv and package caches to avoid
disk bloat and file-watcher memory spikes. Divide parallel test workers across
concurrent worktrees instead of running unbounded parallel suites at once, and
serialize timing-sensitive tests.

### Mandatory 4-Layer Proof Check

Every Fixer must pass all four checks locally before pushing:

1. **Static and repo invariants:** linters, formatters, type checkers, and
   repository hygiene tests.
2. **Targeted regression and test suite:** a focused regression test for the
   confirmed defect plus the relevant project test suite.
3. **Mutant or pre-fix negative proof:** prove the new test fails on the
   unfixed code or a temporary 1-line mutant reverting the fix with a genuine
   assertion failure (not a syntax or import error), then restore the fix and
   confirm green.
4. **Failure-mode proof (by subsystem and tier):**
   - Locks, retries, crash windows, or protocols: update the covered TLA+ spec
     and pass strict drift, coverage, and lock checks (`tools/tla/kit.py verify`).
   - Parsers, serializers, redactors, validators, or merge logic: add a
     deterministic property-based test (`property-based-testing`) with a pinned
     regression counterexample.
   - CLIs, APIs, daemons, or UIs: run isolated empirical verification
     (`verify-*`, starter template `templates/verify/verify_harness.py`) and
     confirm evidence survives cleanup with zero leftover scratch state.
   - Shared-boundary or risky diffs: run `blast-radius` and execute the core
     safety proof script.
   - Repeated mistake classes (2+ occurrences): run `correct` to promote the
     rule to a permanent mechanical check.

## Phase 5: Serialized Exact-SHA Merge Gate and Immediate Cleanup

Serialize review and merge per repository to prevent rebase churn and duplicate
CI runs:

1. Push the branch and open a concise pull request with concrete verification
   evidence.
2. Request remote review and wait for all required CI checks and review gates
   on that exact head SHA.
3. Address every substantive finding on the same branch, re-run affected proof
   checks, reply to and resolve each review thread, push, and re-verify on the
   new head SHA. Stop and reconsider the design after three rounds with
   substantive findings.
4. Merge only a freshly qualified head SHA with green CI and review checks.
5. Immediately remove the merged linked worktree and delete the merged local
   branch after fetching `origin/main` so worktree capacity returns to the pool.

## Phase 6: Bounded Live Deploy Wave (Operational Pause Rule)

Merging to `main` is not deployment proof. Drain merged deployable changes in
bounded waves:

- **Operational pause rule:** Halt launching new Fixers whenever **either**:
  - Pending undeployed merges touching deployable paths exceed the configured
    threshold (default `5`, checked via
    `templates/guardrails/check_rollout_watermark.py`), **or**
  - Host resource pre-flight degrades (free disk below floor, swap warning or
    limit exceeded, or active secondary worktrees at cap).
- **Drain before resuming:**
  1. Fast-forward the primary checkout and clean up merged worktrees.
  2. Preview deploy changes (`--dry-run` or `--check --diff`) before applying.
  3. Run read-only health, smoke, and empirical verification probes against the
     live targets.
  4. Advance the rollout watermark JSON to the verified commit SHA only after
     live checks pass, confirm `status: in_sync`, and then resume Fixer waves.

See [LICENSE](LICENSE) for MIT licensing terms.
