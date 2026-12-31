from __future__ import annotations

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    Info,
    generate_latest,
)

# LLM latency distributions are long-tailed. These buckets resolve the
# 5ms-2s cache-hit/healthy range and still cap the 60s tail.
TTFT_BUCKETS = (
    0.002,
    0.005,
    0.01,
    0.02,
    0.035,
    0.05,
    0.075,
    0.1,
    0.15,
    0.2,
    0.3,
    0.5,
    0.75,
    1.0,
    1.5,
    2.0,
    3.0,
    5.0,
    8.0,
    13.0,
    21.0,
    34.0,
    60.0,
)
DURATION_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 40.0, 80.0, 160.0)
SIM_BUCKETS = tuple(x / 100 for x in range(50, 101, 2))


class GatewayMetrics:
    """Per-process metrics with a private registry (tests stay isolated)."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.registry = CollectorRegistry(auto_describe=True)

        self.ttft = Histogram(
            "gateway_ttft_seconds",
            "Time from request admission to first content token delivered",
            ["cache", "backend"],
            buckets=TTFT_BUCKETS,
            registry=self.registry,
        )
        self.e2e = Histogram(
            "gateway_request_duration_seconds",
            "End-to-end request duration",
            ["cache", "stream"],
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.requests = Counter(
            "gateway_requests_total",
            "Requests handled",
            ["tenant", "status", "stream"],
            registry=self.registry,
        )
        self.tokens = Counter(
            "gateway_tokens_total",
            "Tokens accounted",
            ["direction"],
            registry=self.registry,
        )
        self.cache_events = Counter(
            "gateway_cache_events_total",
            "Semantic cache lookups by outcome",
            ["result"],
            registry=self.registry,
        )
        self.cache_similarity = Histogram(
            "gateway_cache_similarity",
            "Best candidate cosine similarity per lookup",
            ["result"],
            buckets=SIM_BUCKETS,
            registry=self.registry,
        )
        self.cache_lookup_seconds = Histogram(
            "gateway_cache_lookup_seconds",
            "Cache lookup latency including embedding",
            buckets=(0.001, 0.0025, 0.005, 0.01, 0.02, 0.04, 0.08, 0.15, 0.3, 1.0),
            registry=self.registry,
        )
        self.cache_entries = Gauge(
            "gateway_cache_entries",
            "Entries in the semantic cache namespace",
            ["namespace"],
            registry=self.registry,
        )
        self.upstream_requests = Counter(
            "gateway_upstream_requests_total",
            "Attempts per backend",
            ["backend", "outcome"],
            registry=self.registry,
        )
        self.upstream_errors = Counter(
            "gateway_upstream_errors_total",
            "Upstream failures",
            ["backend", "kind"],
            registry=self.registry,
        )
        self.circuit_open = Gauge(
            "gateway_circuit_open",
            "Circuit breaker state per backend (1=open/half-open)",
            ["backend"],
            registry=self.registry,
        )
        self.backend_healthy = Gauge(
            "gateway_backend_healthy",
            "Passive health check result",
            ["backend"],
            registry=self.registry,
        )
        self.backend_inflight = Gauge(
            "gateway_backend_inflight",
            "In-flight requests per backend",
            ["backend"],
            registry=self.registry,
        )
        self.ratelimit_rejections = Counter(
            "gateway_ratelimit_rejections_total",
            "Rejected requests by limiter dimension",
            ["tenant", "dimension"],
            registry=self.registry,
        )
        self.ratelimit_errors = Counter(
            "gateway_ratelimit_errors_total",
            "Limiter backend errors (fail-open path)",
            registry=self.registry,
        )
        self.truncations = Counter(
            "gateway_stream_truncations_total",
            "Streams that ended before a terminal event",
            ["reason"],
            registry=self.registry,
        )
        self.singleflight = Counter(
            "gateway_singleflight_total",
            "Request coalescing outcomes",
            ["result"],
            registry=self.registry,
        )
        self.embedding_batch = Histogram(
            "gateway_embedding_batch_size",
            "Texts per embedding provider call",
            buckets=(1, 2, 4, 8, 16, 32, 64),
            registry=self.registry,
        )
        self.embedding_queue_seconds = Histogram(
            "gateway_embedding_queue_seconds",
            "Time spent waiting for an embedding micro-batch",
            buckets=(0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1),
            registry=self.registry,
        )
        self.embedding_queue_depth = Gauge(
            "gateway_embedding_queue_depth",
            "Texts waiting in the embedding micro-batch queue",
            registry=self.registry,
        )
        self.embedding_errors = Counter(
            "gateway_embedding_errors_total",
            "Embedding provider failures (cache bypasses on these)",
            registry=self.registry,
        )
        self.embedding_dropped = Counter(
            "gateway_embedding_dropped_total",
            "Texts dropped from a micro-batch because the caller timed out",
            registry=self.registry,
        )
        self.cache_lookup_budget = Counter(
            "gateway_cache_lookup_budget_exceeded_total",
            "Lookups abandoned because the embedder exceeded the time budget",
            registry=self.registry,
        )
        self.hosted_cap_rejections = Counter(
            "gateway_hosted_cap_rejections_total",
            "Requests rejected by the in-process paid-call ceiling",
            ["tenant"],
            registry=self.registry,
        )
        self.cost_usd = Counter(
            "gateway_cost_usd_total",
            "Estimated spend",
            ["tenant", "model", "direction"],
            registry=self.registry,
        )
        self.backend_queue_length = Gauge(
            "gateway_backend_queue_length",
            "Requests waiting for a slot on a backend",
            ["backend"],
            registry=self.registry,
        )
        self.backend_queue_wait = Histogram(
            "gateway_backend_queue_wait_seconds",
            "Time spent waiting for a backend slot, by how the wait ended",
            ["backend", "outcome"],  # admitted | timeout | cancelled
            buckets=(0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 15, 20, 30, 60),
            registry=self.registry,
        )
        self.admission_refusals = Counter(
            "gateway_admission_refusals_total",
            "Requests a backend could not take, by reason",
            # queue_full | queue_timeout | wait_too_long | circuit_open | all_busy
            ["backend", "reason"],
            registry=self.registry,
        )
        self.blank_answers = Counter(
            "gateway_blank_answers_total",
            "A backend ended an answer with no text at all (finish 'stop', nothing "
            "else); the gateway does not pass it on as a success",
            # retried_ok | retried_blank | remembered_ok | remembered_blank | not_retried
            ["backend", "outcome"],
            registry=self.registry,
        )
        self.repeat_loops = Counter(
            "gateway_repeat_loops_total",
            "An answer fell into a repetition loop",
            # aborted (by the backend) | detected (stopped by the gateway) |
            # remembered | penalised_again | retried | retried_failed | over_budget
            ["backend", "outcome"],
            registry=self.registry,
        )
        self.loop_rate = Gauge(
            "gateway_loop_rate",
            "Share of a model's recent answers that fell into a repetition loop",
            ["backend", "model"],
            registry=self.registry,
        )
        self.loop_store_errors = Counter(
            "gateway_loop_store_errors_total",
            "Redis failed while reading or writing a loop marker (memory used instead)",
            ["op"],
            registry=self.registry,
        )
        self.loop_degraded = Gauge(
            "gateway_loop_degraded",
            "1 while a model's recent loop rate is above the alert level",
            ["backend", "model"],
            registry=self.registry,
        )
        self.upstream_busy = Counter(
            "gateway_upstream_busy_total",
            "Backend answered busy (429/503) when opening a stream; not counted "
            "as a circuit-breaker failure",
            ["backend", "outcome"],  # retried | gave_up
            registry=self.registry,
        )
        self.client_gone_waiting = Counter(
            "gateway_client_gone_before_start_total",
            "Requests abandoned by the client before a backend started them",
            registry=self.registry,
        )
        self.inflight = Gauge(
            "gateway_inflight_requests",
            "Concurrent requests at the gateway",
            registry=self.registry,
        )
        self.build_info = Info(
            "gateway_build", "Build and runtime configuration", registry=self.registry
        )

    def set_build_info(self, **kwargs: str) -> None:
        if self.enabled:
            self.build_info.info({k: str(v) for k, v in kwargs.items()})

    def observe_ttft(self, cache: str, backend: str, seconds: float) -> None:
        self.ttft.labels(cache=cache, backend=backend).observe(seconds)

    def observe_e2e(self, cache: str, stream: bool, seconds: float) -> None:
        self.e2e.labels(cache=cache, stream=str(stream).lower()).observe(seconds)

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), "text/plain; version=0.0.4; charset=utf-8"
