"""bench.paper.lmsys: scrubbing, filtering and the nearest-earlier replay."""

import numpy as np
import pytest

from bench.paper.lmsys import first_user_turn, keep, nearest_earlier, scrub, summarize


def test_scrub_removes_contact_details_and_keys():
    s = scrub("mail me at a.b@example.com or +1 (555) 123-4567, key sk-abcdefghijklmnop1234")
    assert "<email>" in s and "<phone>" in s and "<key>" in s
    assert "example.com" not in s and "abcdefghijklmnop" not in s


def test_first_user_turn_and_keep():
    conv = [{"role": "system", "content": "x"}, {"role": "user", "content": "hello there, how?"}]
    assert first_user_turn(conv) == "hello there, how?"
    row = {"language": "English", "openai_moderation": [{"flagged": False}]}
    assert keep(row, "hello there, how?")
    assert not keep({**row, "language": "German"}, "hello there, how?")
    assert not keep({**row, "openai_moderation": [{"flagged": True}]}, "hello there, how?")
    assert not keep(row, "short")


def test_nearest_earlier_only_looks_back():
    v = np.array([[1, 0], [0, 1], [1, 0], [0.6, 0.8]], dtype=np.float32)
    best, arg = nearest_earlier(v, block=2)
    assert best[0] == -1 and arg[0] == -1
    assert best[1] == pytest.approx(0.0)
    assert best[2] == pytest.approx(1.0) and arg[2] == 0
    assert best[3] == pytest.approx(0.8) and arg[3] == 1


def test_summarize_separates_exact_from_paraphrase():
    best = np.array([-1, 0.5, 0.99, 0.9], dtype=np.float32)
    exact = np.array([False, False, True, False])
    s = summarize(best, exact)
    assert s["exact_repeat"] == 1
    at = s["at_threshold"]["0.88"]
    assert at["hit_rate"] == pytest.approx(0.5)
    assert at["paraphrase_only_rate"] == pytest.approx(0.25)
