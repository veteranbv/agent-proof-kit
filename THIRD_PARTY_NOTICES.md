# Third-Party Notices

This repository builds on and interoperates with the following open-source projects.

## pstack

- Upstream: https://github.com/cursor/plugins/tree/main/pstack
- License: MIT License
- Copyright: `Copyright (c) 2026 Lauren Tan`

The following eight skills in `agent-proof-kit` were adapted from `pstack`:

- `skills/statechart/SKILL.md` (adapted from `pstack/skills/statechart`)
- `skills/create-formal-verification-skill/SKILL.md` (adapted from `pstack/skills/create-formal-verification-skill`)
- `skills/maintain-formal-verification-skill/SKILL.md` (adapted from `pstack/skills/maintain-formal-verification-skill`)
- `skills/state-machine-audit/SKILL.md` (selected workflow headings and verification principles adapted from `pstack`)
- `skills/create-verification-skill/SKILL.md` (adapted from `pstack/skills/create-verification-skill`)
- `skills/maintain-verification-skill/SKILL.md` (adapted from `pstack/skills/maintain-verification-skill`)
- `skills/correct/SKILL.md` (adapted from `pstack/skills/correct`)
- `skills/blast-radius/SKILL.md` (adapted from `pstack/skills/blast-radius`)

`skills/property-based-testing/SKILL.md`, `skills/hardening-blitz/SKILL.md`, the Python toolchain under `tools/tla/`, the runnable examples under `examples/`, and the starter templates under `templates/` are original MIT-licensed work by `agent-proof-kit` contributors.

```text
MIT License

Copyright (c) 2026 Lauren Tan

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## TLA+ Toolbox / TLC (`tla2tools.jar`)

- Upstream: https://github.com/tlaplus/tlaplus
- License: MIT License

`tla2tools.jar` is never redistributed in this repository. At runtime, `kit.py doctor --fetch` and the CI workflow download the pinned upstream release directly and verify its SHA-256 digest against `tools/tla/tla2tools.lock.json` before invoking Java.
