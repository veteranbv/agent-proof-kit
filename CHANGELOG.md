# Changelog

All notable changes to `agent-proof-kit` (formerly `tla-agent-kit`) are documented in this file.

## [0.3.0] - 2026-12-30

### Added

- `skills/hardening-blitz/SKILL.md`: six-phase multi-role hardening workflow covering provider headroom pre-flight, read-only Hunter discovery, Independent Confirmer triage, isolated Fixer worktrees with four-layer proof and mutant kill, exact-SHA merge gates, bounded live deploy waves, and the Proof-Layer Tiering Rubric.
- `templates/verify/verify_harness.py` and `templates/verify/README.md`: portable stdlib-only empirical verification harness enforcing immutable evidence directories, fail-closed scratch cleanup, optimize-safe assertions, pre-chdir path normalization, isolated `PATH` with external CLI shims, and process-group teardown.
- `templates/guardrails/worktree_preflight.py` and `templates/guardrails/check_rollout_watermark.py`: portable pre-flight checks for concurrent worktree, free disk, and swap thresholds plus first-parent merged-vs-deployed rollout watermark tracking.
- Trusted exact-version `review-gate-trusted.yml` and `review-gate-retrigger.yml` workflows and weekly rotating-seed redactor PBT exploration (`pbt-explore.yml`).
- Documentation in `docs/adopting.md` and `docs/semantics.md` for proof-layer tiering, rollout watermarks, `@covers:` helper separation, and template fail-closed contracts.

### Fixed

- `templates/guardrails/check_rollout_watermark.py` now counts every matching pending commit regardless of `--limit`, so high commit counts cannot hide behind a low display limit.

## [0.2.3] - 2026-12-25

### Fixed

- `check_spec_drift.py` stops with an error in a shallow clone that hides when a spec last changed. Git shows every file as added in the oldest commit of such a clone, so a stale spec was reported as `in_sync`. That is what `actions/checkout` gives you unless you set `fetch-depth: 0`. The bundled `tla.yml` sets it.
- `check_spec_drift.py` rejects `@sync-commit: HEAD` or a branch name. Both move along with the code, so the check could never fail. A commit hash or a tag still works.
- `check_spec_drift.py` reads block comments. A path, a `file:line` anchor or an `@covers:` line inside `(* ... *)` was ignored without a message.
- `check_spec_drift.py` reads `@covers: app.py (the lock)` and `@covers: app.py, lock.py`. A line with more than one word was ignored, unless a path in it had a folder. Each path in the list has to exist now, so a typo is reported too.
- `check_spec_drift.py --format text` names each broken reference and prints the reason for an error. It showed only a count.
- `check_spec_drift.py` counts a merge commit as one change, like a squash. A pull request that changed the spec and then only the code, as a review fix does, passed and then failed on `main` after "Create a merge commit". "Rebase and merge" can still do that; `docs/adopting.md` says how to avoid it.
- A missing or outdated `tla2tools.jar` error says how to download the pinned one. The skills `state-machine-audit` and `statechart` name `--fetch-jar` too. With only the skills installed, nothing pointed to it, and the audit went on without TLC.
- An error in a spec is reported with TLC's reason and the place, such as ``Semantic error at line 7, col 8 to line 7, col 10 of module Queue: Unknown operator: `Bar'.`` The summary stopped at the first line of TLC's message, so `verify` printed only `Semantic errors:` or `***Parse Error***`.
- `run_tlc.py` exits `1` with status `error` when TLC cannot evaluate an expression in the spec, such as `x + "a"`. If that happened after the first state, it was reported as a violated rule with exit code `2`. A failed `Assert` is still a violation.
- `run_tlc.py` gives each TLC run its own Java temp folder. TLC 1.7.4 unpacks `Naturals.tla` and the other standard modules into the shared one, so two checks at the same time could read half-written files and report a syntax error in a correct spec.
- `kit.py verify` and `kit.py lock` accept `--timeout` up to 600 seconds. A model that needs more than 60 seconds could not be verified or locked at all.
- The pinned checksum of TLC 1.8.0 matches the build that upstream published on 2026-12-24.
- `check_spec_drift.py --pr-base` ignores an external diff tool such as `difftastic`, set in `diff.external` or `GIT_EXTERNAL_DIFF`. With one, an edit that changed only spaces in the spec counted as an update, so a stale spec passed. CI was not affected.
- `check_spec_drift.py` works with `log.showSignature` turned on and a signed commit. It read the signature line as a commit and stopped with an error.
- `kit.py demo` works with `FORCE_COLOR=1` on Python 3.14 and later. The colors hid the failed test, so the demo reported that the mutation was not caught.
- `verify` and `drift` accept a repository that tracks a file name that is not UTF-8. They stopped with a traceback, and so they did without Git.
- `check_spec_drift.py` gives Git's own reason when it cannot use the repository, such as `dubious ownership` in a container. It said `Not a git repository` for that and for a subfolder.
- `check_spec_drift.py --format text` names the file that changed after the spec and the commits, the files an ambiguous anchor could mean, and what a spec without an anchor needs.
- `init --force` without `--with` and `--host` refreshes the layers and skill folders a repository has. It added all four layers and `.agents/` and `.claude/`, left an old `.cursor/skills` in place, and brought back skills and a workflow left out with `--no-skills` and `--no-workflow`.
- `init` refuses the `tla` layer in a subfolder of a Git repository. GitHub does not run a workflow there, and `verify` could never pass.
- `init` says to run `git init` when the target is not a Git repository.
- The quick start clones the full history. `kit.py verify` stops with an error in a clone made with `--depth 1`.

