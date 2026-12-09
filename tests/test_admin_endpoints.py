"""Admin endpoints not covered elsewhere: logout and alias delete."""

from __future__ import annotations

from gateway.cache.text import normalize, system_fingerprint


async def test_logout_revokes_the_session(app_client):
    app, client = app_client
    assert (await client.post("/admin/login", json={"token": "test-admin"})).status_code == 200
    assert (await client.get("/admin/stats")).status_code == 200
    sid = client.cookies.get("gw_admin")
    assert sid and await app.state.sessions.valid(sid)

    r = await client.post("/admin/logout")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert not await app.state.sessions.valid(sid)
    client.cookies.set("gw_admin", sid)  # replaying the old cookie must not work
    assert (await client.get("/admin/stats")).status_code in (401, 403)
    assert "Admin sign in" in (await client.get("/dashboard")).text


async def test_alias_delete_requires_admin_and_keeps_the_primary(app_client):
    app, client = app_client
    cache = app.state.cache
    ns = cache.namespace("local", "acme", system_fingerprint([], None))
    assert await cache.store(
        ns,
        normalize("canonical question"),
        "the answer",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=2,
        backend="b",
        model="local",
    )
    primary = (await cache.lookup(ns, normalize("canonical question"))).entry
    assert await cache.store_alias(ns, normalize("paraphrased question"), primary, similarity=0.9)

    body = {"prompt": "paraphrased question", "model": "local", "tenant": "acme"}
    denied = await client.post("/admin/cache/alias/delete", json=body)
    assert denied.status_code in (401, 403)

    headers = {"x-admin-token": "test-admin"}
    r = await client.post("/admin/cache/alias/delete", json=body, headers=headers)
    assert r.status_code == 200
    assert r.json() == {"deleted": True, "namespace": ns}
    again = await client.post("/admin/cache/alias/delete", json=body, headers=headers)
    assert again.json()["deleted"] is False
    assert (await cache.lookup(ns, normalize("canonical question"))).reason == "exact"


async def test_login_rejects_non_json_bodies_with_400(app_client):
    """Regression: a form or garbage body used to crash into a 500."""
    app, client = app_client
    for kwargs in (
        {
            "content": b"token=test-admin",
            "headers": {"content-type": "application/x-www-form-urlencoded"},
        },
        {"content": b"not json"},
        {"content": b""},
        {"json": ["test-admin"]},
        {"json": "test-admin"},
    ):
        r = await client.post("/admin/login", **kwargs)
        assert r.status_code == 400, kwargs
        assert r.json()["error"]["code"] == "invalid_request"
    assert (await client.post("/admin/login", json={"token": "wrong"})).status_code == 403
    assert (await client.post("/admin/login", json={"token": "test-admin"})).status_code == 200
