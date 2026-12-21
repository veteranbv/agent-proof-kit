"""Starter template for deterministic Python Hypothesis property tests.

Copy into your repository's tests/ directory, replace `your_module` with your
real boundary function (parser, serializer, redactor, validator, or merge),
and verify each property kills a temporary 1-line mutant before committing.
"""

from __future__ import annotations

import os

import hypothesis
from hypothesis import example, given, settings
from hypothesis import strategies as st

# Deterministic PR CI profile ($0 extra infra, zero flakes) + weekly explore profile.
settings.register_profile(
    "ci",
    derandomize=True,
    database=None,
    deadline=None,
    print_blob=True,
    max_examples=100,
)
settings.register_profile(
    "explore",
    derandomize=False,
    database=None,
    deadline=None,
    print_blob=True,
    max_examples=500,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

# Fail loudly if Hypothesis was replaced or stripped.
assert hasattr(hypothesis, "given")


def normalize_token(raw: str) -> str:
    """Replace this placeholder with your real parser/normalizer import."""
    return " ".join(raw.strip().lower().split())


@example("  Foo   BAR \t baz  ")
@given(st.text(max_size=128))
def test_normalize_is_idempotent(raw: str) -> None:
    once = normalize_token(raw)
    twice = normalize_token(once)
    assert twice == once
