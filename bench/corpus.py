"""Benchmark corpus: 40 topics, one canonical prompt and three paraphrases.

The corpus is deliberately adversarial. Six topic pairs are near-neighbours
where a bi-encoder can score a wrong pair above 0.90:

    token bucket / leaky bucket
    p95 / p99
    429 / 503
    database index / covering index
    RDB+AOF / replication
    enable persistence / disable persistence
    semantic cache / exact-match cache
    circuit breaker / retries
    SSE / WebSocket
    load balancing / rate limiting
    embeddings / fine-tuning
    vector database / cosine similarity
    canary / blue-green
    JWT / session cookies

The sweep in `threshold_sweep.py` measures both paraphrase recall and these
cross-topic collisions. Nothing here is tuned to make the cache look good:
hard negatives are expected to collide, and the report says so.

Run `python -m bench.corpus` to regenerate `bench/data/corpus.jsonl`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PromptGroup:
    id: str
    topic: str
    canonical: str
    paraphrases: tuple[str, str, str]
    # If set, this topic is intentionally confusable with another group.
    hard_negative_of: str | None = None


GROUPS: tuple[PromptGroup, ...] = (
    PromptGroup(
        "g01",
        "token bucket rate limiting",
        "How does a token bucket rate limiter work and what does burst size control?",
        (
            "Explain the token bucket algorithm for rate limiting, including what the burst capacity means.",
            "In a token bucket limiter, what is the role of the bucket size and refill rate?",
            "Why would I choose a token bucket instead of a fixed window for API rate limiting?",
        ),
    ),
    PromptGroup(
        "g02",
        "leaky bucket rate limiting",
        "How does a leaky bucket rate limiter smooth traffic and why is burst handling different?",
        (
            "Explain the leaky bucket algorithm and how it enforces a steady output rate.",
            "What does a leaky bucket do with bursts of requests compared with a token bucket?",
            "When should I use leaky bucket shaping for an API instead of a token bucket?",
        ),
        hard_negative_of="g01",
    ),
    PromptGroup(
        "g03",
        "p95 latency",
        "What does p95 latency mean and why does the tail matter more than the average?",
        (
            "Explain 95th percentile response time and why averages hide slow requests.",
            "Why should an SLO track p95 latency instead of mean latency?",
            "How should I interpret the 95th percentile for an API?",
        ),
    ),
    PromptGroup(
        "g04",
        "p99 latency",
        "What does p99 latency mean and when should I alert on the 99th percentile?",
        (
            "Explain 99th percentile response time and why it is noisier than p95.",
            "When is p99 a better SLO than p95 for a backend service?",
            "How should I interpret the 99th percentile for an API?",
        ),
        hard_negative_of="g03",
    ),
    PromptGroup(
        "g05",
        "HTTP 429",
        "What does an HTTP 429 response mean and how should a client retry it?",
        (
            "Explain status code 429 Too Many Requests and the correct retry behavior.",
            "Why does my API return 429 and when should the client back off?",
            "How is a 429 different from other server errors, and what should the client do?",
        ),
    ),
    PromptGroup(
        "g06",
        "HTTP 503",
        "What does an HTTP 503 response mean and how should a client handle it?",
        (
            "Explain status code 503 Service Unavailable and the right retry policy.",
            "Why does my API return 503 and when should the client back off?",
            "How is a 503 different from a throttling response, and what should the client do?",
        ),
        hard_negative_of="g05",
    ),
    PromptGroup(
        "g07",
        "database index",
        "How does a database index speed up queries and what does it cost on writes?",
        (
            "Explain why adding an index makes reads faster but slows inserts and updates.",
            "What is the tradeoff of creating an index on a relational database column?",
            "When should I add an index to a SQL table?",
        ),
    ),
    PromptGroup(
        "g08",
        "covering index",
        "What is a covering index and why can it avoid a table lookup?",
        (
            "Explain how a covering index serves a query entirely from the index.",
            "Why is a covering index faster than a regular secondary index?",
            "How do I design an index so a query never touches the table?",
        ),
        hard_negative_of="g07",
    ),
    PromptGroup(
        "g09",
        "Redis persistence: RDB vs AOF",
        "Should I use Redis RDB snapshots or AOF for persistence, and what are the tradeoffs?",
        (
            "Compare Redis RDB and AOF persistence in terms of durability and recovery time.",
            "Which Redis persistence mode is safer, RDB snapshots or append-only file?",
            "How do I choose between RDB and AOF in Redis?",
        ),
    ),
    PromptGroup(
        "g10",
        "Redis replication",
        "How does Redis replication work and what happens to reads when a replica lags?",
        (
            "Explain Redis primary-replica replication and the risk of reading stale data.",
            "What consistency guarantees does Redis replication provide?",
            "Why can a Redis replica serve stale reads when replication lags?",
        ),
        hard_negative_of="g09",
    ),
    PromptGroup(
        "g11",
        "enable Redis persistence",
        "How do I enable Redis persistence in production?",
        (
            "What steps enable Redis persistence safely in production?",
            "How should I enable persistence so Redis data survives a restart?",
            "What is the recommended way to enable Redis persistence?",
        ),
    ),
    PromptGroup(
        "g12",
        "disable Redis persistence",
        "How do I disable Redis persistence for a pure cache?",
        (
            "What steps disable Redis persistence for a cache deployment?",
            "How should I disable persistence so Redis never writes snapshots?",
            "What is the recommended way to disable Redis persistence?",
        ),
        hard_negative_of="g11",
    ),
    PromptGroup(
        "g13",
        "semantic cache",
        "How does a semantic cache use embeddings to serve similar prompts?",
        (
            "Explain semantic caching for LLM requests and how it finds near-duplicate prompts.",
            "Why is a semantic cache different from an exact-match response cache?",
            "What similarity threshold should a semantic cache use for LLM responses?",
        ),
    ),
    PromptGroup(
        "g14",
        "exact-match response cache",
        "How does an exact-match cache for API responses work and when does it miss?",
        (
            "Explain response caching keyed by the full normalized request.",
            "Why does an exact-match cache miss when the prompt changes by one word?",
            "When is exact-match caching enough compared with semantic caching?",
        ),
        hard_negative_of="g13",
    ),
    PromptGroup(
        "g15",
        "circuit breaker",
        "How does a circuit breaker protect a service from a failing dependency?",
        (
            "Explain the closed, open, and half-open states of a circuit breaker.",
            "Why should I use a circuit breaker instead of retrying every failed call?",
            "What thresholds should open a circuit breaker for an upstream API?",
        ),
    ),
    PromptGroup(
        "g16",
        "retries with backoff",
        "How should I implement retries with exponential backoff and jitter?",
        (
            "Explain why exponential backoff needs random jitter to avoid retry storms.",
            "What is a safe retry policy for a transient upstream failure?",
            "How do I cap retries so a failing dependency is not hammered?",
        ),
        hard_negative_of="g15",
    ),
    PromptGroup(
        "g17",
        "server-sent events",
        "How does server-sent events streaming work for LLM token output?",
        (
            "Explain SSE and why it is used to stream chat completions.",
            "What is the difference between an SSE stream and a normal JSON response?",
            "How do I parse server-sent events from an OpenAI-compatible API?",
        ),
    ),
    PromptGroup(
        "g18",
        "WebSocket streaming",
        "When should I use a WebSocket instead of server-sent events?",
        (
            "Compare WebSockets and SSE for real-time server push.",
            "Why would a chat application choose WebSocket over SSE?",
            "What are the tradeoffs of WebSocket versus SSE for streaming?",
        ),
        hard_negative_of="g17",
    ),
    PromptGroup(
        "g19",
        "load balancing",
        "How does a load balancer distribute traffic across backend instances?",
        (
            "Explain round-robin and least-connections load balancing.",
            "Why does a load balancer need health checks?",
            "What algorithm should a layer 7 load balancer use for HTTP traffic?",
        ),
    ),
    PromptGroup(
        "g20",
        "per-tenant rate limiting",
        "How does per-tenant rate limiting protect an API from abuse?",
        (
            "Explain how to enforce request quotas for each API tenant.",
            "Why should rate limits be applied per tenant instead of globally?",
            "What should an API return when a tenant exceeds its rate limit?",
        ),
        hard_negative_of="g19",
    ),
    PromptGroup(
        "g21",
        "text embeddings",
        "What are text embeddings and how are they used for semantic search?",
        (
            "Explain how an embedding model turns text into vectors for retrieval.",
            "Why do embeddings capture meaning better than keyword matching?",
            "How do I choose an embedding model for a search index?",
        ),
    ),
    PromptGroup(
        "g22",
        "fine-tuning",
        "When should I fine-tune a language model instead of using retrieval or prompting?",
        (
            "Explain the tradeoffs of fine-tuning versus RAG for a domain-specific task.",
            "Why is fine-tuning a poor way to add fresh factual knowledge?",
            "What kind of behavior changes justify fine-tuning an LLM?",
        ),
        hard_negative_of="g21",
    ),
    PromptGroup(
        "g23",
        "vector database",
        "What does a vector database do that a relational database cannot?",
        (
            "Explain how a vector database stores and queries embeddings.",
            "Why can't I just use a normal SQL database for embedding search?",
            "When should I introduce a vector database into my stack?",
        ),
    ),
    PromptGroup(
        "g24",
        "cosine similarity",
        "How does cosine similarity compare two embedding vectors?",
        (
            "Explain why cosine similarity ignores vector magnitude.",
            "What is a good cosine similarity threshold for near-duplicate text?",
            "How is cosine similarity different from Euclidean distance?",
        ),
        hard_negative_of="g23",
    ),
    PromptGroup(
        "g25",
        "connection pooling",
        "Why does a database connection pool matter under high concurrency?",
        (
            "Explain how connection pooling reduces latency and prevents overload.",
            "What happens when the connection pool is exhausted?",
            "How should I size a database connection pool for a web service?",
        ),
    ),
    PromptGroup(
        "g26",
        "backpressure",
        "What is backpressure and how should a service apply it to overload?",
        (
            "Explain backpressure versus unbounded queueing in a streaming system.",
            "Why is rejecting work early better than letting a queue grow?",
            "How do I implement backpressure when an upstream is slower than my service?",
        ),
    ),
    PromptGroup(
        "g27",
        "idempotency keys",
        "How do idempotency keys make retries safe for a payments API?",
        (
            "Explain idempotency keys and how to deduplicate a repeated POST request.",
            "Why should a payment endpoint accept an idempotency key?",
            "What happens if a client retries with the same idempotency key?",
        ),
    ),
    PromptGroup(
        "g28",
        "observability",
        "What is observability and how do metrics, logs, and traces fit together?",
        (
            "Explain the three pillars of observability for a backend service.",
            "Why do logs alone fail to explain a slow distributed request?",
            "How should I instrument a service for metrics, logs, and tracing?",
        ),
    ),
    PromptGroup(
        "g29",
        "distributed tracing",
        "How does distributed tracing follow a request across microservices?",
        (
            "Explain trace IDs and spans in a distributed system.",
            "Why is distributed tracing necessary when services call each other?",
            "How do I propagate trace context across HTTP calls?",
        ),
        hard_negative_of="g28",
    ),
    PromptGroup(
        "g30",
        "structured logging",
        "Why should production services emit structured JSON logs?",
        (
            "Explain the advantages of structured logging over plain text lines.",
            "How do JSON logs make request correlation and alerting easier?",
            "What fields should every structured log line include?",
        ),
    ),
    PromptGroup(
        "g31",
        "Kubernetes HPA",
        "How does the Kubernetes horizontal pod autoscaler decide when to add pods?",
        (
            "Explain how HPA scales a deployment based on CPU or custom metrics.",
            "Why does HPA lag behind a sudden traffic spike?",
            "How should I configure a horizontal pod autoscaler for an API?",
        ),
    ),
    PromptGroup(
        "g32",
        "readiness and liveness probes",
        "What is the difference between a Kubernetes readiness probe and a liveness probe?",
        (
            "Explain why a readiness probe should fail while a liveness probe stays healthy.",
            "How do readiness and liveness probes affect pod restarts and traffic?",
            "When should a pod be removed from service endpoints versus restarted?",
        ),
    ),
    PromptGroup(
        "g33",
        "canary deployment",
        "How does a canary deployment limit the blast radius of a bad release?",
        (
            "Explain canary releases and how traffic is shifted gradually.",
            "Why is a canary safer than deploying to every instance at once?",
            "What metrics should gate a canary rollout?",
        ),
    ),
    PromptGroup(
        "g34",
        "blue-green deployment",
        "How does a blue-green deployment switch traffic between two environments?",
        (
            "Explain blue-green releases and how rollback works.",
            "Why does blue-green deployment need two identical production environments?",
            "When is blue-green better than a rolling deployment?",
        ),
        hard_negative_of="g33",
    ),
    PromptGroup(
        "g35",
        "JWT authentication",
        "How does a JWT authenticate a user without a server-side session?",
        (
            "Explain the structure of a JSON Web Token and how it is verified.",
            "Why can a JWT be validated without hitting the session store?",
            "What are the security risks of using JWTs for authentication?",
        ),
    ),
    PromptGroup(
        "g36",
        "session cookies",
        "How do session cookies authenticate a user and how are they revoked?",
        (
            "Explain server-side sessions and why a cookie only stores an opaque ID.",
            "Why is revoking a session cookie easier than revoking a JWT?",
            "When should I use sessions instead of tokens for authentication?",
        ),
        hard_negative_of="g35",
    ),
    PromptGroup(
        "g37",
        "prompt injection",
        "What is prompt injection and how do I defend an LLM application against it?",
        (
            "Explain how untrusted text can hijack an LLM prompt.",
            "Why is prompt injection hard to fix with a system prompt alone?",
            "What defenses reduce the risk of indirect prompt injection in a RAG app?",
        ),
    ),
    PromptGroup(
        "g38",
        "RAG chunking",
        "How should I chunk documents for a retrieval-augmented generation pipeline?",
        (
            "Explain chunk size and overlap tradeoffs for RAG retrieval.",
            "Why does bad chunking hurt retrieval quality in a RAG system?",
            "What chunking strategy works for long technical documents in RAG?",
        ),
    ),
    PromptGroup(
        "g39",
        "reranking",
        "What does a reranker add to a retrieval pipeline after vector search?",
        (
            "Explain cross-encoder reranking and why it improves search relevance.",
            "Why retrieve many candidates and rerank only the top few?",
            "When is a reranker worth the extra latency in a RAG system?",
        ),
    ),
    PromptGroup(
        "g40",
        "hybrid search",
        "Why does hybrid search combine BM25 with dense vector retrieval?",
        (
            "Explain how keyword search and embeddings complement each other.",
            "When does BM25 beat a vector index for retrieval?",
            "How should I merge BM25 and vector scores in a hybrid search system?",
        ),
    ),
)


def iter_requests() -> list[dict]:
    """Flatten the corpus into the 160 requests used by the benchmark."""
    out: list[dict] = []
    for group in GROUPS:
        out.append(
            {
                "id": f"{group.id}-c",
                "group": group.id,
                "topic": group.topic,
                "kind": "canonical",
                "prompt": group.canonical,
                "hard_negative_of": group.hard_negative_of,
            }
        )
        for index, prompt in enumerate(group.paraphrases, start=1):
            out.append(
                {
                    "id": f"{group.id}-p{index}",
                    "group": group.id,
                    "topic": group.topic,
                    "kind": "paraphrase",
                    "prompt": prompt,
                    "hard_negative_of": group.hard_negative_of,
                }
            )
    return out


def write_jsonl(path: str | Path | None = None) -> Path:
    target = Path(path) if path else Path(__file__).parent / "data" / "corpus.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w") as fh:
        for record in iter_requests():
            fh.write(json.dumps(record) + "\n")
    return target


if __name__ == "__main__":
    target = write_jsonl()
    print(f"wrote {len(iter_requests())} prompts to {target}")
    print(f"{len(GROUPS)} groups x (1 canonical + 3 paraphrases)")
