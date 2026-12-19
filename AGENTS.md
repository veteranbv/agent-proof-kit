# Agents Guide

Instructions for coding agents working in `tla-agent-kit`.

## Source of Truth Rules

- Edit Python verification code under `tools/tla/` only. Never edit files inside `skills/*/scripts/` by hand. After changing `tools/tla/`, run `python3 -I tools/tla/kit.py sync-skills` to refresh bundled skill copies.
- Keep `.github/workflows/tla.yml` byte-identical to `templates/workflows/tla.yml`. Edit both together whenever the workflow changes.
- Run `python3 -I tools/tla/kit.py lock` whenever you intentionally add, rename, or remove TLA+ models, `Next` actions, `INVARIANTS`, or `helper_modules`, then commit the updated `tla.lock.json`.
- Omit `@sync-commit:` in in-repo `.tla` files so GitHub squash-merge does not break `main` after merge. Use repo-relative `file:line` anchors (for example `\* examples/atomic-file-lock/lock.py:42`), never bare basenames.
- Keep every relative link inside `skills/<name>/` self-contained within `skills/<name>/` (no `../` links across skill folders).

## Required Checks Before Finishing

Run all four checks from the repository root before opening or updating a pull request:

```sh
python3 -I tools/tla/kit.py verify
python3 -I tools/tla/kit.py demo --example all
python3 -m unittest discover -s tests
ruff check .
```

If `tla2tools.jar` is not yet cached locally, run `./bin/tla-kit doctor --fetch` first.

## Repository Layout

- `bin/tla-kit`: CLI wrapper around `python3 -I tools/tla/kit.py`.
- `tools/tla/`: Single source of truth for `kit.py`, `run_tlc.py`, `check_spec_drift.py`, `statechart.py`, and `tla2tools.lock.json`.
- `skills/`: Four self-contained agent skills (`state-machine-audit`, `statechart`, `create-formal-verification-skill`, `maintain-formal-verification-skill`).
- `.agents/skills/verify-atomic-file-lock/`: Dogfooded repo-local verify skill for `examples/atomic-file-lock/`.
- `examples/`: Runnable code and TLA+ spec examples, including intentionally broken variants for mutation testing.
- `templates/workflows/tla.yml`: Canonical GitHub Actions workflow copied by `kit.py init`.
- `docs/`: Adoption (`adopting.md`), fail-closed contract (`semantics.md`), and agent matrix (`agents.md`).
- `tests/`: Unit and integration test suite.

## Writing and Commits

- Keep prose plain and direct. Avoid em dashes, en dashes, and double hyphens in prose.
- Do not include AI or tool attribution lines in commit messages or pull request descriptions.
