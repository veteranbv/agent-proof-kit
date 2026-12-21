# Feature Map Template

Copy into `.agents/skills/verify-<app>/features/README.md` and replace every
placeholder with real repository paths, commands, and user-POV journeys.

## Features

| Feature | Surface | File |
| :--- | :--- | :--- |
| `<feature-1>` | CLI / Web / API | `<feature-1>.md` |

## Per-Feature File Skeleton

Each feature file in `features/<feature>.md` must include these four sections:

```markdown
# <Feature Name>

## Sub-features
- Concrete user-visible behaviors covered by this feature.

## How to get to it (user POV)
- Exact route, command, or screen starting from a cold isolated instance.

## Driving it with <harness>
- Exact reproducible command, selectors, expected exit code, and proof artifacts.

## Gotchas
- Real preconditions, timing notes, or external-boundary constraints.
```
