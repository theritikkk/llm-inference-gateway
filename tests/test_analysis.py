from bench.analysis import (
    FIRST_SIGHT_PARAPHRASE,
    PREWARMED_EXACT,
    REPEAT_PARAPHRASE,
    classify_prompts,
    normalize_prompt,
    prewarm_key_set,
    prompt_key,
)


def test_normalization_matches_gateway_rules():
    assert normalize_prompt("  Hello,   WORLD!  ") == normalize_prompt("hello world")
    assert prompt_key("Hello,   WORLD!") == prompt_key("hello world")


def test_first_sight_uses_normalized_prompt_and_start_order():
    items = [
        ("Hello, world!", 30.0),
        ("hello world", 10.0),
        ("a different prompt", 20.0),
    ]
    labels = classify_prompts(items, set())
    assert labels == [
        REPEAT_PARAPHRASE,
        FIRST_SIGHT_PARAPHRASE,
        FIRST_SIGHT_PARAPHRASE,
    ]


def test_prewarm_set_excludes_first_sight():
    prewarm = prewarm_key_set(["How does a token bucket work?"])
    items = [
        ("how does a token bucket work", 5.0),
        ("Explain the token bucket algorithm", 1.0),
        ("explain the token bucket algorithm", 2.0),
    ]
    assert classify_prompts(items, prewarm) == [
        PREWARMED_EXACT,
        FIRST_SIGHT_PARAPHRASE,
        REPEAT_PARAPHRASE,
    ]


def test_every_request_gets_exactly_one_class():
    items = [(f"prompt {i % 7}", float(i)) for i in range(50)]
    labels = classify_prompts(items, prewarm_key_set(["prompt 0"]))
    assert len(labels) == len(items)
    assert set(labels) <= {
        PREWARMED_EXACT,
        FIRST_SIGHT_PARAPHRASE,
        REPEAT_PARAPHRASE,
    }
    assert labels.count(PREWARMED_EXACT) == len(
        [1 for text, _ in items if prompt_key(text) == prompt_key("prompt 0")]
    )
