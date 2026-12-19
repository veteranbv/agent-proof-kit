# Changelog

All notable changes to `tla-agent-kit` are documented in this file.

## [0.1.0]

Initial public release.

### Added

- Python stdlib-only TLA+ toolchain under `tools/tla/` (`kit.py`, `run_tlc.py`, `check_spec_drift.py`, `statechart.py`, and `tla2tools.lock.json`) plus the `bin/tla-kit` wrapper entrypoint.
- Fail-closed `kit.py verify` gate combining SHA-256-verified TLC execution, complete action coverage checks, dead-action rejection, source anchor and drift validation, and `tla.lock.json` model/action/invariant integrity checks.
- Squash-merge-safe drift checking that omits `@sync-commit:` by default for in-repo specs, using the last commit touching each spec on `main` and `--pr-base` on pull requests while rejecting whitespace-only PR spec edits.
- Four self-contained agent skills under `skills/`: `state-machine-audit`, `statechart`, `create-formal-verification-skill`, and `maintain-formal-verification-skill`, each carrying its own MIT `LICENSE` and synced standalone scripts where needed.
- Dogfooded repository-local verification skill `.agents/skills/verify-atomic-file-lock/SKILL.md` covering the atomic file lock example.
- Hardened GitHub Actions workflow template (`templates/workflows/tla.yml`) mirrored byte-for-byte in `.github/workflows/tla.yml`.
- Adoption, fail-closed semantics, and multi-agent integration documentation under `docs/`.
