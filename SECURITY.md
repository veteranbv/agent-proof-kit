# Security Policy

## Trust Boundary

Running TLA+ and property-based verification in CI executes pull-request-contributed specs, tests, and `.cfg` files inside the runner environment (including the TLC Java model checker `tla2tools.jar`). This kit treats PR inputs and repository files as untrusted data and isolates execution with the following defaults:

- **Minimal workflow permissions:** `templates/workflows/tla.yml`, `.github/workflows/tla.yml`, and `templates/workflows/property-explore.yml` set `permissions: {}` at the workflow level and grant only `contents: read` at the job level.
- **No persisted credentials or secrets:** Checkout uses `persist-credentials: false`, and verification jobs receive zero repository secrets.
- **No shared jar cache across pull requests:** Each workflow run downloads `tla2tools.jar` fresh rather than restoring a mutable cache across untrusted PRs.
- **Mandatory SHA-256 jar verification:** `run_tlc.py`, `statechart.py`, and `kit.py` verify the SHA-256 digest of `tla2tools.jar` against `tools/tla/tla2tools.lock.json` (or an explicit `--jar-sha256`) before starting Java. If the digest does not match, execution aborts with exit code `1`.
- **Isolated Python execution:** All documented commands and workflow steps run Python with `-I` (`python3 -I`) so working-directory files cannot hijack stdlib or module imports.
- **Declarative inputs only:** View files (`--view`), lockfiles (`tla.lock.json`, `tla2tools.lock.json`), and `.tla` source comments are parsed as data, never executed as Python or shell code.
- **Bounded runtime and paths:** TLC runs with bounded timeouts (`--timeout`), temporary working metadata directories, and repo-relative path traversal checks that reject symlinks and `..` escapes.

When evaluating untrusted pull requests locally, run `kit.py verify` in a disposable container or ephemeral CI runner rather than on a workstation holding production credentials.

## Supported Versions

| Version | Supported |
| --- | --- |
| 0.2.x | Yes |
| 0.1.x | Security fixes only |

## Reporting a Vulnerability

Please report security issues privately through GitHub Security Advisories:

https://github.com/veteranbv/agent-proof-kit/security/advisories

Include reproduction steps, the affected file or workflow, and the impact. Do not open public issues for unpatched vulnerabilities.
