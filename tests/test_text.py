from gateway.cache.text import (
    conversation_text,
    flight_hash,
    guard_reason,
    has_negation,
    is_single_turn,
    normalize,
    numeric_signature,
    system_fingerprint,
)


def test_normalize_folds_case_and_punct():
    assert normalize("  Hello,   WORLD!  ") == "hello world"
    assert normalize("p95  vs   p99?") == "p95 vs p99"


def test_numeric_signature():
    assert numeric_signature("p95 and 429 with 12.5%") == ("12.5%", "429", "95")
    assert numeric_signature("no numbers here") == ()
    assert numeric_signature("p99") == ("99",)


def test_negation_detects_common_words():
    assert has_negation("do not cache this")
    assert has_negation("without retries")
    assert not has_negation("do cache this")


def test_guard_numeric_mismatch_blocks_p95_vs_p99():
    assert guard_reason("alert on p95", "alert on p99") == "numeric_mismatch"
    assert guard_reason("return 429", "return 503") == "numeric_mismatch"


def test_guard_allows_same_numbers():
    assert guard_reason("p95 and 429", "another p95 with 429") is None


def test_guard_negation_mismatch():
    assert guard_reason("enable cache", "do not enable cache") == "negation_mismatch"


def test_guard_antonym_enable_disable():
    assert guard_reason("how to enable persistence", "how to disable persistence") == (
        "antonym_mismatch"
    )


def test_guard_passes_paraphrase():
    assert (
        guard_reason(
            "how does a token bucket work",
            "explain the token bucket algorithm",
        )
        is None
    )


def test_conversation_text_ignores_system():
    class M:
        def __init__(self, role, content):
            self.role = role
            self.content = content

        def text(self):
            return self.content

    text = conversation_text([M("system", "be terse"), M("user", "hello")])
    assert "be terse" not in text
    assert "hello" in text


def test_is_single_turn():
    class M:
        def __init__(self, role):
            self.role = role

    assert is_single_turn([M("user")])
    assert not is_single_turn([M("user"), M("assistant"), M("user")])


def test_system_fingerprint_is_stable_and_sensitive():
    class M:
        def __init__(self, role, content):
            self.role = role
            self.content = content

        def text(self):
            return self.content

    a = system_fingerprint([M("system", "be terse")], None)
    b = system_fingerprint([M("system", "be terse")], None)
    c = system_fingerprint([M("system", "be verbose")], None)
    assert a == b
    assert a != c
    assert len(a) == 12


def test_flight_hash_is_stable():
    assert flight_hash("abc") == flight_hash("abc")
    assert flight_hash("abc") != flight_hash("abd")
