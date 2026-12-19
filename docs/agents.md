# Agent Integrations

`tla-agent-kit` works with any coding agent that can read files and run shell
commands. Installing skills makes audits and maintenance passes smoother, and
you can also use the kit with zero skill installation through `AGENTS.md` and
`bin/tla-kit`.

## Integration Matrix

| Agent | Project-local skills (default) | User-global skills (`--user`) | Repo guidance file | Status |
| --- | --- | --- | --- | --- |
| Claude Code | `.claude/skills/` | `~/.claude/skills/` | `AGENTS.md` (or `CLAUDE.md` pointer) | Manual |
| Codex | `.agents/skills/` | `~/.agents/skills/` | `AGENTS.md` | Manual |
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` | `AGENTS.md` | Manual |
| Cursor | `.cursor/skills/` (via `--host cursor` or `all`) | `~/.cursor/skills/` | `AGENTS.md` | Manual |

All four skills in `skills/` are standard `SKILL.md` bundles with YAML
frontmatter and no platform-specific hooks or MCP servers.

## Project-Local Default vs `--user`

When you run `init` against a repository:

```sh
./bin/tla-kit init /path/to/your-repo
```

the kit installs the four formal verification skills locally inside the target
repository under `.agents/skills/` and `.claude/skills/` by default. Keeping
skills project-local pins every contributor and agent session to the same skill
version as the vendored `tools/tla/` scripts, and leaves your home directory
untouched.

If you want the four skills available across repositories that have not
vendored `tools/tla/` yet, pass `--user` explicitly. Each standalone skill
contains its own bundled scripts copy (for `state-machine-audit` and
`statechart`) and its own MIT `LICENSE`, and falls back to that bundled copy
whenever `tools/tla/` is absent from the target repository.

## Installation-Free Usage

No skill installation is required to run or verify specs:

1. Point any shell-capable agent at `AGENTS.md` and `docs/semantics.md`.
2. Let the agent run `./bin/tla-kit --help` (in this repo) or
   `python3 -I tools/tla/kit.py --help` (in a repo initialized with `init`).
3. Keep repo-specific checks in `.agents/skills/verify-<area>/SKILL.md` so cold
   sessions discover covered files and exact `python3 -I tools/tla/...`
   commands automatically.

## What Is CI-Verified vs Manual

Be clear about what automated CI tests on every pull request versus what is
verified manually across agent clients:

- **CI-verified on every commit and PR**:
  - `python3 -I tools/tla/kit.py verify` (SHA-256-verified TLC runs, complete
    coverage, zero dead actions, strict anchor/drift checks, `tla.lock.json`
    integrity)
  - `python3 -I tools/tla/kit.py demo --example all` (verifies both fixed
    examples pass and mutated variants reproduce exact invariant violations and
    failing regression tests)
  - Skill script parity between `tools/tla/` and `skills/*/scripts/`
    (`kit.py sync-skills` / `verify-vendor`)
  - Workflow parity between `.github/workflows/tla.yml` and
    `templates/workflows/tla.yml`
  - Python unit/integration tests (`python3 -m unittest discover -s tests`) and
    lint (`ruff check .`)
- **Manual**:
  - Interactive skill discovery and multi-turn audit or maintenance sessions
    inside Claude Code, Codex, Antigravity, and Cursor clients.
