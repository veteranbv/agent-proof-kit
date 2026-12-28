# Agents Guide

Instructions for coding agents working in `agent-proof-kit`.

## Source of Truth Rules

- Edit Python verification code under `tools/tla/` only. Never edit files inside `skills/*/scripts/` by hand. After changing `tools/tla/`, run `python3 -I tools/tla/kit.py sync-skills` to refresh bundled skill copies.
- Keep `.github/workflows/tla.yml` byte-identical to `templates/workflows/tla.yml`. Edit both together whenever the workflow changes.
- Run `python3 -I tools/tla/kit.py lock` whenever you intentionally add, rename, or remove TLA+ models, `Next` actions, `INVARIANTS`, other `.cfg` settings, or `helper_modules`, then commit the updated `tla.lock.json`.
- Omit `@sync-commit:` in in-repo `.tla` files so GitHub squash-merge does not break `main` after merge. Use repo-relative `file:line` anchors (for example `\* examples/atomic-file-lock/lock.py:42`), never bare basenames.
- Keep every relative link inside `skills/<name>/` self-contained within `skills/<name>/` (no `../` links across skill folders).
- Keep all workflows SHA-pinned with top-level `permissions: {}` and zero `${{ }}` expression interpolation inside `run:` blocks.

## Required Checks Before Finishing

Run all five checks from the repository root before opening or updating a pull request:

```sh
python3 -I tools/tla/kit.py verify
python3 -I tools/tla/kit.py demo --example all
python3 -m unittest discover -s tests
ruff format --check tools examples tests templates/verify templates/guardrails bin/proof-kit bin/tla-kit
ruff check tools examples tests templates/verify templates/guardrails bin/proof-kit bin/tla-kit
```

If `tla2tools.jar` is not yet cached locally, run `./bin/proof-kit doctor --fetch` first.

## Repository Layout

- `bin/proof-kit`: Primary CLI wrapper around `python3 -I tools/tla/kit.py` (`bin/tla-kit` is retained as a backwards-compatible alias).
- `tools/tla/`: Single source of truth for `kit.py`, `run_tlc.py`, `check_spec_drift.py`, `statechart.py`, and `tla2tools.lock.json`.
- `skills/`: Ten self-contained agent skills grouped across four layers:
  - `tla`: `state-machine-audit`, `statechart`, `create-formal-verification-skill`, `maintain-formal-verification-skill`
  - `pbt`: `property-based-testing`
  - `verify`: `create-verification-skill`, `maintain-verification-skill`
  - `guardrails`: `correct`, `blast-radius`, `hardening-blitz`
- `.agents/skills/verify-atomic-file-lock/`: Dogfooded repo-local verify skill for `examples/atomic-file-lock/`.
- `examples/`: Runnable TLA+ and deterministic PBT examples (`atomic-file-lock`, `service-reload-rollback`, `redactor-pbt`), each with intentionally broken variants for mutation testing.
- `templates/`: Starter templates for GitHub Actions workflows (`tla.yml`, `property-explore.yml`), PBT suites (`python-hypothesis`, `js-fast-check`, `go-fuzz`), empirical verification (`feature-map.template.md`, `verify_harness.py`), and mechanical guardrails (`rule-enforcement-table.template.md`, `worktree_preflight.py`, `check_rollout_watermark.py`).
- `docs/`: Adoption (`adopting.md`), fail-closed contract (`semantics.md`), and agent matrix (`agents.md`).
- `tests/`: Unit, hygiene, and end-to-end integration test suite.

## Writing and Commits

- Keep prose plain and direct. Avoid em dashes, en dashes, and double hyphens in prose.
- Do not include AI or tool attribution lines in commit messages or pull request descriptions.
