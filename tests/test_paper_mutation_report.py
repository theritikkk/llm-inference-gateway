"""bench.paper.mutation_report: parsing mutmut results and the score."""

from bench.paper.mutation_report import parse, score

SAMPLE = """
    gateway.cache.text.x_normalize__mutmut_1: killed
    gateway.cache.text.x_normalize__mutmut_2: survived
    gateway.cache.text.x_guard_reason__mutmut_7: timeout
    gateway.router.xǁRouterǁopen__mutmut_3: killed
    gateway.router.xǁRouterǁopen__mutmut_4: no tests
    gateway.router.xǁRouterǁopen__mutmut_5: survived
not a result line
"""


def test_parse_and_score():
    st = parse(SAMPLE)
    assert len(st) == 6
    assert st["gateway.router.xǁRouterǁopen__mutmut_4"] == "no tests"
    s = score(st)
    assert s["killed"] == 3  # timeouts count as killed
    assert s["survived"] == 2
    assert s["mutation_score"] == 0.6
    assert set(s["by_module"]) == {"gateway.cache.text", "gateway.router"}
    assert s["by_module"]["gateway.router"] == {"killed": 1, "no tests": 1, "survived": 1}


def test_empty():
    assert score({})["mutation_score"] is None
