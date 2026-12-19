# Adopting `tla-agent-kit`

Add TLA+ model checking, drift detection, and fail-closed CI to an existing
Python or Node/TypeScript repository in about five minutes.

## Prerequisites

- macOS or Linux (POSIX environment)
- Python 3.9 or newer (stdlib only; no pip packages required)
- Java 11 or newer (to run `tla2tools.jar`)
- Git

## 1. Vendor the Kit Into Your Repo

Clone a pinned release tag of `tla-agent-kit` and run `init` against your
target repository:

```sh
git clone --branch v0.1.0 --depth 1 https://github.com/veteranbv/tla-agent-kit.git /tmp/tla-agent-kit
/tmp/tla-agent-kit/bin/tla-kit init /path/to/your-repo
```

By default, `init` copies four things into `/path/to/your-repo`:

- `tools/tla/`: the Python toolchain (`kit.py`, `run_tlc.py`,
  `check_spec_drift.py`, `statechart.py`, and `tla2tools.lock.json`)
- `.github/workflows/tla.yml`: the fail-closed GitHub Actions workflow
- `.agents/skills/` and `.claude/skills/`: the four formal verification skills
  (project-local by default; pass `--user` only if you want user-home installs)

## 2. Fetch and Verify `tla2tools.jar`

Inside your target repository, check your environment and download the
SHA-256-pinned TLC jar:

```sh
cd /path/to/your-repo
python3 -I tools/tla/kit.py doctor --fetch
```

`doctor --fetch` verifies the downloaded jar against
`tools/tla/tla2tools.lock.json` before saving it in the local cache. The jar is
never committed to Git.

## 3. Wire Into Python or Node/TypeScript

### Node / TypeScript

Add a script to `package.json` so developers and agents can invoke the exact
same gate through `npm`, `pnpm`, or `bun`:

```json
{
  "scripts": {
    "verify:tla": "python3 -I tools/tla/kit.py verify --format text"
  }
}
```

Run it with `npm run verify:tla` (or `pnpm verify:tla`).

### Python

Run the verifier directly from the repo root (or wrap it in your `Makefile` or
`justfile`):

```sh
python3 -I tools/tla/kit.py verify --format text
```

Running with `python3 -I` isolates Python from local files in the working
directory and matches what CI executes.

## 4. Write Your First Spec

Create a small `.tla` and `.cfg` pair next to the subsystem you want to guard
(or under `formal/tla/`). Two rules keep drift detection green under `--strict`:

1. **Include `\* @covers:` and repo-relative inline anchors.** Write
   `\* @covers: src/lock.py` in the header and `\* src/lock.py:42` on each
   action. Never use bare basenames like `\* lock.py:42`, because ambiguous
   filenames fail `--strict`.
2. **Omit `\* @sync-commit:` for in-repo specs.** GitHub squash-merge rewrites
   commit SHAs, so a hardcoded `@sync-commit:` breaks `main` on the very next
   clone. Leave it out for specs that live inside the repository.

```tla
---- MODULE JobQueue ----
\* @covers: src/queue.py
EXTENDS Naturals

CONSTANTS Workers
VARIABLES state

Init == state = "idle"
Claim(w) == \* src/queue.py:28
    /\ state = "idle"
    /\ state' = "running"
Finish(w) == \* src/queue.py:45
    /\ state = "running"
    /\ state' = "done"
Terminated == state = "done" /\ UNCHANGED state

Next == (\E w \in Workers : Claim(w) \/ Finish(w)) \/ Terminated
TypeOK == state \in {"idle", "running", "done"}
====
```

Create a matching `JobQueue.cfg` with `INIT`, `NEXT`, `CONSTANTS`, and
`INVARIANTS`.

## 5. Stage, Lock, Commit, and Verify

Discovery uses `git ls-files` and drift checking uses Git commit history, so
stage your covered source and model files first, generate `tla.lock.json`,
commit, and then run `verify`:

```sh
git add src/ formal/tla/ tools/tla/ .github/workflows/tla.yml .agents/ .claude/ AGENTS.md
python3 -I tools/tla/kit.py lock
git add tla.lock.json
git commit -m "Adopt tla-agent-kit"
python3 -I tools/tla/kit.py verify --format text
```

`tla.lock.json` is required by `kit.py verify` by default so deleting the
lockfile or removing models, `Next` actions, or `INVARIANTS` fails CI with exit
code `2`.

## Declaring `helper_modules`

If your specs share common TLA+ operator libraries (for example
`formal/tla/CommonHelpers.tla`) that have no `.cfg` file and no `Next` model of
their own, list them under `helper_modules` in `tla.lock.json`:

```json
{
  "helper_modules": [
    "formal/tla/CommonHelpers.tla"
  ]
}
```

Declared helper modules are skipped as standalone runnable models while still
preventing arbitrary unconfigured `.tla` files from slipping past verification.

## Squash-Merge Behavior in CI

The vendored `.github/workflows/tla.yml` handles pull requests and pushes to
`main` differently so squash merges never cause false drift failures:

- **On pull requests**: CI runs `check_spec_drift.py` with `--pr-base`. If a PR
  modifies a covered source file in `merge-base..HEAD`, the matching `.tla`
  spec must also carry a non-whitespace change in that PR, and all inline
  anchors must resolve.
- **On pushes to `main`**: CI checks each spec against the last commit that
  touched that `.tla` file. Because the squashed PR commit touched both the
  covered code and the `.tla` file together, `main` stays green without any
  post-merge SHA bump.

Only out-of-repo specs (specs stored outside the audited repository's Git
history) should set optional `\* @sync-commit: <full-sha>`.

## Upgrading Vendored Files

When a new release tag of `tla-agent-kit` ships:

1. Clone the new release tag into a temporary directory.
2. Re-run `init --force` (from the new clone) against your repository to
   refresh `tools/tla/`, `.github/workflows/tla.yml`, and installed skills:

```sh
/tmp/tla-agent-kit/bin/tla-kit init --force /path/to/your-repo
```

3. Run the vendor integrity check and full verification gate:

```sh
python3 -I tools/tla/kit.py verify-vendor
python3 -I tools/tla/kit.py verify --format text
```

`verify-vendor` checks that your vendored `tools/tla/` files, bundled skill
scripts, and pinned `tla2tools.lock.json` are intact and uncorrupted before you
commit the upgrade.
