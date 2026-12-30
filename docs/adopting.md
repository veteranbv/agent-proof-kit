# Adopting `agent-proof-kit`

Add deterministic multi-layer agent verification to an existing Python,
Node/TypeScript, or Go repository in about five minutes.

## Prerequisites

- macOS or Linux (POSIX environment)
- Python 3.9 or newer (stdlib only; no pip packages required)
- Java 11 or newer (only required if you adopt the `tla` layer)
- Git

## 1. Choose Your Layers and Vendor Into Your Repo

Clone a pinned release tag of `agent-proof-kit` and run `init` against your
target repository:

```sh
git clone --branch v0.3.0 --depth 1 https://github.com/veteranbv/agent-proof-kit.git /tmp/agent-proof-kit

# Install all four layers (default: tla,pbt,verify,guardrails)
/tmp/agent-proof-kit/bin/proof-kit init /path/to/your-repo

# Or pick only the layers your repo needs
/tmp/agent-proof-kit/bin/proof-kit init /path/to/your-repo --with tla,pbt
/tmp/agent-proof-kit/bin/proof-kit init /path/to/your-repo --with pbt,verify,guardrails
```

By default (`--with all`), `init` adds four things to `/path/to/your-repo`:

- `tools/tla/`: the stdlib-only Python toolchain (`kit.py`, `run_tlc.py`,
  `check_spec_drift.py`, `statechart.py`, `tla2tools.lock.json`, `LICENSE`,
  `THIRD_PARTY_NOTICES.md`, and `.vendor-manifest.json`) when `tla` is selected
- `.github/workflows/tla.yml`: the fail-closed GitHub Actions workflow when
  `tla` is selected
- `.agents/skills/` and `.claude/skills/`: the skills for your chosen layers
  (project-local by default; use `install-skills --user` only if you want
  user-home installs)
- A managed `<!-- agent-proof-kit:begin -->` block in `AGENTS.md` routing
  coding agents to the right verification layer by failure mode

When `tla` is omitted (for example `--with pbt,guardrails`), `init` skips
`tools/tla/` and `.github/workflows/tla.yml` and installs only the selected
skills and `AGENTS.md` block. Subsequent `init --with <layer>` runs merge into
your existing managed `AGENTS.md` block automatically so adding a layer never
erases earlier guidance (pass `--replace` if you intentionally want to narrow
the managed block).

If you include `tla` in a repository that does not have any `.tla` specs yet,
`.github/workflows/tla.yml` fails closed until you commit your first `.tla`/`.cfg`
pair and `tla.lock.json`. For repositories without stateful protocols or lock
races, omit `tla` (`--with pbt,verify,guardrails`).

### Proof-Layer Tiering Rubric (Intentional vs. Accidental Skips)

Not every repository needs all four proof layers. Match layer selection to
failure risk so intentional skips are documented rather than mistaken for
missing coverage:

| Tier | Repository profile | Recommended `--with` selection | Intentional skips |
| :--- | :--- | :--- | :--- |
| Tier 1 | Stateful services, production infrastructure, deploy pipelines, lock/retry protocols, security boundaries | `--with all` (`tla,pbt,verify,guardrails`) | None |
| Tier 2 | Libraries, CLIs, and stateless APIs without concurrency or crash-recovery state machines | `--with pbt,verify,guardrails` | Intentionally skips `tla` until locks, retries, or crash windows appear |
| Tier 3 | Static sites, docs-only repositories, or small one-off scripts | Standard CI plus optional `--with verify` | Intentionally skips `tla` and `pbt`; adopt `correct` (`guardrails`) only if a mistake class recurs twice |

Record any intentional layer omission in your repository `AGENTS.md` (along
with the trigger condition that would promote the repo to a higher tier) so
future audits distinguish deliberate tiering from accidental gaps.

## 2. Layer 1 (`tla`): Fetch `tla2tools.jar`, Write a Spec, and Lock

Inside your target repository, check your environment and download the
SHA-256-pinned TLC jar:

```sh
cd /path/to/your-repo
python3 -I tools/tla/kit.py doctor --fetch
```

`doctor --fetch` verifies the downloaded jar against
`tools/tla/tla2tools.lock.json` before saving it in the local cache. The jar is
never committed to Git.

