---
name: correct
description: >-
  Turn repeated mistakes in a repository into permanent mechanical checks.
  Group mistakes into classes (counting at 2 occurrences), enforce at the
  highest layer that works (architecture, types, lint/CI, behavior test, docs
  last), prove each check fails on a real past mistake, and maintain the
  rule-to-enforcement table. Use for /correct or after a repeated correction.
---

# Correct

When the same mistake happens twice in a repository, change the repository so
the next contributor or agent cannot make it again.

Adapted from `cursor/plugins/pstack/skills/correct` (MIT License; see
[LICENSE](LICENSE)).

Assume every contributor sees only the files it opened, copies the nearest
existing pattern, and takes the shortest path that passes checks. Design the
repository so a local change that looks right is right for the whole repo.

## 1. Find the Mistake Classes

Inspect recent commits, reverts, PR review threads, agent instruction files,
and workaround comments. Group failures into concrete classes. A class counts
once it has occurred **twice** (2 occurrences).

## 2. Enforce at the Highest Layer That Works

Work strictly top-down; drop to a lower layer only when the higher layer
cannot express the invariant:

1. **Architecture.** Give each piece of state one owner and each task one
   supported path. Hide internals so the wrong call or import fails. Replace
   hand-synced lists with one source of truth. Delete legacy patterns and dead
   code that contributors would copy.
2. **Types and schemas.** Make the invalid state unrepresentable in types,
   enums, or schema validation so bad code fails to compile or type-check.
3. **Lint or CI invariant check.** When bad code still compiles, add a lint,
   AST check, or CI test whose error message names the exact file, type, or
   helper to use instead. If legacy violations exist, ratchet so new ones fail
   immediately.
4. **Behavior test.** Add a regression or property test that asserts the
   user-visible or boundary contract. Fix or delete tests that keep passing
   when the behavior breaks or fail on harmless internal refactors.
5. **Docs or agent rules last.** Use prose only for judgment calls that cannot
   be checked mechanically. Nothing fails when prose is skipped.

## 3. Fix and Prove the Check Fails

Fix the highest-frequency classes in focused commits. For every new check:

- **Prove it fails on a real past mistake.** Run the new check against a real
  historical broken commit or a temporary 1-line mutant reproducing the
  mistake, verify it fails loud, then restore clean code and confirm it passes.
- **Run the exact same command locally and in CI.**
- **Scope any exception narrowly.** Put the exception on the offending line
  with a concrete reason, an expiry condition or date, and owner approval.

## 4. Maintain the Rule-to-Enforcement Table

Keep a concise table in the repository's `AGENTS.md` (or linked invariant doc)
pairing each standing rule with what mechanically enforces it:

| Rule | Layer | Enforced by | Failure-proof test |
| :--- | :--- | :--- | :--- |
| One-line invariant statement | Architecture / Types / Lint / CI / Test | Exact type, lint rule, CI job, or test path | Real past commit or 1-line mutant that fails loud |

- When corrected on a new mistake, fix the issue and record the rule.
- If a rule is already listed with prose only (or no enforcement) and repeats,
  treat that as a 2nd occurrence and upgrade it to a higher layer in the same
  change.
- Delete a rule from the table once architecture or types make the mistake
  impossible.

## What to Hand Back

Report each mistake class with:
- Evidence (the 2+ commits, PRs, or review threads)
- The enforcement layer chosen and why a higher layer did not work
- The command and output proving the new check fails on a real past mistake
  and passes on clean HEAD
