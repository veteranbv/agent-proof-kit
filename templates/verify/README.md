# Empirical Verification Templates

Starter assets for Layer 3 (`verify`) project-local verification skills under
`.agents/skills/verify-<app>/`:

- [`feature-map.template.md`](feature-map.template.md): user-POV feature map
  index and per-feature skeleton.
- [`verify_harness.py`](verify_harness.py): stdlib-only Python helper and CLI
  template codifying six fail-closed verification invariants.

## Six Invariants Enforced by `verify_harness.py`

1. **Immutable `--evidence-dir`:** Rejects non-empty directories, files, or
   broken symlinks with exit code `2` before creating any scratch state. Every
   probe log and `summary.json` is written exclusively via `open(..., "x")`.
2. **Fail-closed scratch cleanup:** Removes temporary scratch state without
   `ignore_errors=True`, records `cleanup_error` on failure, and requires
   `scratch_cleaned` inside `summary["ok"]`.
3. **Optimize-safe probe assertions:** Provides `require(condition, message)`
   so probe invariants still raise `AssertionError` under `python3 -O` or
   `PYTHONOPTIMIZE=1`, and strips `PYTHONOPTIMIZE` from child environments.
4. **Pre-chdir path normalization:** Normalizes jars, files, and evidence dirs
   with `.expanduser().resolve()` (exiting `2` when an explicit `--jar` is
   missing), normalizes Python interpreters with `os.path.abspath` (never
   `.resolve()`) so `.venv/bin/python` symlinks preserve `pyvenv.cfg`, and
   resolves `tempfile.mkdtemp(...)` so macOS `/var -> /private/var` works under
   `O_NOFOLLOW`.
5. **Isolated `PATH` and external CLI blockers:** Prepends blocker shims
   (`exit 97` plus a blocker log file) ahead of preserved runtime parent
   directories (`node`, venv `python`) and standard system paths while
   stripping sensitive credential environment variables.
6. **Bounded process-group teardown:** Runs every child in its own session with
   an explicit timeout and terminates strictly by process group ID (`SIGTERM`
   then `SIGKILL`) so no stray descendants survive.

## Quick Start

Copy `verify_harness.py` into `.agents/skills/verify-<app>/scripts/` and either
import `VerificationHarness`, `ProbeSpec`, and `require` or customize
`build_default_probes()`:

```sh
python3 -I templates/verify/verify_harness.py doctor
python3 -I templates/verify/verify_harness.py run --evidence-dir /tmp/verify-proof-1
```
