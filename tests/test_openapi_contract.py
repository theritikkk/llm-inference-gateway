"""The OpenAPI schema describes what the gateway really returns (found by fuzzing)."""

from __future__ import annotations

HEADERS = {"authorization": "Bearer sk-test"}


async def test_schema_documents_400_error_shape_not_422(app_client):
    app, client = app_client
    schema = (await client.get("/openapi.json")).json()
    assert "GatewayError" in schema["components"]["schemas"]
    assert "HTTPValidationError" not in schema["components"]["schemas"]
    for path, ops in schema["paths"].items():
        for method, op in ops.items():
            assert "422" not in op["responses"], (method, path)
    chat = schema["paths"]["/v1/chat/completions"]["post"]
    assert "400" in chat["responses"]
    assert "text/event-stream" in chat["responses"]["200"]["content"]
    req = schema["components"]["schemas"]["ChatCompletionRequest"]["properties"]
    assert req["messages"]["minItems"] == 1
    assert (req["n"]["minimum"], req["n"]["maximum"]) == (1, 1)
    assert "text/plain" in schema["paths"]["/metrics"]["get"]["responses"]["200"]["content"]
    login = schema["paths"]["/admin/login"]["post"]
    assert {"400", "403", "429"} <= set(login["responses"])
    assert "requestBody" in login


async def test_malformed_json_body_gets_the_gateway_error_shape(app_client):
    app, client = app_client
    r = await client.post(
        "/v1/chat/completions",
        content=b"\xff{not json",
        headers={**HEADERS, "content-type": "application/json"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_request"
    missing = await client.get("/no/such/path")
    assert missing.status_code == 404
    assert "error" in missing.json()


async def test_token_counts_must_be_integers(app_client):
    app, client = app_client
    body = {"model": "local", "messages": [{"role": "user", "content": "hi"}]}
    for bad in ("64", 64.0, True):
        r = await client.post(
            "/v1/chat/completions", json={**body, "max_tokens": bad}, headers=HEADERS
        )
        assert r.status_code == 400, bad
    for field, bad in (("temperature", False), ("top_p", "0.5")):
        r = await client.post("/v1/chat/completions", json={**body, field: bad}, headers=HEADERS)
        assert r.status_code == 400, field
    r = await client.post("/v1/chat/completions", json={**body, "messages": []}, headers=HEADERS)
    assert r.status_code == 400
