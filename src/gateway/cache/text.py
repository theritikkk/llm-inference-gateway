"""Prompt canonicalization and the cheap guards that catch real collisions.

Numbers (p95 vs p99, 429 vs 503) and negations are exactly where embedding
similarity is weakest. We never let a near-duplicate hit survive a mismatch in
either. This is deliberately conservative: a miss costs latency, a wrong hit
costs correctness.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s%+.\-]")
_NUM = re.compile(r"\d+(?:[.,]\d+)*%?")
# Prompts are normalized before the guards run, and normalize() turns "doesn't"
# into "doesn t", so contractions are matched with the apostrophe optional.
_NEGATIONS = re.compile(
    r"\b(?:not|never|no|nor|without|except|cannot)\b"
    r"|\b(?:can|don|doesn|didn|isn|aren|wasn|weren|won|wouldn|shouldn|couldn|"
    r"hasn|haven|hadn|mustn|needn)\s?'?\s?t\b"
)
_ANTONYMS = (
    ("enable", "disable"),
    ("increase", "decrease"),
    ("before", "after"),
    ("allow", "block"),
    ("start", "stop"),
    ("add", "remove"),
    ("include", "exclude"),
    ("push", "pull"),
    ("read", "write"),
    ("valid", "invalid"),
    ("encrypt", "decrypt"),
    ("stateless", "stateful"),
)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().strip()
    text = _PUNCT.sub(" ", text)
    return _WS.sub(" ", text).strip()


def conversation_text(messages: list) -> str:
    """Only user/assistant turns; system prompts live in the namespace.

    A 2k-token system prompt would otherwise dominate every embedding and make
    unrelated requests look identical.
    """
    parts: list[str] = []
    for msg in messages:
        if getattr(msg, "role", None) in {"user", "assistant"}:
            text = msg.text().strip()
            if text:
                parts.append(f"{msg.role}: {text}")
    return normalize("\n".join(parts))


def system_fingerprint(messages: list, tools: list | None) -> str:
    parts = [m.text() for m in messages if getattr(m, "role", None) in {"system", "developer"}]
    if tools:
        from .. import jsonutil

        parts.append(jsonutil.dumps_stable(tools, sort_keys=True).decode())
    blob = "\x00".join(parts).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def is_single_turn(messages: list) -> bool:
    return sum(1 for m in messages if getattr(m, "role", None) == "user") <= 1


def numeric_signature(text: str) -> tuple[str, ...]:
    return tuple(sorted(set(_NUM.findall(text))))


def has_negation(text: str) -> bool:
    return bool(_NEGATIONS.search(text))


def guard_reason(query: str, candidate: str) -> str | None:
    """Return a rejection reason, or None if the pair is safe to serve."""
    q_nums, c_nums = numeric_signature(query), numeric_signature(candidate)
    if q_nums != c_nums and (q_nums or c_nums):
        return "numeric_mismatch"
    if has_negation(query) != has_negation(candidate):
        return "negation_mismatch"
    for a, b in _ANTONYMS:
        a_re, b_re = re.compile(rf"\b{a}\b"), re.compile(rf"\b{b}\b")
        q = (bool(a_re.search(query)), bool(b_re.search(query)))
        c = (bool(a_re.search(candidate)), bool(b_re.search(candidate)))
        # Reject only when the two sides use the pair differently. A prompt
        # that mentions both ("enable or disable X") must still match itself.
        if q != c and ((q[0] and c[1]) or (q[1] and c[0])):
            return "antonym_mismatch"
    return None


def flight_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]
