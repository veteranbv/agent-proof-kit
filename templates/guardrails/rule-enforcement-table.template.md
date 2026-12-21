# Rule-to-Enforcement Table Template

Copy this table into your repository's `AGENTS.md` (or linked invariant doc)
and maintain it with the `correct` skill. When a prose-only rule repeats a
second time, upgrade it to a mechanical check in the same pull request.

| Rule | Layer | Enforced by | Failure-proof test |
| :--- | :--- | :--- | :--- |
| No secrets in logs or API errors | Property test | `tests/test_redactor_pbt.py` | `naive-sequential-replace` mutant |
| Covered state machines stay synced with TLA+ specs | Formal CI | `.github/workflows/tla.yml` (`tools/tla/kit.py verify`) | Code-only PR exits `2` |
| Every tracked workflow pins third-party actions by full SHA | CI hygiene | `tests/test_repo_hygiene.py` | Unpinned `@v4` tag fails test |
