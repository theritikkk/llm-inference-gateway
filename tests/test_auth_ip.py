from starlette.requests import Request

from gateway.auth import client_ip, request_is_https
from gateway.sessions import LoginThrottle


def _req(peer: str, headers: dict[str, str] | None = None, scheme: str = "http") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/admin/login",
            "headers": raw,
            "client": (peer, 1234),
            "scheme": scheme,
            "server": ("test", 80),
            "query_string": b"",
        }
    )


def test_forwarded_for_ignored_without_trusted_proxy():
    r = _req("203.0.113.9", {"x-forwarded-for": "1.2.3.4"})
    assert client_ip(r, []) == "203.0.113.9"


def test_forwarded_for_ignored_from_untrusted_peer():
    r = _req("203.0.113.9", {"x-forwarded-for": "1.2.3.4"})
    assert client_ip(r, ["10.0.0.0/8"]) == "203.0.113.9"


def test_forwarded_for_rightmost_untrusted_hop_behind_proxy():
    # Client spoofs a leftmost entry; the proxy appends the real peer.
    r = _req("10.0.0.5", {"x-forwarded-for": "1.2.3.4, 198.51.100.7, 10.0.0.9"})
    assert client_ip(r, ["10.0.0.0/8"]) == "198.51.100.7"


def test_forwarded_proto_only_from_trusted_proxy():
    hdr = {"x-forwarded-proto": "https"}
    assert not request_is_https(_req("203.0.113.9", hdr), [])
    assert request_is_https(_req("10.0.0.5", hdr), ["10.0.0.0/8"])
    assert request_is_https(_req("203.0.113.9", scheme="https"), [])


def test_login_throttle_blocks_after_limit_and_forgets_idle_ips():
    t = LoginThrottle(limit=2, window_s=60)
    assert t.allowed("a")
    t.record("a")
    t.record("a")
    assert not t.allowed("a")
    assert t.allowed("b")
    assert "b" not in t._attempts


async def test_spoofed_forwarded_for_does_not_reset_login_throttle(app_client):
    app, client = app_client
    for i in range(5):
        r = await client.post(
            "/admin/login", json={"token": "nope"}, headers={"x-forwarded-for": f"9.9.9.{i}"}
        )
        assert r.status_code == 403
    r = await client.post(
        "/admin/login", json={"token": "nope"}, headers={"x-forwarded-for": "9.9.9.99"}
    )
    assert r.status_code == 429
