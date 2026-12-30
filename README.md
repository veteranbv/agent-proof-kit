# agent-proof-kit

*Deterministic proof harness for coding agents: TLA+ formal models, property-based testing, empirical verification, and mechanical guardrails.*

AI coding agents write plausible code fast and skip subtle edge cases just as
fast: lock races, overlapping redactor bugs, broken CLI flows, and repeated
regressions that only live in prose docs. `agent-proof-kit` packages a
stdlib-only Python runner, hardened GitHub Actions workflows, starter templates,
and ten portable agent skills so agents verify work by failure mode and prove
every check fails on a real bug before merging.

This kit grew out of a personal need hardening my own homelab and agentic
automation across 19 repositories. I wrote up the full story, the real bugs
caught behind green tests and AI code review, and how these layers fit together
on my blog at
[homelab.codes](https://homelab.codes/blog/2026-12-22-implicit-state-machines-tla-plus-homelab).

[**Try it in 60 seconds**](#try-it-in-60-seconds) ·
[Four proof layers](#four-proof-layers) ·
[Adopt in 5 minutes](#adopt-in-5-minutes) ·
[What fails closed](#what-fails-closed) ·
[Limits](#what-this-kit-does-and-does-not-prove) ·
[Skills & agents](#included-skills-and-agent-compatibility)

[![CI](https://github.com/veteranbv/agent-proof-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/veteranbv/agent-proof-kit/actions/workflows/ci.yml)
[![TLA+](https://github.com/veteranbv/agent-proof-kit/actions/workflows/tla.yml/badge.svg)](https://github.com/veteranbv/agent-proof-kit/actions/workflows/tla.yml)
[![License: MIT](https://img.shields.io/github/license/veteranbv/agent-proof-kit)](LICENSE)

> If you are an agent: run `./bin/proof-kit --help`, read
> [AGENTS.md](AGENTS.md) and [docs/semantics.md](docs/semantics.md), and check
> [skills/](skills/) to route work to the right verification layer.

## Four proof layers

Route verification by failure mode instead of treating every subsystem with the
same hammer:

```mermaid
flowchart LR
    Code["Code Change / Subsystem"] --> L1["Layer 1: Formal TLA+<br/>Locks, retries, crash windows<br/>(fail-closed CI + lockfile)"]
    Code --> L2["Layer 2: Property Testing<br/>Parsers, redactors, validators<br/>(templates + explore CI)"]
    Code --> L3["Layer 3: Empirical Verify<br/>CLIs, APIs, daemons, UIs<br/>(verify-* skills + feature maps)"]
    Code --> L4["Layer 4: Guardrails<br/>Repeated bugs, risky diffs &amp; blitzes<br/>(correct + blast-radius + hardening-blitz)"]
    L1 --> Gate["Verified Evidence Before Merge"]
    L2 --> Gate
    L3 --> Gate
    L4 --> Gate
```

Adopt the whole stack (`--with all`) or pick only the layers a repo needs
(`--with tla`, `--with pbt,guardrails`, `--with verify`). `tla` installs
executable fail-closed CI (`.github/workflows/tla.yml` + `tools/tla/`); `pbt`,
`verify`, and `guardrails` install portable agent skills and pair with the
starter templates under [`templates/`](templates/).

## Try it in 60 seconds

Requires Python 3.9+ and Git on macOS or Linux, plus Java 11+ for TLA+ demos
and Node 18+ for `--example service-reload-rollback` (`--example all`). Clone
the pinned release, fetch the SHA-256-verified `tla2tools.jar`, and run the
broken-variant demos to watch TLC catch a lock race and deterministic PBT
catch an overlapping-secret redaction tail leak:

```sh
git clone --branch v0.3.0 https://github.com/veteranbv/agent-proof-kit.git
cd agent-proof-kit
./bin/proof-kit doctor --fetch
./bin/proof-kit demo --example atomic-file-lock --broken
./bin/proof-kit demo --example redactor-pbt --broken
```

```text
$ ./bin/proof-kit demo --example atomic-file-lock --broken
=== Demo: atomic-file-lock [PASS] ===
  [baseline] TLC=PASS (states=12, distinct=8, depth=4, actions=5, dead=0) | tests=PASS (rc=0)
  [mutation:split-acquisition] CAUGHT - Split atomic exclusive creation into separate existence check and file write (tlc=violation, invariant=MutualExclusion, test_rc=1)
  --- Counterexample trace ---
    State 1: <Initial predicate>
    /\ lockHeld = FALSE
    /\ pc = [w1 |-> "idle", w2 |-> "idle"]
    ...
    State 5: <CreateLock line 32, col 5 to line 34, col 40 of module AtomicFileLock>
    /\ lockHeld = TRUE
    /\ pc = [w1 |-> "inside", w2 |-> "inside"]
  --- Mermaid stateDiagram-v2 ---
    ...
    S4 : Both inside (lock held) [BREAKS: MutualExclusion]
    ...
demo summary: pass (1 example(s))

$ ./bin/proof-kit demo --example redactor-pbt --broken
=== Demo: redactor-pbt [PASS] ===
  [baseline] PBT=PASS (rc=0)
  [mutation:naive-sequential-replace] CAUGHT - Replace span-merging redaction with naive sequential str.replace (leaks overlapping prefix tails) (test_rc=1)
  --- Property test failure & shrunk counterexample ---
    FAIL: test_property_no_secret_bytes_leak (...)
    AssertionError: Property failed (seed=20261221, executed=47)
    Shrunk counterexample: text='xa', secrets=['x', 'xa']
    Output: '[REDACTED]a'
    Violation: secret bytes leaked past redaction: remaining='a', expected_non_secret='' (output='[REDACTED]a')
    ...
demo summary: pass (1 example(s))
```

Every demo runs in isolated temporary copies without modifying your checkout.
Run `./bin/proof-kit demo --example all` to verify all three bundled examples
(Python TLA+ lock, Node/ESM TLA+ reloader, and stdlib-only Python PBT redactor).
You can run `--example redactor-pbt` even without Java installed.

## Adopt in 5 minutes

Vendor the toolchain, hardened TLA+ CI workflow, project-local skills, and
managed `AGENTS.md` guidance block into any Python, Node/TypeScript, or Go repo:

```sh
# Install all four layers (default)
./bin/proof-kit init /path/to/your-repo

# Or install only the layers you need
./bin/proof-kit init /path/to/your-repo --with tla,pbt
./bin/proof-kit init /path/to/your-repo --with pbt,verify,guardrails
```

When `tla` is selected, fetch the pinned TLC jar and wire your first spec:

```sh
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
specs so GitHub squash-merge stays green), stage them, generate `tla.lock.json`,
commit, and verify:

```sh
git add src/ formal/tla/ tools/tla/ .github/workflows/tla.yml .agents/ .claude/ AGENTS.md
python3 -I tools/tla/kit.py lock
git add tla.lock.json
git commit -m "Adopt agent-proof-kit"
python3 -I tools/tla/kit.py verify --format text
```

For Layer 2 (PBT), Layer 3 (empirical verify), and Layer 4 (guardrails), copy
starter files from [`templates/`](templates/):

- `templates/pbt/python-hypothesis/test_properties_template.py`
- `templates/pbt/js-fast-check/properties.test.mjs`
- `templates/pbt/go-fuzz/fuzz_template_test.go`
- `templates/workflows/property-explore.yml` (weekly rotating-seed exploration)
- `templates/verify/feature-map.template.md`
- `templates/verify/verify_harness.py` (fail-closed empirical harness codifying six runtime invariants)
- `templates/guardrails/rule-enforcement-table.template.md`
- `templates/guardrails/worktree_preflight.py` (secondary worktree cap, disk floor, and swap pre-flight)
- `templates/guardrails/check_rollout_watermark.py` (merged-vs-deployed watermark and operational pause check)

See [docs/adopting.md](docs/adopting.md) for modular `--with` adoption,
`helper_modules`, merge behavior in CI, and upgrading from `tla-agent-kit`
`v0.1.0` (`bin/tla-kit` remains as a backwards-compatible alias and
`<!-- tla-agent-kit:begin -->` blocks migrate automatically on `init --force`).

## What fails closed

| Condition | Behavior | Exit code |
| --- | --- | --- |
| Invariant violation or deadlock | Prints counterexample trace | `2` |
| Dead action (`total == 0` in TLC coverage) | Fails strict check so over-tight guards cannot mask bugs | `2` |
| Covered code changed without substantive spec edit | Fails drift check (whitespace-only PR spec diffs are rejected) | `2` |
| Broken or ambiguous `file:line` anchor, or missing `@covers:` | Fails `--strict` drift check | `2` |
| Shallow clone that hides when a spec last changed | Refuses to guess and stops the drift check | `1` |
| Deleted model, removed `Next` action, or dropped `INVARIANT` | Fails `tla.lock.json` integrity check until `kit.py lock` is reviewed | `2` |
| Incomplete or unrecognized TLC coverage output (`--strict`) | Refuses to guess and fails strict coverage check | `2` |
| Untracked `.tla` or `.cfg` files present during `verify` | Fails closed so unstaged specs are never silently skipped | `2` |
| Seeded mutation passes or hits a syntax/import error in `demo` | Fails mutation proof (requires real assertion failure, 0 errors) | `2` |
| Missing or tampered file in `tools/tla/.vendor-manifest.json` | Fails `verify-vendor` in CI | `2` |
| Missing or SHA-256-mismatched `tla2tools.jar` | Refuses to invoke Java | `1` |
| TLA+ syntax error, config error, invalid `--with`, contradictory lock flags, or timeout | Fails with the reason, and the place in the spec if TLC names one | `1` |

Full contract in [docs/semantics.md](docs/semantics.md).

## What this kit does and does not prove

- **Bounded TLA+ model checking checks the model you wrote against a finite
  state space.** A green TLC run does not prove your implementation matches the
  `.tla` spec, and it does not rule out bugs outside your chosen bounds or
  unmodeled runtime layers.
- **Drift detection is a co-change review trigger, not semantic proof.**
  Editing a `.tla` spec alongside covered source code clears the drift gate as
  long as the edit is not whitespace-only and anchors resolve. Someone still
  needs to review the diff to confirm the model describes the new code.
- **Property-based testing explores finite randomized inputs, not universal
  correctness.** Deterministic CI profiles plus mutant-kill verification make
  PBT fast and reliable on PRs, and weekly rotating-seed exploration widens the
  search, but generated inputs only cover what your strategies can produce.
- **Empirical verification proves observed behavior in an isolated runtime.**
  A green `verify-<app>` run captures real command output, HTTP responses, or
  artifacts against the tested environment; it does not substitute for modeling
  concurrency races or fuzzing untrusted inputs.
- **POSIX only (macOS and Linux).** Native Windows shells and paths are not
  supported.

## Included skills and agent compatibility

| Layer | Skill | What it does |
| --- | --- | --- |
| `tla` | [`state-machine-audit`](skills/state-machine-audit/SKILL.md) | Find explicit and implicit state machines, model them in TLA+, run TLC with coverage, and report bugs plus structural constraints |
| `tla` | [`statechart`](skills/statechart/SKILL.md) | Compile TLC's reachable state graph into a Mermaid `stateDiagram-v2` and shortest-counterexample summary |
| `tla` | [`create-formal-verification-skill`](skills/create-formal-verification-skill/SKILL.md) | Create a repo-local `.agents/skills/verify-<area>/SKILL.md` check, prove it can fail, and lock it in `tla.lock.json` |
| `tla` | [`maintain-formal-verification-skill`](skills/maintain-formal-verification-skill/SKILL.md) | Re-sync drifted specs and verify skills from code after merges or refactors, separating drift from real bugs |
| `pbt` | [`property-based-testing`](skills/property-based-testing/SKILL.md) | Write deterministic CI property tests and fuzzers (Hypothesis, fast-check, Go `testing.F`) with regression pinning and mutant-kill proof |
| `verify` | [`create-verification-skill`](skills/create-verification-skill/SKILL.md) | Build a repo-local empirical verification skill and user-POV feature map that drives real code and captures proof artifacts |
| `verify` | [`maintain-verification-skill`](skills/maintain-verification-skill/SKILL.md) | Keep a repo-local empirical verification skill and feature map aligned with source via live isolated passes |
| `guardrails` | [`correct`](skills/correct/SKILL.md) | Group repeated mistakes (2+ occurrences) into classes and enforce at the highest layer that works, proven on a real past bug |
| `guardrails` | [`blast-radius`](skills/blast-radius/SKILL.md) | Trace what a risky diff can break outside its patch and prove the key safety assumption by executing real code |
| `guardrails` | [`hardening-blitz`](skills/hardening-blitz/SKILL.md) | Coordinate multi-role hardening waves with live headroom pre-flight, independent confirmation, isolated worktrees, 4-layer proof, serialized exact-SHA merges, and bounded deploy waves |

| Agent | Project-local default (`init`) | User-global opt-in (`--user`) | No-install path |
| --- | --- | --- | --- |
| Claude Code | `.claude/skills/` | `~/.claude/skills/` | `AGENTS.md` + `bin/proof-kit` |
| Codex | `.agents/skills/` | `~/.agents/skills/` | `AGENTS.md` + `bin/proof-kit` |
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` | `AGENTS.md` + `bin/proof-kit` |
| Cursor | `.cursor/skills/` (via `--host cursor` or `all`) | `~/.cursor/skills/` | `AGENTS.md` + `bin/proof-kit` |

See [docs/agents.md](docs/agents.md) for what is CI-verified versus manually
tested across agent clients.

## Origin, Thanks, and License

MIT licensed; see [LICENSE](LICENSE).

This repository started as a practical solution to a real problem in my own
homelab, and I packaged it up so anyone can start from a clean, working baseline
in minutes instead of stitching every piece together from scratch. Read the full
write-up on
[homelab.codes](https://homelab.codes/blog/2026-12-22-implicit-state-machines-tla-plus-homelab).

Huge thanks to the people whose work and voice made this possible:

- **Tobi Lütke**, whose conversation on
  [David Senra's podcast](https://www.davidsenra.com/episode/tobi-lutke-2)
  sparked the whole implicit-state-machine and TLA+ journey.
- **Lauren Tan (`@poteto`)**, for open-sourcing
  [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack)
  (MIT License) and writing plainly about spec drift, coverage, and codebase
  gardening. The skills `statechart`, `create-formal-verification-skill`,
  `maintain-formal-verification-skill`, `create-verification-skill`,
  `maintain-verification-skill`, `correct`, `blast-radius`, and selected
  `state-machine-audit` principles were adapted from `pstack`.
- **`@azolotov`** and **`@mbriggs`**, whose notes on
  [running TLA+ as an agent skill](https://x.com/azolotov/status/2126927197219004600)
  and [mining past bugs for properties](https://x.com/mbriggs/status/2118037305831362613)
  directly shaped how this workflow runs.
- **The [TLA+ project](https://github.com/tlaplus/tlaplus)** for TLC
  (`tla2tools.jar`, MIT License, downloaded at runtime with SHA-256 verification
  and never redistributed here).

`property-based-testing`, `hardening-blitz`, the stdlib-only TLA+/PBT runner (`tools/tla/`),
runnable examples, and starter templates are original MIT-licensed work in
`agent-proof-kit`.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md),
[SECURITY.md](SECURITY.md), and [CHANGELOG.md](CHANGELOG.md).
