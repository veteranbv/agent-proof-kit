"""Starter template for deterministic Python Hypothesis property tests.

Copy into your repository's tests/ directory (for example
`tests/test_properties_template.py` or `tests/test_<module>_properties.py`),
replace `normalize_token` with your real boundary function (parser, serializer,
redactor, validator, or merge), and prove each property kills a 1-line mutant
before committing.

Run deterministically in PR CI:
    pytest -q tests/test_*properties*.py

Run weekly rotating-seed exploration:
    HYPOTHESIS_PROFILE=explore PBT_SEED=202651355 pytest -q tests/test_*properties*.py
"""

from __future__ import annotations

import os
from typing import Callable, TypeVar

import hypothesis
from hypothesis import example, given, seed, settings
from hypothesis import strategies as st

F = TypeVar("F", bound=Callable[..., None])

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


def _maybe_seed(fn: F) -> F:
    """Apply PBT_SEED when provided (for example by property-explore.yml)."""
    raw_seed = os.environ.get("PBT_SEED")
    if raw_seed is not None:
        return seed(int(raw_seed))(fn)
    return fn


def normalize_token(raw: str) -> str:
    """Replace this placeholder with your real parser/normalizer import."""
    return " ".join(raw.strip().lower().split())


@_maybe_seed
@example("  Foo   BAR \t baz  ")
@given(st.text(max_size=128))
def test_normalize_is_idempotent(raw: str) -> None:
    once = normalize_token(raw)
    twice = normalize_token(once)
    assert twice == once
