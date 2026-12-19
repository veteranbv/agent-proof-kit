# tla-agent-kit

*Find the hidden state machines in your codebase and keep their TLA+ specs honest in CI.*

Production bugs love implicit state machines: boolean flag clusters,
read-then-write lock races, crash windows between an external side effect and a
database update. `tla-agent-kit` packages a stdlib-only Python runner,
fail-closed GitHub Actions workflow, Mermaid statechart compiler, and four
portable agent skills so coding agents can model those workflows in TLA+, check
them with TLC, and keep the specs synced with real code on every pull request.

[**Try it in 60 seconds**](#try-it-in-60-seconds) ·
[Adopt in 5 minutes](#adopt-in-5-minutes) ·
[What fails closed](#what-fails-closed) ·
[Limits](#what-this-kit-does-and-does-not-prove) ·
[Skills & agents](#included-skills-and-agent-compatibility)

[![CI](https://github.com/veteranbv/tla-agent-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/veteranbv/tla-agent-kit/actions/workflows/ci.yml)
[![TLA+](https://github.com/veteranbv/tla-agent-kit/actions/workflows/tla.yml/badge.svg)](https://github.com/veteranbv/tla-agent-kit/actions/workflows/tla.yml)
[![License: MIT](https://img.shields.io/github/license/veteranbv/tla-agent-kit)](LICENSE)

> If you are an agent: run `./bin/tla-kit --help`, read
> [AGENTS.md](AGENTS.md) and [docs/semantics.md](docs/semantics.md), and check
> [skills/](skills/) for audit, statechart, and maintenance workflows.

## Try it in 60 seconds

Requires Python 3.9+, Java 11+, and Git on macOS or Linux. Clone the pinned
release, fetch the SHA-256-verified `tla2tools.jar`, and run the broken lock
demo to watch TLC catch a real race:

```sh
git clone --branch v0.1.0 --depth 1 https://github.com/veteranbv/tla-agent-kit.git
cd tla-agent-kit
./bin/tla-kit doctor --fetch
./bin/tla-kit demo --broken
```

```text
$ ./bin/tla-kit demo --broken
=== Demo: atomic-file-lock [PASS] ===
  [baseline] TLC=PASS (states=12, distinct=8, depth=4, actions=5, dead=0) | tests=PASS (rc=0)
  [mutation:split-acquisition] CAUGHT - Split atomic exclusive creation into separate existence check and file write (tlc=violation, invariant=MutualExclusion, test_rc=1)
  --- Counterexample trace ---
    State 1: <Initial predicate>
    /\ lockHeld = FALSE
    /\ pc = [w1 |-> "idle", w2 |-> "idle"]

    State 2: <CheckFree("w1") line 25, col 5 to line 28, col 25 of module AtomicFileLock>
    /\ lockHeld = FALSE
    /\ pc = [w1 |-> "checked", w2 |-> "idle"]

    State 3: <CheckFree("w2") line 25, col 5 to line 28, col 25 of module AtomicFileLock>
    /\ lockHeld = FALSE
    /\ pc = [w1 |-> "checked", w2 |-> "checked"]

    State 4: <CreateLock("w1") line 32, col 5 to line 34, col 40 of module AtomicFileLock>
    /\ lockHeld = TRUE
    /\ pc = [w1 |-> "inside", w2 |-> "checked"]

    State 5: <CreateLock("w2") line 32, col 5 to line 34, col 40 of module AtomicFileLock>
    /\ lockHeld = TRUE
    /\ pc = [w1 |-> "inside", w2 |-> "inside"]
  --- Mermaid stateDiagram-v2 ---
    ...
    S4 : Both inside (lock held) [BREAKS: MutualExclusion]
    ...
demo summary: pass (1 example(s))
```

The demo runs entirely in temporary copies without touching your checkout: it
verifies the fixed model and regression tests pass, applies the seeded race
mutation, proves TLC catches `MutualExclusion` and the regression test fails,
and renders the Mermaid statechart with the violating state highlighted. Run
`./bin/tla-kit demo --example all` to verify both the Python and Node examples.

## Adopt in 5 minutes

Vendor the stdlib-only toolchain, CI workflow, and project-local skills into
any Python or Node/TypeScript repository:

```sh
./bin/tla-kit init /path/to/your-repo
cd /path/to/your-repo
python3 -I tools/tla/kit.py doctor --fetch
```

For Node/TypeScript repos, add one script to `package.json`:

```json
{
  "scripts": {
    "verify:tla": "python3 -I tools/tla/kit.py verify --format text"
  }
}
```

Write your first `.tla` and `.cfg` files using `\* @covers: src/file.ext` and
repo-relative `\* src/file.ext:line` anchors (omit `@sync-commit:` for in-repo
specs so GitHub squash-merge stays green), stage them so Git tracks the files,
generate `tla.lock.json`, commit, and verify:

```sh
git add src/ formal/tla/ tools/tla/ .github/workflows/tla.yml .agents/ .claude/ AGENTS.md
python3 -I tools/tla/kit.py lock
git add tla.lock.json
git commit -m "Adopt tla-agent-kit"
python3 -I tools/tla/kit.py verify --format text
```

`.github/workflows/tla.yml` runs the same fail-closed gate on pull requests and
`main` with `permissions: {}` at workflow level, `contents: read` at job level,
zero secrets, and a fresh SHA-256-verified jar. See
[docs/adopting.md](docs/adopting.md) for `helper_modules`, squash-merge
details, and vendor upgrades.

## What fails closed

| Condition | Behavior | Exit code |
| --- | --- | --- |
| Invariant violation or deadlock | Prints counterexample trace | `2` |
| Dead action (`total == 0` in TLC coverage) | Fails strict check so over-tight guards cannot mask bugs | `2` |
| Covered code changed without substantive spec edit | Fails drift check (whitespace-only PR spec diffs are rejected) | `2` |
| Broken or ambiguous `file:line` anchor, or missing `@covers:` | Fails `--strict` drift check | `2` |
| Deleted model, removed `Next` action, or dropped `INVARIANT` | Fails `tla.lock.json` integrity check until `kit.py lock` is reviewed | `2` |
| Incomplete or unrecognized TLC coverage output (`--strict`) | Refuses to guess and fails strict coverage check | `2` |
| Missing or SHA-256-mismatched `tla2tools.jar` | Refuses to invoke Java | `1` |
| TLA+ syntax error, config error, or timeout | Fails with error summary | `1` |

Full contract in [docs/semantics.md](docs/semantics.md).

## What this kit does and does not prove

- **Bounded model checking checks the model you wrote against the finite state
  space you configured.** A green TLC run does not prove your implementation
  matches the `.tla` spec, and it does not rule out bugs outside your chosen
  bounds or unmodeled runtime layers.
- **Drift detection is a co-change review trigger, not semantic proof.**
  Editing a `.tla` spec alongside covered source code clears the drift gate as
  long as the edit is not whitespace-only and anchors resolve. Someone still
  needs to review the diff to confirm the model describes the new code.
- **POSIX only (macOS and Linux).** Native Windows shells and paths are not
  supported.
- **Formal verification only.** This kit focuses on TLA+ models, TLC coverage,
  and drift gates. If you also want empirical verification skills that launch
  and drive running applications, use upstream
  [`pstack`](https://github.com/cursor/plugins/tree/main/pstack).

## Included skills and agent compatibility

| Skill | What it does |
| --- | --- |
| [`state-machine-audit`](skills/state-machine-audit/SKILL.md) | Find explicit and implicit state machines, model them in TLA+, run TLC with coverage, and report bugs plus structural constraints |
| [`statechart`](skills/statechart/SKILL.md) | Compile TLC's reachable state graph into a Mermaid `stateDiagram-v2` and shortest-counterexample summary |
| [`create-formal-verification-skill`](skills/create-formal-verification-skill/SKILL.md) | Create a repo-local `.agents/skills/verify-<area>/SKILL.md` check, prove it can fail, and lock it in `tla.lock.json` |
| [`maintain-formal-verification-skill`](skills/maintain-formal-verification-skill/SKILL.md) | Re-sync drifted specs and verify skills from code after merges or refactors, separating drift from real bugs |

| Agent | Project-local default (`init`) | User-global opt-in (`--user`) | No-install path |
| --- | --- | --- | --- |
| Claude Code | `.claude/skills/` | `~/.claude/skills/` | `AGENTS.md` + `bin/tla-kit` |
| Codex | `.agents/skills/` | `~/.agents/skills/` | `AGENTS.md` + `bin/tla-kit` |
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` | `AGENTS.md` + `bin/tla-kit` |
| Cursor | `.cursor/skills/` (via `--host cursor` or `all`) | `~/.cursor/skills/` | `AGENTS.md` + `bin/tla-kit` |

See [docs/agents.md](docs/agents.md) for what is CI-verified versus manually
tested across agent clients.

## Attribution and License

MIT licensed; see [LICENSE](LICENSE).

Thanks to Lauren Tan and
[`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack)
(MIT License), from which `statechart`, `create-formal-verification-skill`,
`maintain-formal-verification-skill`, and selected audit principles were
adapted. Thanks to the [TLA+ project](https://github.com/tlaplus/tlaplus) for
TLC (`tla2tools.jar`, MIT License, downloaded at runtime with SHA-256
verification and never redistributed here).

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md),
[SECURITY.md](SECURITY.md), and [CHANGELOG.md](CHANGELOG.md).
