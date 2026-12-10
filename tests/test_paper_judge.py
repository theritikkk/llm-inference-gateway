"""bench.paper.judge: parsing, item building, budgets, agreement, label page."""

import json

import pytest

from bench.paper import judge


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('{"verdict": "correct", "reason": "ok"}', "correct"),
        ('Sure: {"verdict": "Wrong", "reason": "x"}', "wrong"),
        ("I think this is partial.", "partial"),
        ('{"verdict": "maybe"}', None),
        ("no idea", None),
    ],
)
def test_parse_verdict(text, want):
    assert judge.parse_verdict(text)[0] == want


def test_budget_stops_at_limit():
    b = judge.Budget(1.0, price_in=0.5, price_out=1.0)
    b.add(1_000_000, 0)
    assert not b.exhausted and b.spent == pytest.approx(0.5)
    b.add(0, 500_000)
    assert b.exhausted and b.tokens_in == 1_000_000


def test_real_items_pairs_hit_with_own_cache_off_answer(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    rows = [
        {
            "phase": "cache_off",
            "prompt_id": "g01-p1",
            "group": "g01",
            "status": 200,
            "content": "REF",
            "finish_reason": "stop",
            "cache": "bypass",
            "reason": "x",
        },
        {
            "phase": "cold",
            "prompt_id": "g01-p1",
            "group": "g01",
            "status": 200,
            "content": "SERVED",
            "cache": "hit",
            "reason": "semantic",
            "similarity": 0.9,
            "source_group": "g02",
        },
        {
            "phase": "repeat",
            "prompt_id": "g01-p1",
            "group": "g01",
            "status": 200,
            "content": "SERVED",
            "cache": "hit",
            "reason": "alias",
            "source_group": "g02",
        },
        {
            "phase": "repeat",
            "prompt_id": "g01-c",
            "group": "g01",
            "status": 200,
            "content": "X",
            "cache": "hit",
            "reason": "exact",
        },
    ]
    (run / "real_model_requests.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    items = judge.real_items([tmp_path])
    assert len(items) == 1  # alias repeat of the same prompt and exact hits are skipped
    it = items[0]
    assert (it["served"], it["reference"], it["wrong_group"]) == ("SERVED", "REF", True)
    assert it["question"].strip()


def test_label_sample_never_includes_lmsys():
    items = [
        {"id": f"{s}{i}", "source": s, "served": "a", "reference": "b", "question": "q"}
        for s in ("real", "qqp", "lmsys")
        for i in range(10)
    ]
    pick = judge.label_sample(items, 12)
    assert len(pick) == 12
    assert {it["source"] for it in pick} == {"real", "qqp"}


def test_agreement_and_rates():
    a = {"1": "correct", "2": "wrong", "3": "partial", "4": "wrong"}
    b = {"1": "correct", "2": "wrong", "3": "correct", "4": "wrong", "5": "x"}
    ag = judge.agreement(a, b)
    assert ag["n"] == 4 and ag["raw_agreement"] == 0.75
    assert ag["kappa_binary"] == pytest.approx(1.0)
    r = judge.rates(["correct", "wrong", "wrong", "partial"])
    assert r["wrong"]["rate"] == 0.5 and r["n"] == 4


def test_label_page_embeds_data_safely(tmp_path, monkeypatch):
    monkeypatch.setattr(judge, "WORK", tmp_path)
    items = [
        {
            "id": "1",
            "source": "real",
            "question": "a </script><b>&amp;",
            "served": "s",
            "reference": "r",
        }
    ]
    judge.save_items(items)

    class A:
        n = 5

    judge.label_page(A())
    page = (tmp_path / "label.html").read_text()
    blob = page.split('type="application/json">')[1].split("</script>")[0]
    assert json.loads(blob.replace("<\\/", "</"))[0]["q"] == "a </script><b>&amp;"
    assert json.loads(blob)[0]["q"] == "a </script><b>&amp;"
