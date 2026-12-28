---
name: create-verification-skill
description: >-
  Generate a project-local empirical verification skill and user-POV feature
  map under .agents/skills/verify-<app>/ that launches, health-checks, drives,
  captures proof artifacts from, and cleans up an app, CLI, API, or service in
  isolation. Use when asked to create a runtime verification skill, build a
  feature map, or give agents a scripted way to verify a project like a real
  user.
---

# Create a Verification Skill

Formal verification checks a model; empirical verification runs the real code
like a user and captures proof artifacts (terminal transcripts, response
bodies, screenshots, exit codes, persisted state). Both work together. This
skill generates a project-local empirical verification skill at
`.agents/skills/verify-<app>/` written for a cold agent reading it mid-task.

Adapted from `cursor/plugins/pstack/skills/create-verification-skill` (MIT
License; see [LICENSE](LICENSE)).

## 1. Interview the Repo, Not the User

Answer from the repository; ask the user only what you cannot observe:
- **Surface**: CLI/TUI, web UI, HTTP/MCP API, daemon, desktop app, or library.
- **Run**: exact documented local start command, required ports, env vars
  (never print or copy real secrets), seed data, and auth.
- **Drive**: reuse existing harnesses first (Playwright, pytest/unittest CLI
  probes, curl-able endpoints, expect/PTY helpers). Prefer stable handles
  (flags, route paths, ARIA labels, data attributes) over brittle positions.
- **Observe**: what proof artifacts can be captured and checked (files written,
  DB rows, HTTP bodies, logs, exit codes, screenshots).
- **Isolate**: can a throwaway instance run alongside any live instance (temp
  `HOME`, temp data dir, ephemeral port)? Never drive production services or
  real user state unless the user explicitly asks; if isolation is impossible,
  say so and restrict the skill to read-only checks.

If the checkout does not build or start as-is, fix or report that first.

## 2. Generate the Skill

Write `.agents/skills/verify-<app>/SKILL.md` with YAML frontmatter (`name:
verify-<app>` and a concise `description` naming the app, surface, and trigger)
containing these sections with zero placeholders:

- **Launch**: exact command to reach a *usable* state from an empty data dir
  (including migrations/seed data) plus the readiness check (not just an open
  port) and teardown. For short-lived CLIs, document build/install once plus an
  isolated invocation per drive.
- **Doctor**: one fast read-only check answering "is this instance worth
  driving?" (process up, right version, port owned by us, auth valid, pointing
  at temp/isolated storage rather than production).
- **Drive**: exact harness commands/selectors from this repo.
- **Evidence**: where proof artifacts go and what passes. Exercise the real
  user path, capture action plus resulting state, verify side effects alongside
  visible output, and mock only across real external boundaries. When using a
  `--dry-run` or test mode, observe what it *actually* skips (files, network,
  git refs) rather than trusting the flag name.
- **Cleanup**: tear down only instances and temp state created by this run
  (kill only PIDs/process groups you started, never by process name). Cleanup
  must never delete captured evidence artifacts.
- **Helpers**: any helper script is executable (`chmod +x`), bounded with
  explicit timeouts, and documented with its exact invocation in `SKILL.md`.
  When authoring a Python verification harness, start from the stdlib-only
  `templates/verify/verify_harness.py` template (see `templates/verify/README.md`),
  which codifies six fail-closed invariants:
  1. Immutable `--evidence-dir` (reject non-empty or non-directory paths with
     exit `2` before creating scratch state; write logs and `summary.json`
     exclusively via `open(..., "x")`).
  2. Fail-closed scratch cleanup (never pass `ignore_errors=True` to `rmtree`;
     record `cleanup_error` and require `scratch_cleaned` in `summary["ok"]`).
  3. Optimize-safe probe assertions (`require(cond, msg)` raising
     `AssertionError` instead of bare `assert`, plus stripping `PYTHONOPTIMIZE`
     from child environments).
  4. Pre-chdir path normalization (`.expanduser().resolve()` for jars, files,
     and evidence dirs with exit `2` if an explicit jar is missing;
     `os.path.abspath` rather than `.resolve()` for Python interpreters so
     `.venv/bin/python` symlinks preserve `pyvenv.cfg`; and
     `Path(tempfile.mkdtemp(...)).resolve()` for macOS `/var -> /private/var`
     `O_NOFOLLOW` compatibility).
  5. Isolated `PATH` and external CLI blockers (preserve runtime parent dirs
     like `node` and venv `python`, prepend `exit 97` blocker shims with a log
     file, and strip sensitive credential environment variables).
  6. Bounded process-group teardown (`start_new_session=True`, `SIGTERM` then
     `SIGKILL` strictly by process group ID).

## 3. Seed the Feature Map

Create `.agents/skills/verify-<app>/features/README.md` indexing the top 3 to 5
user-facing features, plus one Markdown file per feature with four H2 sections:
- `## Sub-features`
- `## How to get to it (user POV)`
- `## Driving it with <harness>`
- `## Gotchas`

If a precondition is missing from seed data, fail the journey and record the
reason in `Gotchas`. Never weaken a journey just to make it pass.

## 4. Prove It Before Handing Off

Run the generated skill end to end once: launch, doctor, drive one mapped
feature, capture evidence, and run cleanup. Confirm the evidence still exists
after cleanup and that no stray process or temp file remains (including after a
failed iteration). If you proved it in a stand-in (such as a local stub instead
of a remote host), list every step that remains unverified on the real target.

## 5. Offer the Maintenance Loop

Pair with `maintain-verification-skill` to keep the feature map and harness
honest as the project changes.
