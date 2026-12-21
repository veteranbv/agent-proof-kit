---
name: maintain-verification-skill
description: >-
  Periodic pass that keeps a project-local empirical verification skill and its
  feature map accurate: checks index hygiene, inspects each feature against
  source in parallel, runs one live isolated verification pass, separates doc
  drift from product bugs, and keeps cleanup and evidence intact. Use when asked
  to audit or maintain a verify skill or feature map.
---

# Maintain a Verification Skill

Feature maps rot as soon as an app changes. This skill keeps a project-local
verification skill (created by `create-verification-skill` under
`.agents/skills/verify-<app>/`) honest. The unit of rigor is the feature.

Adapted from `cursor/plugins/pstack/skills/maintain-verification-skill` (MIT
License; see [LICENSE](LICENSE)).

## Outcomes

Report one outcome:
- **clean**: every feature checked in source and live; nothing worth shipping.
  No branch, no PR.
- **changed**: one PR ships proven doc, harness, or feature-map corrections.
- **blocked**: coverage could not finish or a fix could not ship safely. State
  why.

## Edit Scope

Edit only the verification skill's own directory (`SKILL.md`, `features/`, and
its own helper scripts). Never edit product code during a run, and never target
production hosts or live user data unless the user explicitly approves.

## Pass

1. **Locate the target.** Find the project-local verify skill with launch/drive
   sections and a `features/` map (usually `.agents/skills/verify-*/`). If none
   exists, stop and point to `create-verification-skill`.
2. **Index hygiene.** Compare `features/README.md` against sibling files. Fix
   missing, extra, duplicate, or dead entries.
3. **Source wave.** Inspect each feature file against current source (in
   parallel read-only subagents when supported). Return: feature summary,
   source entry points, likely drift or none (with `file:line`), and one
   concise live-verification recipe. Subagents never drive the app or edit
   files.
4. **Reconcile.** Merge overlapping recipes into minimal app states, spot-check
   cited drift, and scan recent commits for user-facing surfaces missing from
   the map (require a concrete source path).
5. **Live pass.** Required even when source looks clean. One coordinator drives
   the app following its Launch section (isolated instance per run), holding
   three invariants throughout:
   - **Doctor before driving**: run doctor before the first drive, on each
     fresh session, and after any failed drive; reset or relaunch if wedged.
   - **Evidence survives cleanup**: verify proof artifacts still exist at their
     named path after every cleanup.
   - **Leave nothing running**: kill only processes you started (never by name)
     and remove failed-iteration residue while keeping evidence.
   Mark a feature `verified-unreachable` only with the concrete prerequisite
   (auth, OS, hardware, external state) and attempted route; an omitted
   prerequisite is map drift. Re-drive any harness fix live before shipping.
6. **Triage.** Wrong user-POV wording -> doc drift (fix). Working app the
   harness cannot drive -> harness gap (fix and re-drive). Broken app behavior
   -> product bug (report, do not paper over or edit product code).
7. **Ship or stop.** For `changed`, open one PR of proven corrections after
   re-reading every edited file. Keep concise run notes (features covered,
   unreachable prerequisites, confirmed drift, outcome) in a scratch directory,
   not committed.
