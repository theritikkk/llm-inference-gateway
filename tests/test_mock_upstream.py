import json

from httpx import ASGITransport, AsyncClient

from bench.mock_upstream import Chaos, build_app


def _content(sse: str) -> str:
    parts = []
    for line in sse.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:]
        if payload == "[DONE]":
            continue
        choice = json.loads(payload)["choices"][0]
        delta = choice.get("delta") or {}
        if payload and delta.get("content"):
            parts.append(delta["content"])
    return "".join(parts)


async def test_response_topic_ignores_the_gateway_system_tag():
    """The same user prompt must yield the same answer in every cache arm.

    The benchmark isolates cache namespaces with a system message. If the mock
    hashed that message into the answer, identical prompts would return
    different text per arm and hit attribution would fail.
    """
    app = build_app(
        Chaos(
            name="test",
            ttft_ms=0.0,
            ttft_jitter_ms=0.0,
            tokens_per_sec=100000.0,
            max_concurrency=1,
        )
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "local",
                "stream": True,
                "max_tokens": 12,
                "messages": [
                    {
                        "role": "system",
                        "content": "benchmark namespace: share20-cache",
                    },
                    {"role": "user", "content": "How does a token bucket work?"},
                ],
            },
        )
    assert response.status_code == 200
    content = _content(response.text)
    assert content.startswith("On How does a token bucket work:"), content
    assert "benchmark namespace" not in content
