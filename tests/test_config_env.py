"""Settings.from_env: parsing, defaults and validation."""

import json

import pytest

from gateway.config import BackendConfig, ConfigError, Settings, load_dotenv

BACKENDS = [
    {"name": "local", "kind": "ollama", "base_url": "http://o/", "models": {"*": "m"}},
    {"name": "hosted", "kind": "openai", "base_url": "http://h", "api_key": "k"},
]


@pytest.fixture
def env(monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("GATEWAY_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GATEWAY_BACKENDS", json.dumps(BACKENDS))
    return monkeypatch


def test_defaults_match_documented_values(env):
    s = Settings.from_env()
    assert s.cache_threshold == 0.84
    assert s.cache_lookup_budget_ms == 500.0
    assert s.trusted_proxies == []
    assert s.redis_required_for_ready is False
    assert [b.name for b in s.backends] == ["local", "hosted"]
    assert s.backends[0].base_url == "http://o"
    # OpenAI-compatible backends are treated as paid unless stated otherwise.
    assert s.backends[1].hosted and not s.backends[0].hosted


def test_env_overrides_and_tenants(env):
    env.setenv("GATEWAY_CACHE_THRESHOLD", "0.9")
    env.setenv("GATEWAY_CACHE_ENABLED", "false")
    env.setenv("GATEWAY_TRUSTED_PROXIES", "10.0.0.0/8, 192.168.1.1")
    env.setenv("GATEWAY_REDIS_REQUIRED_FOR_READY", "yes")
    env.setenv(
        "GATEWAY_API_KEYS",
        json.dumps([{"api_key": "sk-a", "tenant": "acme", "rpm": 10, "tpm": 100}]),
    )
    s = Settings.from_env()
    assert s.cache_threshold == 0.9
    assert s.cache_enabled is False
    assert s.trusted_proxies == ["10.0.0.0/8", "192.168.1.1"]
    assert s.redis_required_for_ready is True
    assert s.tenants["sk-a"].tenant == "acme"


def test_backends_file(env, tmp_path):
    env.delenv("GATEWAY_BACKENDS")
    path = tmp_path / "b.json"
    path.write_text(json.dumps(BACKENDS[:1]))
    env.setenv("GATEWAY_BACKENDS_FILE", str(path))
    assert [b.name for b in Settings.from_env().backends] == ["local"]


@pytest.mark.parametrize(
    ("var", "value", "message"),
    [
        ("GATEWAY_BACKENDS", "{not json", "not valid JSON"),
        ("GATEWAY_CACHE_THRESHOLD", "1.5", "THRESHOLD"),
        ("GATEWAY_CACHE_SCOPE", "planet", "SCOPE"),
        ("GATEWAY_CACHE_MODE", "fuzzy", "MODE"),
        ("GATEWAY_EMBEDDING_PROVIDER", "magic", "EMBEDDING_PROVIDER"),
    ],
)
def test_invalid_values_fail_fast(env, var, value, message):
    env.setenv(var, value)
    with pytest.raises(ConfigError, match=message):
        Settings.from_env()


def test_duplicate_and_disabled_backends_rejected(env):
    env.setenv("GATEWAY_BACKENDS", json.dumps([BACKENDS[0], BACKENDS[0]]))
    with pytest.raises(ConfigError, match="unique"):
        Settings.from_env()
    env.setenv("GATEWAY_BACKENDS", json.dumps([{**BACKENDS[0], "enabled": False}]))
    with pytest.raises(ConfigError, match="enabled"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"name": "x", "kind": "grpc", "base_url": "u"}, "kind"),
        ({"name": "x", "kind": "ollama"}, "required field"),
        ({"name": "x", "kind": "ollama", "base_url": "u", "admission": "drop"}, "admission"),
    ],
)
def test_backend_validation(raw, message):
    with pytest.raises(ConfigError, match=message):
        BackendConfig.from_dict(raw)


def test_load_dotenv_never_overrides_existing_env(monkeypatch, tmp_path):
    monkeypatch.setenv("GATEWAY_X_EXISTING", "real")
    monkeypatch.delenv("GATEWAY_X_NEW", raising=False)
    f = tmp_path / ".env"
    f.write_text('# comment\nGATEWAY_X_EXISTING=fromfile\nGATEWAY_X_NEW="quoted"\nnot-a-pair\n')
    load_dotenv(f)
    import os

    assert os.environ["GATEWAY_X_EXISTING"] == "real"
    assert os.environ["GATEWAY_X_NEW"] == "quoted"
    monkeypatch.delenv("GATEWAY_X_NEW")
