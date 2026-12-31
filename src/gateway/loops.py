"""Spot an answer that has fallen into a repetition loop while it streams.

Ollama stops some loops itself ("token repeat limit reached"), but most run on
until max_tokens and end as an ordinary cut-off answer that wastes every token
after the loop began. The gateway looks at the end of the text so far: if one
short piece (a word, a phrase, a line) repeats back to back many times over a
long stretch, the answer is stopped there and reported as a loop.

Repetition the user asked for is left alone: when the repeated piece occurs in
the prompt and the prompt asks for repetition ("write hello 20 times", "repeat
..."), or when the client turns the check off (header x-gateway-loop-check: 0).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SPACE = re.compile(r"\s+")
_ALNUM = re.compile(r"[0-9a-z]")
_DIGITS = re.compile(r"\d+")
_ASKS_REPETITION = re.compile(
    r"\b(repeat\w*|again|times|copies|over and over)\b|\d+\s*(x|\u00d7)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Loop:
    unit: str  # the repeated piece (normalised: lower case, single spaces)
    repeats: int  # back-to-back copies at the end of the text
    span: int  # characters those copies cover


def normalise(text: str) -> str:
    return _SPACE.sub(" ", text.lower())


def _ends_in_repeats(tail: str, lo: int, hi: int, min_repeats: int, min_span: int) -> Loop | None:
    n = len(tail)
    for p in range(lo, min(hi, n // min_repeats) + 1):
        unit = tail[n - p :]
        k = 1
        while (k + 1) * p <= n and tail[n - (k + 1) * p : n - k * p] == unit:
            k += 1
        if k >= min_repeats and k * p >= min_span and _ALNUM.search(unit):
            return Loop(unit=unit, repeats=k, span=k * p)  # the shortest period
    return None


def find_loop(
    text: str,
    *,
    min_repeats: int = 8,
    min_span: int = 300,
    max_unit: int = 120,
    window: int = 3000,
    long_unit: int = 400,
    long_repeats: int = 5,
    long_span: int = 600,
) -> Loop | None:
    """The loop the text ends in, or None.

    For each piece length up to max_unit, counts how many copies of the text's
    last piece sit back to back at its end. A loop needs min_repeats copies
    covering min_span characters, and a piece with a letter or digit in it (so
    a long rule of dashes or a run of blank lines does not count).

    A second pass looks for longer pieces (up to long_unit characters, at least
    long_repeats copies over long_span) with every run of digits read as the
    same number, so that a numbered list repeating one item ("37. Rate
    limiting ... 38. Rate limiting ...") counts as the loop it is.
    """
    tail = normalise(text[-window:])
    if len(tail) < min_span:
        return None
    found = _ends_in_repeats(tail, 1, max_unit, min_repeats, min_span)
    if found is None and long_unit > max_unit:
        flat = _DIGITS.sub("0", tail)
        if len(flat) >= long_span:
            found = _ends_in_repeats(flat, max_unit + 1, long_unit, long_repeats, long_span)
    return found


def asked_for(loop: Loop, prompt: str) -> bool:
    """The user asked for this repetition: the repeated piece occurs in the
    prompt and the prompt asks for something to be repeated. The text may stop
    mid-piece ("llo he" for "hello "), so every rotation of the piece counts."""
    p = normalise(prompt)
    if not _ASKS_REPETITION.search(p):
        return False
    u = loop.unit
    for i in range(len(u)):
        piece = (u[i:] + u[:i]).strip()
        if len(piece) >= 2 and piece in p:
            return True
    return False


class LoopWatch:
    """Fed the streamed text piece by piece; checks every `every` characters."""

    def __init__(self, prompt: str, *, every: int = 64, **limits: int) -> None:
        self.prompt = prompt
        self.every = every
        self.limits = limits
        self._parts: list[str] = []
        self._size = 0
        self._next = every
        self.found: Loop | None = None

    def feed(self, piece: str) -> Loop | None:
        if not piece or self.found is not None:
            return self.found
        self._parts.append(piece)
        self._size += len(piece)
        if self._size < self._next:
            return None
        self._next = self._size + self.every
        text = "".join(self._parts)
        self._parts = [text[-4000:]]
        loop = find_loop(text, **self.limits)
        if loop is not None and not asked_for(loop, self.prompt):
            self.found = loop
        return self.found
