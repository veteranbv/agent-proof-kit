# Changelog

All notable changes to `agent-proof-kit` (formerly `tla-agent-kit`) are documented in this file.

## [Unreleased]

### Added

- `tla.lock.json` pins the text of each `.cfg` in `cfg_text`, without comments or layout. Removing a `PROPERTY`, shrinking a constant or turning off `CHECK_DEADLOCK` now fails `verify`, and so does any other edit until you run `kit.py lock`. Older locks stay valid (`schema_version` is still 1) and print a warning. Run `kit.py lock` once after updating.

### Fixed

- An `INVARIANT` inside a nested comment, or after another section on the same line, is now read the way TLC reads it.
- `run_tlc.py` accepts the longer coverage footer that TLC prints once a run passes 300 seconds. Such a run was reported as `Incomplete or missing TLC coverage statistics block`.
- `check_spec_drift.py` covers a file named at the end of a sentence (`Models src/app.py.`) and checks an anchor whatever follows its line number (`src/app.py:12-ish`). Both were ignored without a message.
- `check_spec_drift.py` no longer reports an existing directory named in a comment as a deleted file, or an image such as `library/node:20` as a missing one.
- `check_spec_drift.py --pr-base` counts a changed space inside a string as a spec update.
- `run_tlc.py` reads coverage only from the block after TLC's completion message. A finished run without a final block used to pass on a periodic one from the middle of the run.

## [0.2.0]

Broadened from a TLA+-only starter kit into `agent-proof-kit`, a modular four-layer deterministic verification harness for coding agents.

### Added

- Primary CLI wrapper `bin/proof-kit` alongside the backwards-compatible `bin/tla-kit` alias.
- Modular `--with <layers>` flag on `init` and `install-skills` supporting `all` or any comma-separated subset of `tla,pbt,verify,guardrails`.
- Five new self-contained skills under `skills/`:
  - `property-based-testing` (Layer 2: deterministic CI PBT and fuzzing across Python Hypothesis, JS/TS fast-check, and Go `testing.F`, regression pinning, and mutant-kill proof)
  - `create-verification-skill` and `maintain-verification-skill` (Layer 3: empirical user-POV feature maps and isolated runtime proof)
  - `correct` and `blast-radius` (Layer 4: class-based mechanical guardrails and real-code blast-radius proof)
- Zero-dependency Layer 2 demo `examples/redactor-pbt/` demonstrating span-merging secret redaction, five invariants (including order invariance and differential bitmap oracle), deterministic shrinking, and `proof-kit demo --example redactor-pbt --broken` mutant-kill verification.
- Starter templates under `templates/` for Python Hypothesis, JS/TS fast-check, Go `testing.F`, hardened weekly rotating-seed CI (`templates/workflows/property-explore.yml`), empirical feature maps (`templates/verify/feature-map.template.md`), and rule-to-enforcement tables (`templates/guardrails/rule-enforcement-table.template.md`).

### Changed

- Renamed repository and managed `AGENTS.md` markers from `tla-agent-kit` to `agent-proof-kit` (`<!-- agent-proof-kit:begin -->`), with seamless automatic migration of existing `<!-- tla-agent-kit:begin -->` blocks during `init --force`.
- Updated `demo --example all` to run both TLA+ examples (`atomic-file-lock`, `service-reload-rollback`) and the PBT example (`redactor-pbt`).
- Updated `README.md`, `AGENTS.md`, `THIRD_PARTY_NOTICES.md`, `SECURITY.md`, and `docs/` for the four-layer architecture.

## [0.1.0]

Initial public release as `tla-agent-kit`.

### Added

- Python stdlib-only TLA+ toolchain under `tools/tla/` (`kit.py`, `run_tlc.py`, `check_spec_drift.py`, `statechart.py`, and `tla2tools.lock.json`) plus the `bin/tla-kit` wrapper entrypoint.
- Fail-closed `kit.py verify` gate combining SHA-256-verified TLC execution, complete action coverage checks, dead-action rejection, source anchor and drift validation, and `tla.lock.json` model/action/invariant integrity checks.
- Squash-merge-safe drift checking that omits `@sync-commit:` by default for in-repo specs, using the last commit touching each spec on `main` and `--pr-base` on pull requests while rejecting whitespace-only PR spec edits.
- Four self-contained agent skills under `skills/`: `state-machine-audit`, `statechart`, `create-formal-verification-skill`, and `maintain-formal-verification-skill`, each carrying its own MIT `LICENSE` and synced standalone scripts where needed.
- Dogfooded repository-local verification skill `.agents/skills/verify-atomic-file-lock/SKILL.md` covering the atomic file lock example.
- Hardened GitHub Actions workflow template (`templates/workflows/tla.yml`) mirrored byte-for-byte in `.github/workflows/tla.yml`.
- Adoption, fail-closed semantics, and multi-agent integration documentation under `docs/`.