The default is TLC 1.7.4, a release file that does not change. If a `.cfg` needs
`ALIAS` or `POSTCONDITION`, pass `--tla-version 1.8.0` to `doctor --fetch` and to
`verify`, in `.github/workflows/tla.yml` too. Upstream rebuilds that jar in place
whenever its `master` branch changes. The download then fails the checksum until a
newer kit release pins the new build.

Each model may run for 60 seconds. If yours needs more, use smaller constants in
the `.cfg`, or pass `--timeout` (up to 600) to `lock` and `verify`, in
`.github/workflows/tla.yml` too.

### Wire Into Node/TypeScript or Python

For Node/TypeScript repos, add a script to `package.json`:

```json
{
  "scripts": {
    "verify:tla": "python3 -I tools/tla/kit.py verify --format text"
  }
}
```

For Python repos, invoke the verifier directly (or from a `Makefile` / `justfile`):

```sh
python3 -I tools/tla/kit.py verify --format text
```

Running with `python3 -I` isolates Python from local files in the working
directory and matches what CI executes.

### Write Your First Spec

Create a small `.tla` and `.cfg` pair next to the subsystem you want to guard
(or under `formal/tla/`). Two rules keep drift detection green under `--strict`:

1. **Include `\* @covers:` and repo-relative inline anchors.** Write
   `\* @covers: src/lock.py` in the header and `\* src/lock.py:42` on each
   action. Never use bare basenames like `\* lock.py:42`, because ambiguous
   filenames fail `--strict`.
2. **Omit `\* @sync-commit:` for in-repo specs.** GitHub squash-merge rewrites
   commit SHAs, so a hardcoded `@sync-commit:` breaks `main` on the very next
   clone. Leave it out for specs that live inside the repository.
3. **Keep pure helpers outside `@covers:` state-machine modules.** Drift
   detection tracks `@covers:` at file granularity, so any edit to a covered
   file requires a substantive `.tla` change in the same pull request. Keep
   pure formatting, naming, CLI rendering, or display helpers in a separate
   sibling module (for example `src/formatting.py`) outside the covered
   state-machine file (`src/lock.py`). That prevents noisy spec-drift alerts on
   formatting edits while keeping transition and guard edits strictly gated.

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
`INVARIANTS`, then stage, lock, commit, and verify:

```sh
git add src/ formal/tla/ tools/tla/ .github/workflows/tla.yml .agents/ .claude/ AGENTS.md
python3 -I tools/tla/kit.py lock
git add tla.lock.json
git commit -m "Adopt agent-proof-kit"
python3 -I tools/tla/kit.py verify --format text
```

`tla.lock.json` is required by `kit.py verify` by default so deleting the
lockfile or removing models, `Next` actions, or `INVARIANTS` fails CI with exit
code `2`.

## 3. Layers 2, 3, and 4 (`pbt`, `verify`, `guardrails`)

Copy the starter templates that fit your language and stack from `templates/`:

