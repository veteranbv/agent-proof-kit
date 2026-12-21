---
name: blast-radius
description: >-
  Find what a change could break outside its diff before it ships, and prove
  the key safety assumption by executing real code instead of relying on prose.
  Use for /blast-radius, "blast radius of X", "what could this break", or
  reviewing a small, risky, or shared-boundary diff you do not fully trust yet.
---

# Blast Radius

Find what a change breaks somewhere else before it ships. Use this skill for
"blast radius of X", "what could this break", or reviewing a small, risky, or
shared-boundary diff before merging.

Adapted from `cursor/plugins/pstack/skills/blast-radius` (MIT License; see
[LICENSE](LICENSE)).

Listing direct callers is not the job. Grep finds those in a second. The job
is finding the breakage grep will not show you.

## Do Not Trust Your Own Writeup

A blast-radius writeup that sounds right proves nothing. It reads just as
convincingly when it is wrong. Find the one or two facts the change's safety
depends on and prove them by running real code.

### Five-Step Evidence Ladder

For each fact the change's safety depends on, push it as far down this ladder
as is cheap, and state explicitly where you stopped:

1. **You said so.** Worthless on its own.
2. **You pointed at the line.** A real `file:line` in the repo or in the
   pinned dependency's source.
3. **You walked the failure path.** You traced the bad case step by step and
   showed it cannot reach the broken state.
4. **You ran a proof script.** A small script or test that calls the real code
   and fails loud if your assumption is wrong.
5. **You reproduced it in the running app or service.**

Step 4 is usually one focused script that imports the exact pinned library or
module the project runs and exercises the boundary you are worried about. If
you cannot reach Step 4 or Step 5, label the safety assumption **unproven**
and state why.

## Steps

1. **Read the full change.** Inspect the diff, its commits, and every symbol
   it adds, edits, or removes. Note implicit behavior changes the diff does not
   spell out (defaults, ordering, exit codes, error types, teardown timing).
2. **Isolate the core safety assumption.** Most risky-looking changes are safe
   because of one or two concrete facts (for example, "this delete only runs
   after the lock is verified" or "the parser rejects duplicates before merge").
   Focus your time on proving or falsifying those facts rather than listing
   speculative maybes.
3. **Look past grep.** Inspect pinned dependency source and local patches.
   Trace lifecycles and ordering: initialization, async callbacks, retries,
   teardown, locks, and signal handlers. Follow non-symbol boundaries: JSON or
   YAML schemas, wire formats, database columns, environment variables, shared
   files, feature flags, and consumers multiple hops downstream.
4. **Separate confirmed risks from cleared paths.** For every risk, give a
   realistic likelihood, concrete impact, exact `file:line`, and how to verify
   it. List checked-and-cleared paths separately. A search returning zero
   matches is still evidence; never invent a caller or API.
5. **Execute the proof.** Run a small script or targeted test against the real
   code, paste the exact command and observed output, and delete any temporary
   scratch script afterward. If execution is blocked, mark the assumption
   **unproven**.
6. **Escalate wide or high-stakes changes to independent review.** For large
   or cross-boundary diffs where one perspective is not enough, run an
   independent second-opinion review with another model or reviewer who has not
   seen your writeup before merging.

## What to Hand Back

Keep the reply plain and direct (no filler, no invented citations, strip any
secrets or private paths before sharing):

- **What it does.** Concrete summary of the behavior change, including
  non-obvious side effects.
- **Safety assumption and proof.** State the core fact the change depends on,
  the evidence ladder step reached (1 to 5), and the executed proof command
  and output. If you did not prove it by running code, mark it **unproven**.
- **Risks.** Confirmed risks with `file:line`, failure mode, likelihood,
  impact, and proof or check command.
- **Cleared.** Paths you checked and why they are safe.
- **Before you merge.** The cheapest test or repro that guards the real risk,
  including the proof script you ran.
