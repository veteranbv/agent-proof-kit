# Agent Integrations

`agent-proof-kit` works with any coding agent that can read files and run shell
commands. Installing skills makes audits, property testing, empirical
verification, and guardrail reviews smoother, and you can also use the kit with
zero skill installation through `AGENTS.md` and `bin/proof-kit`.

## Integration Matrix

| Agent | Project-local skills (default) | User-global skills (`--user`) | Repo guidance file | Status |
| --- | --- | --- | --- | --- |
| Claude Code | `.claude/skills/` | `~/.claude/skills/` | `AGENTS.md` (or `CLAUDE.md` pointer) | Manual |
| Codex | `.agents/skills/` | `~/.agents/skills/` | `AGENTS.md` | Manual |
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` | `AGENTS.md` | Manual |
| Cursor | `.cursor/skills/` (via `--host cursor` or `all`) | `~/.cursor/skills/` | `AGENTS.md` | Manual |

All ten skills in `skills/` are standard self-contained `SKILL.md` bundles
with YAML frontmatter, their own MIT `LICENSE`, and no platform-specific hooks
or MCP servers.

## Modular Layer Selection (`--with`)

Both `init` and `install-skills` accept `--with <layers>` (`all` by default, or
any comma-separated combination of `tla`, `pbt`, `verify`, `guardrails`):

- `tla`: `state-machine-audit`, `statechart`, `create-formal-verification-skill`, `maintain-formal-verification-skill`
- `pbt`: `property-based-testing`
- `verify`: `create-verification-skill`, `maintain-verification-skill`
- `guardrails`: `correct`, `blast-radius`, `hardening-blitz`

```sh
# Install all ten skills into a target repository
./bin/proof-kit install-skills --project /path/to/your-repo

# Install only PBT and guardrail skills
./bin/proof-kit install-skills --project /path/to/your-repo --with pbt,guardrails
```

## Project-Local Default vs `--user`

When you run `init` against a repository:

```sh
./bin/proof-kit init /path/to/your-repo
```

the kit installs the selected skills locally inside the target repository under
`.agents/skills/` and `.claude/skills/` by default. Keeping skills
project-local pins every contributor and agent session to the same skill
version as the vendored `tools/tla/` scripts, and leaves your home directory
untouched.

If you want skills available across repositories that have not adopted
`agent-proof-kit` yet, pass `--user` explicitly to `install-skills`. The TLA+
skills (`state-machine-audit` and `statechart`) carry their own bundled
`scripts/` copies and fall back to them whenever `tools/tla/` is absent from
the target repository.

## Installation-Free Usage

No skill installation is required to run or verify specs:

1. Point any shell-capable agent at `AGENTS.md` and `docs/semantics.md`.
2. Let the agent run `./bin/proof-kit --help` (in this repo; `./bin/tla-kit` is
   kept as an alias) or `python3 -I tools/tla/kit.py --help` (in a repo
   initialized with `init`).
3. Keep repo-specific checks in `.agents/skills/verify-<area>/SKILL.md` so cold
   sessions discover covered files and exact verification commands automatically.

## What Is CI-Verified vs Manual

Be clear about what automated CI tests on every pull request versus what is
verified manually across agent clients:

- **CI-verified on every commit and PR**:
  - `python3 -I tools/tla/kit.py verify` (SHA-256-verified TLC runs, complete
    coverage, zero dead actions, strict anchor/drift checks, `tla.lock.json`
    integrity)
  - `python3 -I tools/tla/kit.py demo --example all` (verifies all three fixed
    examples pass and mutated variants reproduce exact TLC invariant violations
    or failing property tests with shrunk counterexamples)
  - Standalone adoption E2E (`adopt-e2e`) across full and modular `--with`
    layouts, code-only PR failure, spec co-change pass, and squash-merge green
  - Skill script parity between `tools/tla/` and `skills/*/scripts/`
    (`kit.py sync-skills` / `verify-vendor`)
  - Workflow parity between `.github/workflows/tla.yml` and
    `templates/workflows/tla.yml`, plus `actionlint` and `zizmor --offline` on
    all workflows and workflow templates
  - Python unit/hygiene tests, `ruff`, and `mypy --strict`
- **Manual**:
  - Interactive skill discovery and multi-turn audit, PBT, empirical verify, or
    maintenance sessions inside Claude Code, Codex, Antigravity, and Cursor.
