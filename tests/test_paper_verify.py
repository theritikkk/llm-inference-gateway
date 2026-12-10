"""bench.paper.verify: verdict parsing and arm scoring (no model calls)."""

import pytest

from bench.paper.verify import candidate, parse_verdict, score_arm, summarize


def row(idx, label, sim, guard=None, exact=False, split="test"):
    return {
        "idx": idx,
        "label": label,
        "similarity": sim,
        "guard": guard,
        "exact": exact,
        "split": split,
        "a": "a",
        "b": "b",
    }


@pytest.mark.parametrize(
    ("text", "want"),
    [("YES", True), (" no.", False), ("Yes, they match", True), ("maybe", None), ("", None)],
)
def test_parse_verdict(text, want):
    assert parse_verdict(text) is want


def test_candidate_floor_and_split():
    assert candidate(row(1, True, 0.81), 0.80)
    assert not candidate(row(1, True, 0.79), 0.80)
    assert candidate(row(1, True, 0.1, exact=True), 0.80)
    assert not candidate(row(1, True, 0.99, split="dev"), 0.80)


ROWS = [
    row(1, True, 0.95),  # true paraphrase, verifier says yes
    row(2, False, 0.90),  # false hit, verifier says no -> fixed
    row(3, True, 0.88),  # true paraphrase, verifier says no -> broken
    row(4, False, 0.86, guard="negation"),  # guard already rejects
    row(5, True, 0.50),  # below threshold: miss either way
    row(6, False, 0.20, exact=True),  # exact match always served, never verified
]
VERDICTS = {1: True, 2: False, 3: False, 4: True, 5: True}


def test_score_arm_similarity_vs_verify():
    sim = score_arm(ROWS, VERDICTS, 0.84, verify=False)
    assert (sim["tp"], sim["fp"], sim["fn"], sim["tn"]) == (2, 2, 1, 1)
    ver = score_arm(ROWS, VERDICTS, 0.84, verify=True)
    assert (ver["tp"], ver["fp"], ver["fn"], ver["tn"]) == (1, 1, 2, 2)
    assert ver["false_hit_rate"] == pytest.approx(0.5)


def test_unparseable_verdict_fails_closed():
    s = score_arm([row(1, True, 0.95)], {1: None}, 0.84, verify=True)
    assert s["tp"] == 0 and s["fn"] == 1


def test_summarize_mcnemar_counts():
    s = summarize(ROWS, VERDICTS, [10.0, 20.0, 30.0])
    assert s["mcnemar_at_0.84"]["fixed"] == 1 and s["mcnemar_at_0.84"]["broke"] == 1
    assert s["latency_ms"]["p50"] == 20.0
    assert s["unparseable"] == 0
