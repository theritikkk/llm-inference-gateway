"""The committed benchmark corpus matches its generator and stays well formed."""

from __future__ import annotations

import json
from collections import Counter

from bench.corpus import GROUPS, iter_requests
from bench.real_model import CORPUS


def test_committed_corpus_matches_generator():
    committed = [json.loads(line) for line in CORPUS.read_text().splitlines() if line.strip()]
    assert committed == iter_requests()


def test_corpus_shape():
    rows = iter_requests()
    assert len(GROUPS) == 40
    assert len(rows) == 160
    assert len({r["id"] for r in rows}) == 160
    per_group = Counter(r["group"] for r in rows)
    assert set(per_group.values()) == {4}
    assert len({r["prompt"] for r in rows}) == 160  # no duplicate prompt text
    groups = {g.id for g in GROUPS}
    for g in GROUPS:
        assert g.hard_negative_of is None or g.hard_negative_of in groups
