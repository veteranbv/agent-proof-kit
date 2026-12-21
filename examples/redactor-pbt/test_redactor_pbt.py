"""Deterministic property-based tests (with shrinking) for redactor.py.

Uses only the Python standard library so `proof-kit demo` works offline with zero
third-party installs, while demonstrating the exact invariants, class-preserving
shrinking loop, and mutant-kill checks used with Hypothesis, fast-check, and Go
testing.F.

Domain contract:
    Secrets and the redaction marker (`[REDACTED]`) must use disjoint alphabets
    so inserting `[REDACTED]` cannot synthesize a new secret match across the
    marker boundary (see `test_marker_boundary_contract`).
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


def _covered_mask(text: str, secrets: Sequence[str], marker: str) -> List[bool]:
    """Return a boolean mask marking every character covered by an original secret span."""
    covered = [False] * len(text)
    for secret in secrets:
        if not secret or secret == marker:
            continue
        for idx in range(len(text) - len(secret) + 1):
            if text[idx : idx + len(secret)] == secret:
                for pos in range(idx, idx + len(secret)):
                    covered[pos] = True
    return covered


def _oracle_redact(text: str, secrets: Sequence[str], marker: str) -> str:
    """Independent character-bitmap reference oracle for span-union redaction."""
    if not text or not secrets:
        return text
    covered = _covered_mask(text, secrets, marker)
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


def _check_no_secret_bytes_leak(text: str, secrets: Sequence[str]) -> Optional[str]:
    """Check that zero characters covered by any secret survive unmasked in output.

    Assumes secrets and DEFAULT_MARKER are disjoint so marker bytes never collide
    with secret bytes.
    """
    redacted = redact_secrets(text, secrets)
    covered = _covered_mask(text, secrets, DEFAULT_MARKER)
    expected_non_secret = "".join(ch for idx, ch in enumerate(text) if not covered[idx])
    remaining = redacted.replace(DEFAULT_MARKER, "")
    if remaining != expected_non_secret:
        return (
            f"secret bytes leaked past redaction: remaining={remaining!r}, "
            f"expected_non_secret={expected_non_secret!r} (output={redacted!r})"
        )
    return None


def _check_structural_invariants(text: str, secrets: Sequence[str]) -> Optional[str]:
    """Check order invariance, span-union collapse, idempotency, and non-interference."""
    redacted = redact_secrets(text, secrets)

    # 1. Order invariance: secret list order must never change redacted output.
    rev_redacted = redact_secrets(text, list(reversed(secrets)))
    if redacted != rev_redacted:
        return (
            f"order-dependent redaction: forward={redacted!r}, "
            f"reversed={rev_redacted!r}"
        )

    # 2. Span-union completeness (differential bitmap oracle): overlapping and
    #    adjacent secret spans collapse cleanly to one marker per contiguous run.
    expected = _oracle_redact(text, secrets, DEFAULT_MARKER)
    if redacted != expected:
        return f"span-union mismatch: got={redacted!r}, expected={expected!r}"

    # 3. Idempotency (for secrets disjoint from marker boundaries).
    marker_chars = set(DEFAULT_MARKER)
    if all((not s or not (set(s) & marker_chars)) for s in secrets):
        redacted_twice = redact_secrets(redacted, secrets)
        if redacted_twice != redacted:
            return f"not idempotent: first={redacted!r}, second={redacted_twice!r}"

    # 4. Non-interference: if no non-empty secret appears in text, output equals input.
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


def _violation_class(reason: str) -> str:
    return reason.split(":", 1)[0].strip()


def _shrink_counterexample(
    text: str,
    secrets: List[str],
    predicate: Callable[[str, Sequence[str]], Optional[str]],
) -> Tuple[str, List[str], str]:
    """Deterministically shrink a failing (text, secrets) pair within the same failure class."""
    best_text = text
    best_secrets = list(secrets)
    reason = predicate(best_text, best_secrets) or "invariant violated"
    target_class = _violation_class(reason)

    def _same_failure(cand_text: str, cand_secrets: Sequence[str]) -> Optional[str]:
        cand_reason = predicate(cand_text, cand_secrets)
        if cand_reason is not None and _violation_class(cand_reason) == target_class:
            return cand_reason
        return None

    improved = True
    while improved:
        improved = False
        # 1. Try dropping redundant secrets.
        for idx in range(len(best_secrets)):
            cand_secrets = best_secrets[:idx] + best_secrets[idx + 1 :]
            cand_reason = _same_failure(best_text, cand_secrets)
            if cand_reason is not None:
                best_secrets = cand_secrets
                reason = cand_reason
                improved = True
                break
        if improved:
            continue

        # 2. Try trimming characters from text edges.
        if len(best_text) > 1:
            for cand_text in (best_text[1:], best_text[:-1]):
                cand_reason = _same_failure(cand_text, best_secrets)
                if cand_reason is not None:
                    best_text = cand_text
                    reason = cand_reason
                    improved = True
                    break
        if improved:
            continue

        # 3. Try shortening individual secrets from either end.
        for idx, secret in enumerate(best_secrets):
            if len(secret) <= 1:
                continue
            for shortened in (secret[1:], secret[:-1]):
                cand_secrets = list(best_secrets)
                cand_secrets[idx] = shortened
                cand_reason = _same_failure(best_text, cand_secrets)
                if cand_reason is not None:
                    best_secrets = cand_secrets
                    reason = cand_reason
                    improved = True
                    break
            if improved:
                break

    return best_text, best_secrets, reason


def _read_seed_and_budget() -> Tuple[int, int]:
    raw_seed = os.environ.get("PBT_SEED")
    seed = 20261221 if raw_seed is None else int(raw_seed)
    raw_max = os.environ.get("PBT_MAX_EXAMPLES")
    max_examples = 200 if raw_max is None else int(raw_max)
    if max_examples <= 0:
        raise ValueError(f"PBT_MAX_EXAMPLES must be > 0, got {max_examples}")
    return seed, max_examples


class RedactorPropertyTests(unittest.TestCase):
    def test_pinned_regression_examples(self) -> None:
        for text, secrets in PINNED_EXAMPLES:
            with self.subTest(text=text, secrets=secrets):
                leak_err = _check_no_secret_bytes_leak(text, secrets)
                self.assertIsNone(
                    leak_err,
                    f"Pinned example failed for text={text!r}, secrets={secrets!r}: {leak_err}",
                )
                struct_err = _check_structural_invariants(text, secrets)
                self.assertIsNone(
                    struct_err,
                    f"Pinned example failed for text={text!r}, secrets={secrets!r}: {struct_err}",
                )

    def test_marker_boundary_contract(self) -> None:
        """Pin the boundary case showing why secrets and marker alphabets must be disjoint.

        Replacing 'x' in 'ax' with '[REDACTED]' produces 'a[REDACTED]'. If another
        secret 'a[' shares the '[' character with the marker, a second pass matches
        'a[' across the marker boundary and breaks idempotency. Keeping the marker
        disjoint from the secret alphabet prevents synthetic boundary matches.
        """
        first = redact_secrets("ax", ["x", "a["])
        self.assertEqual(first, "a[REDACTED]")
        second = redact_secrets(first, ["x", "a["])
        self.assertEqual(second, "[REDACTED]REDACTED]")

    def test_property_no_secret_bytes_leak(self) -> None:
        seed, max_examples = _read_seed_and_budget()
        rng = random.Random(seed)
        executed = 0

        for _ in range(max_examples):
            text, secrets = _generate_case(rng)
            executed += 1
            err = _check_no_secret_bytes_leak(text, secrets)
            if err is not None:
                shrunk_text, shrunk_secrets, shrunk_err = _shrink_counterexample(
                    text, secrets, _check_no_secret_bytes_leak
                )
                self.fail(
                    f"Property failed (seed={seed}, executed={executed})\n"
                    f"Shrunk counterexample: text={shrunk_text!r}, secrets={shrunk_secrets!r}\n"
                    f"Output: {redact_secrets(shrunk_text, shrunk_secrets)!r}\n"
                    f"Violation: {shrunk_err}"
                )
        self.assertEqual(executed, max_examples)

    def test_property_order_invariance_and_idempotency(self) -> None:
        seed, max_examples = _read_seed_and_budget()
        rng = random.Random(seed)
        executed = 0

        for _ in range(max_examples):
            text, secrets = _generate_case(rng)
            executed += 1
            err = _check_structural_invariants(text, secrets)
            if err is not None:
                shrunk_text, shrunk_secrets, shrunk_err = _shrink_counterexample(
                    text, secrets, _check_structural_invariants
                )
                self.fail(
                    f"Property failed (seed={seed}, executed={executed})\n"
                    f"Shrunk counterexample: text={shrunk_text!r}, secrets={shrunk_secrets!r}\n"
                    f"Output: {redact_secrets(shrunk_text, shrunk_secrets)!r}\n"
                    f"Violation: {shrunk_err}"
                )
        self.assertEqual(executed, max_examples)


if __name__ == "__main__":
    unittest.main()