## [0.2.2] - 2026-12-24

### Fixed

- `doctor` reports Java and `tla2tools.jar` apart. A failed download or a missing jar was shown as a Java failure, and without Java a cached jar was shown as not found. `doctor --json` has a new `java` object.
- `init` keeps an `AGENTS.md` that links to another file in the repository, such as `CLAUDE.md`, and writes to that file. It used to replace the link with a copy. A link that leaves the repository is an error.
- `init` keeps Windows line endings and the permissions of `AGENTS.md`. `AGENTS.md`, `.vendor-manifest.json` and `tla.lock.json` were readable only by their owner after each write.
- `init` and `install-skills` check for a file or a broken link in place of a directory before they write anything. They used to stop halfway with a traceback, as `init` did on an `AGENTS.md` that is not UTF-8.
- `statechart.py` no longer writes a chart that Mermaid cannot parse. A label with `::`, or one that ended in a colon because the last variable was an empty string, broke the whole diagram. A label with `direction LR` made Mermaid drop the arrow.
- `statechart.py` shows an empty string as `''` instead of a blank label, and a function such as `(w1 :> "no" @@ w2 :> "yes")` as `(w1 = 'no', w2 = 'yes')`. If you commit charts with such labels, generate them again.
- `statechart.py` stops with an error if `--vars` or `vars` in the view names a variable the spec does not have. It used to draw a single state called `?` and report a pass.

## [0.2.1] - 2026-12-24

### Changed

- The default TLC is now 1.7.4. Upstream rebuilds the 1.8.0 jar in place, and the build of 2026-12-24 broke `doctor --fetch`, the TLA+ demos and the vendored `tla.yml` in 0.2.0 with a SHA-256 mismatch. The 1.7.4 jar has not changed since August 2024. 1.8.0 stays available with `--tla-version 1.8.0`, and its checksum will go stale again. TLC 1.7.4 does not know `ALIAS` or `POSTCONDITION`, so a `.cfg` that uses them needs 1.8.0.
- TLC 1.7.4 leaves arguments out of action names, for example `CreateLock` where 1.8.0 prints `CreateLock("w2")`. Statechart views accept both forms, so existing `view.json` files keep working.

### Added

- `run_tlc.py` rejects a `.cfg` with an unclosed comment, or with `;`, `?`, a backtick, a stray quote, a control character or a non-ASCII character outside comments and strings. It also rejects a string that holds a backtick, a line break or an escape other than `\n`, `\t`, `\r`, `\f`, `\\` and `\"`. TLC 1.7.4 stops reading there without an error and ignores every later setting, so a dropped `INVARIANT` looked like a pass. TLC 1.8.0 rejects these files itself, except that it can read a backtick in a string.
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
