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
_NEGATIONS = re.compile(r"\b(not|never|no|without|except|cannot|can't|don't|doesn't|isn't|won't)\b")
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
        import orjson

        parts.append(orjson.dumps(tools, option=orjson.OPT_SORT_KEYS).decode())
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
        if (a_re.search(query) and b_re.search(candidate)) or (
            b_re.search(query) and a_re.search(candidate)
        ):
            return "antonym_mismatch"
    return None


def flight_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]
