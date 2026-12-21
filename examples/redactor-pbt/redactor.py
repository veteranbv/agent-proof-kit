"""Span-merging secret redactor example for deterministic property-based testing."""

from __future__ import annotations

from typing import List, Sequence, Tuple

DEFAULT_MARKER = "[REDACTED]"


def _find_secret_spans(text: str, secrets: Sequence[str]) -> List[Tuple[int, int]]:
    """Return sorted, merged [start, end) character spans covering all secret occurrences."""
    raw_spans: List[Tuple[int, int]] = []
    for secret in secrets:
        if not secret:
            continue
        start = 0
        while True:
            idx = text.find(secret, start)
            if idx == -1:
                break
            raw_spans.append((idx, idx + len(secret)))
            start = idx + 1

    if not raw_spans:
        return []

    raw_spans.sort(key=lambda span: (span[0], span[1]))
    merged: List[Tuple[int, int]] = [raw_spans[0]]
    for span_start, span_end in raw_spans[1:]:
        prev_start, prev_end = merged[-1]
        if span_start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, span_end))
        else:
            merged.append((span_start, span_end))
    return merged


def redact_secrets(
    text: str,
    secrets: Sequence[str],
    marker: str = DEFAULT_MARKER,
) -> str:
    """Mask every non-empty secret in text, merging overlapping spans cleanly."""
    if not text or not secrets:
        return text

    # Do not treat the marker itself as a secret that needs re-masking.
    effective_secrets = [s for s in secrets if s and s != marker]
    spans = _find_secret_spans(text, effective_secrets)
    if not spans:
        return text

    parts: List[str] = []
    cursor = 0
    for span_start, span_end in spans:
        parts.append(text[cursor:span_start])
        parts.append(marker)
        cursor = span_end
    parts.append(text[cursor:])
    return "".join(parts)
