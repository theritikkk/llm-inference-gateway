"""One definition of first sight, shared by the client and the report.

A request belongs to exactly one class:

* ``prewarmed_exact`` - its normalized prompt is in the set the arm was
  pre-warmed with.
* ``first_sight_paraphrase`` - its normalized prompt is not in the pre-warm
  set and this is the first request for that prompt in the arm.
* ``repeat_paraphrase`` - a later request for a non-prewarmed prompt.

Classification uses request start order, not completion order: a slow first
request must not be counted as a repeat just because a later request finished
first. The prompt is normalized with the gateway's own canonicalizer when it is
importable, so client and server agree on what "the same prompt" means.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

PREWARMED_EXACT = "prewarmed_exact"
FIRST_SIGHT_PARAPHRASE = "first_sight_paraphrase"
REPEAT_PARAPHRASE = "repeat_paraphrase"
CLASSES = (PREWARMED_EXACT, FIRST_SIGHT_PARAPHRASE, REPEAT_PARAPHRASE)

_FALLBACK_WS = re.compile(r"\s+")
_FALLBACK_PUNCT = re.compile(r"[^\w\s%+.\-]")


def normalize_prompt(text: str) -> str:
    """Normalize exactly as the gateway does.

    The import is intentionally inside the function: the report can run from a
    checkout where `src` is on the path, while a standalone client bundle may
    not have it. The fallback mirrors `gateway.cache.text.normalize`.
    """
    try:
        from gateway.cache.text import normalize

        return normalize(text)
    except Exception:  # noqa: BLE001 - fallback is deliberately dependency-free
        text = unicodedata.normalize("NFKC", text).lower().strip()
        text = _FALLBACK_PUNCT.sub(" ", text)
        return _FALLBACK_WS.sub(" ", text).strip()


def prompt_key(text: str) -> str:
    return hashlib.sha256(normalize_prompt(text).encode()).hexdigest()[:24]


def prewarm_key_set(prompts) -> set[str]:
    return {prompt_key(prompt) for prompt in prompts}


def classify_prompts(
    items: list[tuple[str, float | None]], prewarm_keys: set[str]
) -> list[str]:
    """Classify ``(prompt, start_offset_ms)`` pairs in input order.

    Ties on start time fall back to input order, which is the scheduling order
    the load generator used. The return list has one class per input item.
    """
    order = sorted(
        range(len(items)),
        key=lambda i: (float(items[i][1] or 0.0), i),
    )
    out = [FIRST_SIGHT_PARAPHRASE] * len(items)
    seen: set[str] = set(prewarm_keys)
    for index in order:
        key = prompt_key(items[index][0])
        if key in prewarm_keys:
            out[index] = PREWARMED_EXACT
        elif key in seen:
            out[index] = REPEAT_PARAPHRASE
        else:
            out[index] = FIRST_SIGHT_PARAPHRASE
            seen.add(key)
    return out