- **Layer 2 (`pbt`):** Start from
  `templates/pbt/python-hypothesis/test_properties_template.py`,
  `templates/pbt/js-fast-check/properties.test.mjs`, or
  `templates/pbt/go-fuzz/fuzz_template_test.go`. Keep PR CI fast and
  deterministic (fixed seed, bounded examples, zero flaky timeouts), pin shrunk
  counterexamples permanently, prove every property kills a 1-line mutant, and
  copy `templates/workflows/property-explore.yml` to `.github/workflows/`
  (pair it with `tests/test_*properties*.py` and replace the pip install line
  with your repo's pinned lockfile).
- **Layer 3 (`verify`):** Use the installed `create-verification-skill` skill
  together with `templates/verify/feature-map.template.md` and
  `templates/verify/verify_harness.py` (see `templates/verify/README.md`) to
  generate a project-local `.agents/skills/verify-<app>/SKILL.md` that
  launches, drives, captures immutable proof artifacts from, blocks external
  CLIs during, and fail-closed cleans up your real CLI, API, daemon, or UI.
- **Layer 4 (`guardrails`):** Use `correct` whenever a mistake class occurs
  twice (tracking rules in `templates/guardrails/rule-enforcement-table.template.md`),
  `blast-radius` before merging small, risky, or shared-boundary diffs, and
  `hardening-blitz` when coordinating multi-role hardening waves with
  `templates/guardrails/worktree_preflight.py` and
  `templates/guardrails/check_rollout_watermark.py`.

## Merged-vs-Deployed Rollout Watermark Pattern

Merging a pull request to `main` proves code landed in Git, not that live
targets are running it. When an agent hardening wave merges rapidly into a
repository that deploys infrastructure, containers, or services, undeployed
debt can accumulate silently across hosts.

Use `templates/guardrails/check_rollout_watermark.py` to track merged commits
touching deployable paths against a local or CI watermark JSON:

```json
{
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "deployed_at": "2026-12-28T20:00:00Z"
}
```

Check pending deployable commits before launching each new Fixer wave:

```sh
python3 -I templates/guardrails/check_rollout_watermark.py \
  --repo /path/to/your-repo \
  --watermark /path/to/rollout-watermark.json \
  --path deploy/ \
  --path infra/ \
  --threshold 5 \
  --format text
```

- The checker walks first-parent history with `git log --first-parent -m` so
  both squash merges and merge commits touching configured deployable prefixes
  are counted accurately once per merge.
- Missing watermarks, date-only watermarks, `--since-days` fallbacks, shallow
  clones hiding watermark ancestry, non-ancestor watermarks, or unavailable
  live probes report `status: "incomplete"` (`incomplete: true`, exit `1`) and
  never collapse into `in_sync`.
- When `pending_count` exceeds `--threshold` (default `5`), the checker sets
  `pause_recommended: true` and exits `2`. Pause new Fixer waves, apply and
  verify the queued deploys against live targets, advance the watermark JSON
  to the verified commit SHA, and confirm `status: "in_sync"` before resuming.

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
Keep a helper module in the same folder as the specs that `EXTENDS` it. TLC does
not look in other folders.

## Merge Behavior in CI

The vendored `.github/workflows/tla.yml` handles pull requests and pushes to
`main` differently, so a pull request that passed does not fail on `main` after a
squash merge or a merge commit:

- **On pull requests**: CI runs `check_spec_drift.py` with `--pr-base`. If a PR
  modifies a covered source file in `merge-base..HEAD`, the matching `.tla`
  spec must also carry a non-whitespace change in that PR, and all inline
  anchors must resolve.
- **On pushes to `main`**: CI checks each spec against the last change to that
  `.tla` file on `main`. A squash commit or a merge commit counts as one change,
  so the covered code and the `.tla` file changed together and `main` stays green
  without any post-merge SHA bump.

**Rebase merges** put each commit of the pull request on `main` by itself. If the
last commits change only covered code, such as a review fix, the check on `main`
reports the spec as stale. Squash instead, or change the spec in the last commit
that touches the covered code.

**On a feature branch**, pass the base as CI does. Without it, a merge of `main`
into your branch that changes the spec can hide your own earlier code change:

```sh
python3 -I tools/tla/kit.py verify --format text --pr-base origin/main
```

Only out-of-repo specs (specs stored outside the audited repository's Git
history) should set optional `\* @sync-commit: <full-sha>`.

## Upgrading From `tla-agent-kit` `v0.1.0` or Later Releases

When a new release tag of `agent-proof-kit` ships:

1. Clone the new release tag into a temporary directory.
2. Re-run `init --force` (from the new clone) against your repository to
   refresh `tools/tla/`, `.github/workflows/tla.yml`, installed skills, and the
   managed `AGENTS.md` block:

```sh
/tmp/agent-proof-kit/bin/proof-kit init --force /path/to/your-repo
```

Without `--with` and `--host`, an upgrade refreshes the layers and skill folders
your repository already has. Pass `--with` to add a layer or `--host` to add a
folder.

Existing `<!-- tla-agent-kit:begin -->` blocks in `AGENTS.md` are replaced in
place with `<!-- agent-proof-kit:begin -->` automatically, and `bin/tla-kit`
continues to work as a backwards-compatible alias.

3. Run the vendor integrity check and full verification gate:

```sh
python3 -I tools/tla/kit.py verify-vendor
python3 -I tools/tla/kit.py verify --format text
```
