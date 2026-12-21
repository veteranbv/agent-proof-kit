# Redactor Property-Based Testing Example

A compact, real-world demonstration of Layer 2 (deterministic property-based
testing and mutant-kill proof) with zero external runtime dependencies.

## The Bug Class

A naive secret redactor loops over secrets and calls `text.replace(secret, "[REDACTED]")`.
When one secret is a prefix of another (for example `("tok", "tok_tail")`) or
two secrets overlap (`("abcd", "cdef")` inside `"abcdef"`), sequential
replacement masks the shorter secret first and leaves the trailing fragment
exposed (`"[REDACTED]_tail"`).

## Properties Verified

`test_redactor_pbt.py` checks five invariants across 200 deterministic generated
cases plus pinned regression examples:

1. **No secret leaks:** Every non-empty secret vanishes from the redacted output.
2. **Order invariance:** Reversing the secret list produces the exact same output.
3. **Span-union completeness (differential oracle):** Overlapping and adjacent
   secret spans match an independent character-bitmap reference oracle with no
   leaked tails.
4. **Idempotency:** `redact_secrets(redact_secrets(text, s), s) == redact_secrets(text, s)`.
5. **Non-interference:** Text containing none of the secrets is returned unchanged.

## Run It

```sh
./bin/proof-kit demo --example redactor-pbt --broken
```

Watch the baseline pass, the `naive-sequential-replace` mutant get caught, and
the shrinker reduce the failure to a minimal counterexample.
