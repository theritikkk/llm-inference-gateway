"""Configuration. Everything is env-driven; JSON-valued vars keep ops simple.

Design note: a gateway is infrastructure, so config must be explicit and
validated at boot. We never half-start with a typo'd backend URL.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    return default if raw is None else int(raw)


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    return default if raw is None else float(raw)


def _env_json(name: str, default: Any) -> Any:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{name} is not valid JSON: {exc}") from exc


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader (no dependency). Existing env always wins."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(slots=True)
class BackendConfig:
    name: str
    kind: str  # "ollama" | "openai"
    base_url: str
    api_key: str | None = None
    models: dict[str, str] = field(default_factory=dict)
    priority: int = 10
    # 0 = unlimited. When set and every slot is busy, `spill` moves on to the
    # next backend at once and `queue` waits for a slot.
    max_concurrency: int = 0
    admission: str = "spill"  # "spill" | "queue"
    # `queue` only: at most this many requests wait (0 = unlimited), each for
    # at most queue_timeout_s. A request that finds the queue full is refused
    # at once (503 + Retry-After) instead of joining it.
    max_queue: int = 0
    queue_timeout_s: float = 30.0
    # `queue` only: refuse at once, instead of joining, when the expected wait
    # is longer than this. Set it to the clients' deadline minus a normal
    # request's duration, so that the gateway turns away requests that could
    # only finish after their client has given up. 0 = refuse when the request
    # is not expected to finish within queue_timeout_s of arriving.
    max_wait_s: float = 0.0
    # Starting guess for how long a request holds a slot, used for the wait
    # estimate (and Retry-After) until requests have completed and the gateway
    # has measured it. 0 = queue_timeout_s / 10.
    expected_service_s: float = 0.0
    connect_timeout_s: float = 5.0
    # httpx read timeout == max silence between SSE chunks.
    stream_idle_timeout_s: float = 30.0
    first_token_timeout_s: float = 30.0
    health_path: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    # Ollama only: model options sent with every request, under the
    # request's own (temperature, top_p, ...). Set num_ctx here: without it
    # Ollama uses its default context (4096 tokens on Ollama 0.40) and
    # silently drops the start of a longer prompt. Every caller of the same
    # model must use the same num_ctx, or Ollama reloads the model.
    options: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    # Hosted backends cost real money per token. The in-process spend cap in
    # `ratelimit.HostedBudget` only counts these, and it survives a Redis
    # outage (which is exactly when the distributed limiter stops working).
    hosted: bool = False

    def upstream_model(self, model: str) -> str | None:
        if model in self.models:
            return self.models[model]
        return self.models.get("*")

    def supports(self, model: str) -> bool:
        return self.enabled and self.upstream_model(model) is not None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BackendConfig:
        try:
            kind = raw["kind"]
            if kind not in {"ollama", "openai"}:
                raise ConfigError(f"backend {raw.get('name')}: kind must be ollama|openai")
            cfg = cls(
                name=raw["name"],
                kind=kind,
                base_url=raw["base_url"].rstrip("/"),
                api_key=raw.get("api_key"),
                models=dict(raw.get("models", {"*": "*"})),
                priority=int(raw.get("priority", 10)),
                max_concurrency=int(raw.get("max_concurrency", 0)),
                admission=raw.get("admission", "spill"),
                max_queue=int(raw.get("max_queue", 0)),
                queue_timeout_s=float(raw.get("queue_timeout_s", 30.0)),
                max_wait_s=float(raw.get("max_wait_s", 0.0)),
                expected_service_s=float(raw.get("expected_service_s", 0.0)),
                connect_timeout_s=float(raw.get("connect_timeout_s", 5.0)),
                stream_idle_timeout_s=float(raw.get("stream_idle_timeout_s", 30.0)),
                first_token_timeout_s=float(raw.get("first_token_timeout_s", 30.0)),
                health_path=raw.get("health_path"),
                extra_headers=dict(raw.get("extra_headers", {})),
                options=dict(raw.get("options", {})),
                enabled=bool(raw.get("enabled", True)),
                # Default: an OpenAI-compatible backend is treated as paid
                # unless the config explicitly says otherwise. Ollama is local.
                hosted=bool(raw.get("hosted", kind == "openai")),
            )
        except KeyError as exc:
            raise ConfigError(f"backend missing required field {exc}") from exc
        if cfg.admission not in {"spill", "queue"}:
            raise ConfigError(f"backend {cfg.name}: admission must be spill|queue")
        if cfg.max_queue < 0 or cfg.queue_timeout_s <= 0:
            raise ConfigError(f"backend {cfg.name}: max_queue >= 0 and queue_timeout_s > 0")
        if cfg.max_wait_s < 0 or cfg.expected_service_s < 0:
            raise ConfigError(f"backend {cfg.name}: max_wait_s and expected_service_s >= 0")
        return cfg


@dataclass(slots=True)
class TenantConfig:
    api_key: str
    tenant: str
    rpm: int = 600
    tpm: int = 200_000
    request_burst: int | None = None
    token_burst: int | None = None
    models: list[str] = field(default_factory=lambda: ["*"])
    # Hard ceiling on paid-backend calls per minute. 0 = no ceiling.
    # Enforced in-process so a Redis outage cannot remove it.
    hosted_calls_per_min: int = 0

    def allows_model(self, model: str) -> bool:
        return "*" in self.models or model in self.models


@dataclass(slots=True)
class Settings:
    backends: list[BackendConfig]
    tenants: dict[str, TenantConfig]

    admin_token: str = "dev-admin-token"
    allow_anonymous: bool = False
    # Proxies (IPs or CIDRs) whose X-Forwarded-For / X-Forwarded-Proto headers
    # are trusted. Empty means the headers are ignored and the socket peer is
    # the client, so a caller cannot pick its own IP for the login throttle.
    trusted_proxies: list[str] = field(default_factory=list)

    redis_url: str = "redis://127.0.0.1:6379/0"
    # Optional separate instance for cache entries. Cache keys are evictable;
    # rate-limit counters and flight locks are not. Sharing one Redis under an
    # LRU policy can drop limiter state, so production should split them.
    redis_cache_url: str = ""
    # If Redis is down at startup, keep retrying with capped exponential
    # backoff and promote the in-process fallbacks once it answers. 0 disables.
    redis_reconnect_initial_s: float = 1.0
    redis_reconnect_max_s: float = 30.0
    # When set, /readyz fails while a configured Redis is not attached.
    redis_required_for_ready: bool = False
    cache_enabled: bool = True
    # Stop waiting for a backend slot when the client has already gone, so a
    # departed client never makes the backend start work nobody will read.
    cancel_on_disconnect: bool = True
    # "semantic" uses exact/alias then embedding search. "exact" is the
    # control arm: exact and alias only, no embedding lookup.
    cache_mode: str = "semantic"
    cache_threshold: float = 0.84
    cache_ambiguity_margin: float = 0.0
    cache_ttl_s: int = 3600
    cache_max_entries: int = 2000
    cache_candidates: int = 512
    cache_scope: str = "tenant"  # "tenant" | "global"
    cache_max_temperature: float = 0.3
    cache_single_turn_only: bool = True
    cache_min_chars: int = 8
    cache_max_chars: int = 32_000
    cache_replay_chunk_chars: int = 32
    # Hard budget for cache lookup (embedding + vector search). If the embedder
    # is slower than this, skip the lookup and go upstream: a slow cache must
    # not make a cold start worse than no cache at all.
    cache_lookup_budget_ms: float = 500.0
    # Aliases are pointers to a semantic hit. A wrong hit that becomes an alias
    # turns a one-time error into a permanent one, so they expire sooner than
    # the entries they point at and can be deleted explicitly.
    cache_alias_ttl_s: int = 900
    # Background cache writes for lookups skipped by the budget. Bounded so a
    # slow embedder cannot grow an unbounded backlog.
    cache_write_workers: int = 2
    cache_write_queue_max: int = 256
    # A flush blocks until local writers have drained. If a writer is stuck
    # longer than this, the flush reports unclean instead of pretending.
    cache_flush_drain_timeout_s: float = 30.0
    # Serve near-duplicate concurrent requests from a single upstream call.
    singleflight_enabled: bool = True
    singleflight_timeout_s: float = 25.0
    # A candidate this close to the hit threshold is used as the flight key,
    # so paraphrases coalesce too, not just byte-identical prompts.
    singleflight_window: float = 0.03
    # A model that ends a normal answer with no text at all (finish "stop",
    # nothing else) is treated as failed, never passed on as a success: the
    # gateway asks once more with a line break after the last user message
    # (falcon3's Ollama template has none before <|assistant|>, and the model
    # then emits that stop word first). A prompt that needed it goes straight
    # to the changed form next time; a second blank answer is an error.
    blank_answer_retry: bool = True
    blank_answer_memo_size: int = 4096
    # A backend that aborts an answer in a repetition loop (Ollama: "token
    # repeat limit reached") has that prompt remembered and sampled at this
    # temperature (seed 1 unless the client set one) from then on; a request
    # that is not streamed is also asked again at once. In tests on
    # qwen2.5:0.5b's loop, 0.7 gave a proper answer in 6/6 contexts;
    # frequency_penalty 0.5 only shortened the loop, and a penalty on every
    # request changes all answers.
    loop_retry: bool = True
    loop_temperature: float = 0.7
    # A prompt that loops again at 0.7 is tried hotter the next time; at most
    # one retry per request either way (cost). Taken from loop_temperature
    # and 1.0 unless set.
    loop_temperatures: tuple[float, ...] = ()
    loop_memo_size: int = 4096
    # The gateway also watches the streamed text itself (Ollama stops only
    # some loops; most run on to max_tokens): one piece repeated back to back
    # at least loop_min_repeats times over loop_min_span characters stops the
    # answer, handled like Ollama's abort. Not when the prompt asks for that
    # repetition, or the client sends x-gateway-loop-check: 0.
    loop_detect: bool = True
    loop_min_repeats: int = 8
    loop_min_span: int = 300
    # Cost limit: immediate loop retries (non-streamed requests) may be at
    # most this share of requests over the last loop_retry_window_s seconds
    # (at least one is always allowed); above it the loop is reported as is.
    loop_retry_budget: float = 0.05
    # Remembered looping prompts are forgotten after this long.
    loop_memo_ttl_s: float = 86400.0
    # Loop heartbeat: alert when this share of a model's last
    # loop_health_window answers looped.
    loop_health_window: int = 50
    loop_health_alert: float = 0.2
    # Key for the hashes in loop log lines; random per process if empty.
    log_hash_key: str = ""
    loop_retry_window_s: float = 300.0

    embedding_provider: str = "auto"  # auto | remote | fastembed | ollama | hashing
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    embedding_base_url: str = "http://127.0.0.1:11434"
    embedding_url: str = ""  # http://127.0.0.1:8100 — empty means in-process
    embedding_timeout_s: float = 2.0
    embedding_token: str = ""
    embed_batch_window_ms: float = 8.0
    embed_batch_max: int = 32

    ratelimit_enabled: bool = True
    ratelimit_fail_open: bool = True
    ratelimit_key_prefix: str = "gw:rl"

    metrics_enabled: bool = True
    request_timeout_s: float = 120.0
    max_request_bytes: int = 1_000_000
    log_level: str = "INFO"
    log_format: str = "json"
    recent_requests_buffer: int = 500
    # model alias or upstream name -> {"input_per_mtok": float, "output_per_mtok": float}
    # Missing models cost $0. Hosted APIs should be priced; local models usually are not.
    model_pricing: dict[str, dict[str, float]] = field(default_factory=dict)

    @property
    def hash_dim(self) -> int:
        return self.embedding_dim

    @classmethod
    def from_env(cls) -> Settings:
        backends_raw = _env_json("GATEWAY_BACKENDS", None)
        if backends_raw is None:
            path = Path(_env("GATEWAY_BACKENDS_FILE", "config/dev.json") or "config/dev.json")
            if path.exists():
                backends_raw = json.loads(path.read_text())
            else:
                backends_raw = [
                    {
                        "name": "local",
                        "kind": "ollama",
                        "base_url": "http://127.0.0.1:11434",
                        "models": {"*": "qwen2.5:0.5b"},
                        "priority": 0,
                        "max_concurrency": 2,
                    }
                ]
        if not isinstance(backends_raw, list) or not backends_raw:
            raise ConfigError("GATEWAY_BACKENDS must be a non-empty JSON array")
        backends = [BackendConfig.from_dict(b) for b in backends_raw]

        tenants_raw = _env_json(
            "GATEWAY_API_KEYS",
            [
                {
                    "api_key": "sk-dev-acme",
                    "tenant": "acme",
                    "rpm": 6000,
                    "tpm": 2_000_000,
                    "request_burst": 200,
                    "token_burst": 1_000_000,
                },
                {
                    "api_key": "sk-dev-beta",
                    "tenant": "beta",
                    "rpm": 600,
                    "tpm": 200_000,
                },
            ],
        )
        if not isinstance(tenants_raw, list):
            raise ConfigError("GATEWAY_API_KEYS must be a JSON array")
        tenants: dict[str, TenantConfig] = {}
        for raw in tenants_raw:
            tc = TenantConfig(
                api_key=raw["api_key"],
                tenant=raw["tenant"],
                rpm=int(raw.get("rpm", 600)),
                tpm=int(raw.get("tpm", 200_000)),
                request_burst=raw.get("request_burst"),
                token_burst=raw.get("token_burst"),
                models=list(raw.get("models", ["*"])),
                hosted_calls_per_min=int(raw.get("hosted_calls_per_min", 0)),
            )
            tenants[tc.api_key] = tc

        settings = cls(
            backends=backends,
            tenants=tenants,
            admin_token=_env("GATEWAY_ADMIN_TOKEN", "dev-admin-token") or "dev-admin-token",
            allow_anonymous=_env_bool("GATEWAY_ALLOW_ANONYMOUS", False),
            redis_reconnect_initial_s=_env_float("GATEWAY_REDIS_RECONNECT_INITIAL_S", 1.0),
            redis_reconnect_max_s=_env_float("GATEWAY_REDIS_RECONNECT_MAX_S", 30.0),
            redis_required_for_ready=_env_bool("GATEWAY_REDIS_REQUIRED_FOR_READY", False),
            trusted_proxies=[
                p.strip()
                for p in (_env("GATEWAY_TRUSTED_PROXIES", "") or "").split(",")
                if p.strip()
            ],
            redis_url=_env("GATEWAY_REDIS_URL", "redis://127.0.0.1:6379/0") or "",
            redis_cache_url=_env("GATEWAY_REDIS_CACHE_URL", "") or "",
            cache_enabled=_env_bool("GATEWAY_CACHE_ENABLED", True),
            cancel_on_disconnect=_env_bool("GATEWAY_CANCEL_ON_DISCONNECT", True),
            cache_mode=_env("GATEWAY_CACHE_MODE", "semantic") or "semantic",
            cache_threshold=_env_float("GATEWAY_CACHE_THRESHOLD", 0.84),
            cache_ambiguity_margin=_env_float("GATEWAY_CACHE_MARGIN", 0.0),
            cache_ttl_s=_env_int("GATEWAY_CACHE_TTL_S", 3600),
            cache_max_entries=_env_int("GATEWAY_CACHE_MAX_ENTRIES", 2000),
            cache_candidates=_env_int("GATEWAY_CACHE_CANDIDATES", 512),
            cache_scope=_env("GATEWAY_CACHE_SCOPE", "tenant") or "tenant",
            cache_max_temperature=_env_float("GATEWAY_CACHE_MAX_TEMPERATURE", 0.3),
            cache_single_turn_only=_env_bool("GATEWAY_CACHE_SINGLE_TURN", True),
            cache_min_chars=_env_int("GATEWAY_CACHE_MIN_CHARS", 8),
            cache_max_chars=_env_int("GATEWAY_CACHE_MAX_CHARS", 32_000),
            cache_replay_chunk_chars=_env_int("GATEWAY_CACHE_REPLAY_CHUNK_CHARS", 32),
            cache_lookup_budget_ms=_env_float("GATEWAY_CACHE_LOOKUP_BUDGET_MS", 500.0),
            cache_alias_ttl_s=_env_int("GATEWAY_CACHE_ALIAS_TTL_S", 900),
            cache_flush_drain_timeout_s=_env_float("GATEWAY_CACHE_FLUSH_DRAIN_TIMEOUT_S", 30.0),
            singleflight_enabled=_env_bool("GATEWAY_SINGLEFLIGHT", True),
            singleflight_timeout_s=_env_float("GATEWAY_SINGLEFLIGHT_TIMEOUT_S", 25.0),
            singleflight_window=_env_float("GATEWAY_SINGLEFLIGHT_WINDOW", 0.03),
            blank_answer_retry=_env_bool("GATEWAY_BLANK_ANSWER_RETRY", True),
            blank_answer_memo_size=_env_int("GATEWAY_BLANK_ANSWER_MEMO_SIZE", 4096),
            loop_retry=_env_bool("GATEWAY_LOOP_RETRY", True),
            loop_temperature=_env_float("GATEWAY_LOOP_TEMPERATURE", 0.7),
            loop_temperatures=tuple(
                float(t)
                for t in (_env("GATEWAY_LOOP_TEMPERATURES", "") or "").split(",")
                if t.strip()
            ),
            loop_memo_size=_env_int("GATEWAY_LOOP_MEMO_SIZE", 4096),
            loop_detect=_env_bool("GATEWAY_LOOP_DETECT", True),
            loop_min_repeats=_env_int("GATEWAY_LOOP_MIN_REPEATS", 8),
            loop_min_span=_env_int("GATEWAY_LOOP_MIN_SPAN", 300),
            loop_retry_budget=_env_float("GATEWAY_LOOP_RETRY_BUDGET", 0.05),
            loop_memo_ttl_s=_env_float("GATEWAY_LOOP_MEMO_TTL_S", 86400.0),
            loop_health_window=_env_int("GATEWAY_LOOP_HEALTH_WINDOW", 50),
            loop_health_alert=_env_float("GATEWAY_LOOP_HEALTH_ALERT", 0.2),
            log_hash_key=_env("GATEWAY_LOG_HASH_KEY", "") or "",
            loop_retry_window_s=_env_float("GATEWAY_LOOP_RETRY_WINDOW_S", 300.0),
            embedding_provider=_env("GATEWAY_EMBEDDING_PROVIDER", "auto") or "auto",
            embedding_model=_env("GATEWAY_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5") or "",
            embedding_dim=_env_int("GATEWAY_EMBEDDING_DIM", 384),
            embedding_base_url=_env("GATEWAY_EMBEDDING_BASE_URL", "http://127.0.0.1:11434") or "",
            embedding_url=_env("GATEWAY_EMBEDDING_URL", "") or "",
            embedding_timeout_s=_env_float("GATEWAY_EMBEDDING_TIMEOUT_S", 2.0),
            embedding_token=_env("GATEWAY_EMBEDDING_TOKEN", "") or "",
            embed_batch_window_ms=_env_float("GATEWAY_EMBED_BATCH_WINDOW_MS", 8.0),
            embed_batch_max=_env_int("GATEWAY_EMBED_BATCH_MAX", 32),
            ratelimit_enabled=_env_bool("GATEWAY_RATELIMIT_ENABLED", True),
            ratelimit_fail_open=_env_bool("GATEWAY_RATELIMIT_FAIL_OPEN", True),
            ratelimit_key_prefix=_env("GATEWAY_RATELIMIT_PREFIX", "gw:rl") or "gw:rl",
            metrics_enabled=_env_bool("GATEWAY_METRICS_ENABLED", True),
            request_timeout_s=_env_float("GATEWAY_REQUEST_TIMEOUT_S", 120.0),
            max_request_bytes=_env_int("GATEWAY_MAX_REQUEST_BYTES", 1_000_000),
            log_level=_env("GATEWAY_LOG_LEVEL", "INFO") or "INFO",
            log_format=_env("GATEWAY_LOG_FORMAT", "json") or "json",
            recent_requests_buffer=_env_int("GATEWAY_RECENT_BUFFER", 500),
            model_pricing=_env_json("GATEWAY_MODEL_PRICING", {}),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.cache_scope not in {"tenant", "global"}:
            raise ConfigError("GATEWAY_CACHE_SCOPE must be tenant|global")
        if self.cache_mode not in {"semantic", "exact"}:
            raise ConfigError("GATEWAY_CACHE_MODE must be semantic|exact")
        if not 0.0 < self.cache_threshold <= 1.0:
            raise ConfigError("GATEWAY_CACHE_THRESHOLD must be in (0, 1]")
        if self.embedding_provider not in {
            "auto",
            "remote",
            "fastembed",
            "ollama",
            "openai",
            "hashing",
        }:
            raise ConfigError(
                "GATEWAY_EMBEDDING_PROVIDER must be auto|remote|fastembed|ollama|openai|hashing"
            )
        names = [b.name for b in self.backends]
        if len(names) != len(set(names)):
            raise ConfigError("backend names must be unique")
        if not any(b.enabled for b in self.backends):
            raise ConfigError("at least one backend must be enabled")
        for t in self.tenants.values():
            if t.rpm <= 0 or t.tpm <= 0:
                raise ConfigError(f"tenant {t.tenant}: rpm/tpm must be positive")

    def tenant_by_key(self, key: str) -> TenantConfig | None:
        return self.tenants.get(key)
