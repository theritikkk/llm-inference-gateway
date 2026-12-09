"""Property-based tests for prompt normalization and the cache guards.

The guards decide whether a near-duplicate may be served a cached answer, so
they must hold for every input, not only for the examples in test_text.py.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gateway.cache.text import _ANTONYMS, guard_reason, has_negation, normalize

words = st.text(alphabet=st.characters(categories=["L", "N", "Zs", "P"]), max_size=80)
plain_words = st.lists(
    st.sampled_from(
        ["how", "does", "redis", "cache", "work", "the", "rate", "limiter", "why", "keys", "a"]
    ),
    min_size=1,
    max_size=12,
).map(" ".join)


@given(words)
def test_normalize_is_idempotent(text):
    once = normalize(text)
    assert normalize(once) == once


@given(words)
def test_normalize_ignores_case_and_trailing_whitespace(text):
    assert normalize(text.upper() + "  \t") == normalize(text.lower()) or not text.isascii()


@given(words)
def test_a_prompt_always_matches_itself(text):
    t = normalize(text)
    assert guard_reason(t, t) is None


@given(words, words)
def test_guards_are_symmetric(a, b):
    a, b = normalize(a), normalize(b)
    assert (guard_reason(a, b) is None) == (guard_reason(b, a) is None)


@given(plain_words, st.integers(0, 10_000), st.integers(0, 10_000))
def test_different_numbers_never_match(base, x, y):
    if x == y:
        return
    q, c = normalize(f"{base} p{x}"), normalize(f"{base} p{y}")
    assert guard_reason(q, c) == "numeric_mismatch"


@given(plain_words)
def test_negations_including_contractions_are_caught(base):
    plain = normalize(f"{base} {base}")
    for neg in ["not", "never", "doesn't", "don't", "can't", "isn't", "won't", "cannot", "without"]:
        q = normalize(f"{base} {neg} {base}")
        assert has_negation(q), neg
        assert guard_reason(q, plain) is not None, neg


@settings(max_examples=50)
@given(plain_words)
def test_antonyms_reject_opposites_but_not_identical_usage(base):
    for a, b in _ANTONYMS:
        assert guard_reason(normalize(f"{a} {base}"), normalize(f"{b} {base}")) == (
            "antonym_mismatch"
        )
        both = guard_reason(normalize(f"{a} or {b} {base}"), normalize(f"{a} or {b} the {base}"))
        assert both is None, (a, b)


@pytest.mark.parametrize(
    ("query", "candidate", "expected"),
    [
        ("Why doesn't Redis evict keys?", "Why does Redis evict keys?", "negation_mismatch"),
        ("Why can't I enable TLS?", "Why can I enable TLS?", "negation_mismatch"),
        ("Why doesnt it scale", "Why does it scale", "negation_mismatch"),
        ("How do I enable or disable caching?", "how to enable or disable caching", None),
        ("enable caching", "disable caching", "antonym_mismatch"),
        ("p95 latency", "p99 latency", "numeric_mismatch"),
    ],
)
def test_guard_examples(query, candidate, expected):
    assert guard_reason(normalize(query), normalize(candidate)) == expected
