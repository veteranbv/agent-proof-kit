# Redactor Property-Based Testing Example

A compact, real-world demonstration of Layer 2 (deterministic property-based
testing and mutant-kill proof) with zero external runtime dependencies.

## The Bug Class

A naive secret redactor loops over secrets and calls `text.replace(secret, "[REDACTED]")`.
When one secret is a prefix of another (for example `("tok", "tok_tail")`) or
two secrets overlap (`("abcd", "cdef")` inside `"abcdef"`), sequential
replacement masks the shorter secret first and leaves the trailing secret
characters exposed (`"[REDACTED]_tail"`).

## Properties Verified

`test_redactor_pbt.py` checks five invariants across 200 deterministic generated
cases (plus pinned regression examples) over a secret alphabet disjoint from
the `[REDACTED]` marker characters:

1. **No leaked secret characters:** Zero characters covered by any original
   secret span survive unmasked in the output (catches overlapping-prefix tail
   leaks, not just whole-secret matches).
2. **Order invariance:** Reversing the secret list produces the exact same output.
3. **Span-union completeness (differential oracle):** Overlapping and adjacent
   secret spans match an independent character-bitmap reference oracle,
   collapsing contiguous covered spans to one `[REDACTED]` marker.
4. **Idempotency (disjoint marker domain):** `redact_secrets(redact_secrets(text, s), s) == redact_secrets(text, s)`
   when secrets do not share characters with `[REDACTED]` (the boundary case
   `("ax", ["x", "a["])` is pinned explicitly in `test_marker_boundary_contract`).
5. **Non-interference:** Text containing none of the secrets is returned unchanged.

## Run It

```sh
./bin/proof-kit demo --example redactor-pbt --broken
```

Watch the baseline pass, the `naive-sequential-replace` mutant fail both
generated property suites (with zero test errors), and the class-preserving
shrinker reduce the secret-tail leak to a compact counterexample.
