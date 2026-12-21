"""Deterministic property-based tests (with shrinking) for redactor.py.

Uses only the Python standard library so `proof-kit demo` works offline with zero
third-party installs, while demonstrating the exact invariants and shrinking loop
used with Hypothesis, fast-check, and Go testing.F.
"""

from __future__ import annotations

import os
import random
import unittest
from typing import Callable, List, Optional, Sequence, Tuple

from redactor import DEFAULT_MARKER, redact_secrets

ALPHABET = "abcxyz012_-:"
PINNED_EXAMPLES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    # Overlapping prefix secret where sequential replace leaks the suffix.
    ("auth=tok_tail ok", ("tok", "tok_tail")),
    # Partial overlap across two distinct tokens.
    ("hdr=abcdef end", ("abcd", "cdef")),
    # Empty secrets and duplicates must never crash or corrupt text.
    ("plain message", ("", "", "missing")),
    # Adjacent secrets touching end-to-end.
    ("xxaabbzz", ("aa", "bb")),
)


def _oracle_redact(text: str, secrets: Sequence[str], marker: str) -> str:
    """Independent character-bitmap reference oracle for span-union redaction."""
    if not text or not secrets:
        return text
    covered = [False] * len(text)
    for secret in secrets:
        if not secret or secret == marker:
            continue
        for idx in range(len(text) - len(secret) + 1):
            if text[idx : idx + len(secret)] == secret:
                for pos in range(idx, idx + len(secret)):
                    covered[pos] = True
    out: List[str] = []
    idx = 0
    while idx < len(text):
        if covered[idx]:
            out.append(marker)
            while idx < len(text) and covered[idx]:
                idx += 1
        else:
            out.append(text[idx])
            idx += 1
    return "".join(out)


def _check_invariants(text: str, secrets: Sequence[str]) -> Optional[str]:
    """Return a failure reason if any redaction invariant is violated, else None."""
    redacted = redact_secrets(text, secrets)

    # 1. No leak: every non-empty secret (not part of the marker) must vanish.
    for secret in secrets:
        if not secret or secret in DEFAULT_MARKER:
            continue
        if secret in redacted:
            return f"secret {secret!r} leaked in redacted output {redacted!r}"

    # 2. Order invariance: secret list order must never change redacted output.
    rev_redacted = redact_secrets(text, list(reversed(secrets)))
    if redacted != rev_redacted:
        return (
            f"order-dependent redaction: forward={redacted!r}, "
            f"reversed={rev_redacted!r}"
        )

    # 3. Span-union completeness (differential bitmap oracle): overlapping and
    #    adjacent secret spans must collapse cleanly without leaking tails.
    expected = _oracle_redact(text, secrets, DEFAULT_MARKER)
    if redacted != expected:
        return f"span-union mismatch: got={redacted!r}, expected={expected!r}"

    # 4. Idempotency: redacting already-redacted output must be a fixed point
    #    whenever no secret is a substring of the redaction marker.
    if all((not s or s not in DEFAULT_MARKER) for s in secrets):
        redacted_twice = redact_secrets(redacted, secrets)
        if redacted_twice != redacted:
            return f"not idempotent: first={redacted!r}, second={redacted_twice!r}"

    # 5. Non-interference: if no non-empty secret appears in text, output equals input.
    if all((not s or s == DEFAULT_MARKER or s not in text) for s in secrets):
        if redacted != text:
            return f"modified text with no matching secrets: {text!r} -> {redacted!r}"

    return None


def _generate_case(rng: random.Random) -> Tuple[str, List[str]]:
    """Generate a realistic input text and list of secrets (including overlaps)."""
    count = rng.randint(0, 4)
    secrets: List[str] = []
    for _ in range(count):
        if secrets and rng.random() < 0.45:
            base = rng.choice(secrets)
            if base and rng.random() < 0.5:
                # Prefix extension (triggers sequential-replace ordering bugs).
                ext = "".join(rng.choices(ALPHABET, k=rng.randint(1, 3)))
                secrets.append(base + ext)
            elif len(base) >= 2:
                # Partial overlap sharing suffix/prefix characters.
                cut = rng.randint(1, len(base) - 1)
                ext = "".join(rng.choices(ALPHABET, k=rng.randint(1, 3)))
                secrets.append(base[cut:] + ext)
            else:
                secrets.append("")
        else:
            length = rng.randint(0, 5)
            secrets.append("".join(rng.choices(ALPHABET, k=length)))

    chunks: List[str] = []
    for _ in range(rng.randint(0, 5)):
        if secrets and rng.random() < 0.6:
            chunks.append(rng.choice(secrets))
        else:
            chunks.append("".join(rng.choices(ALPHABET + " ", k=rng.randint(0, 4))))
    return "".join(chunks), secrets


def _shrink_counterexample(
    text: str,
    secrets: List[str],
    predicate: Callable[[str, Sequence[str]], Optional[str]],
) -> Tuple[str, List[str], str]:
    """Deterministically shrink a failing (text, secrets) counterexample."""
    best_text = text
    best_secrets = list(secrets)
    reason = predicate(best_text, best_secrets) or "invariant violated"

    improved = True
    while improved:
        improved = False
        # Try dropping redundant secrets first.
        for idx in range(len(best_secrets)):
            cand_secrets = best_secrets[:idx] + best_secrets[idx + 1 :]
            cand_reason = predicate(best_text, cand_secrets)
            if cand_reason is not None:
                best_secrets = cand_secrets
                reason = cand_reason
                improved = True
                break
        if improved:
            continue

        # Try trimming characters from text edges.
        if len(best_text) > 1:
            for cand_text in (best_text[1:], best_text[:-1]):
                cand_reason = predicate(cand_text, best_secrets)
                if cand_reason is not None:
                    best_text = cand_text
                    reason = cand_reason
                    improved = True
                    break
    return best_text, best_secrets, reason


class RedactorPropertyTests(unittest.TestCase):
    def test_pinned_regression_examples(self) -> None:
        for text, secrets in PINNED_EXAMPLES:
            with self.subTest(text=text, secrets=secrets):
                err = _check_invariants(text, secrets)
                self.assertIsNone(
                    err,
                    f"Pinned example failed for text={text!r}, secrets={secrets!r}: {err}",
                )

    def test_deterministic_property_suite_with_shrinking(self) -> None:
        seed = int(os.environ.get("PBT_SEED", "20261221"))
        max_examples = int(os.environ.get("PBT_MAX_EXAMPLES", "200"))
        rng = random.Random(seed)
        self.assertGreater(
            max_examples, 0, "Collection guard: max_examples must be > 0"
        )

        for _ in range(max_examples):
            text, secrets = _generate_case(rng)
            err = _check_invariants(text, secrets)
            if err is not None:
                min_text, min_secrets, min_err = _shrink_counterexample(
                    text, secrets, _check_invariants
                )
                self.fail(
                    f"Property failed (seed={seed})\n"
                    f"Minimal counterexample: text={min_text!r}, secrets={min_secrets!r}\n"
                    f"Output: {redact_secrets(min_text, min_secrets)!r}\n"
                    f"Violation: {min_err}"
                )


if __name__ == "__main__":
    unittest.main()
