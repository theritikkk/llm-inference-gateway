"""Holdout hard negatives, written separately from the tuning corpus.

The guards (numeric / negation / antonym) were built by looking at collisions
in `bench/corpus.py`. That is in-sample. This file is a fresh set of
confusable pairs that were *not* used to pick the threshold or the guard
rules, so it is a fairer test of whether they generalise.

It is deliberately small (15 groups). It is a sanity check, not a benchmark.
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
    hard_negative_of: str | None = None


GROUPS: tuple[PromptGroup, ...] = (
    PromptGroup(
        "h01",
        "mutex vs semaphore",
        "What is the difference between a mutex and a semaphore?",
        (
            "When should I use a mutex instead of a semaphore?",
            "Explain how a counting semaphore differs from a binary mutex.",
            "Why does a mutex have ownership but a semaphore does not?",
        ),
    ),
    PromptGroup(
        "h02",
        "deadlock vs livelock",
        "How is a livelock different from a deadlock?",
        (
            "Why can two threads livelock without ever blocking?",
            "Explain the difference between deadlock and livelock in concurrent systems.",
            "What causes a livelock and how do I detect it?",
        ),
        hard_negative_of="h01",
    ),
    PromptGroup(
        "h03",
        "TCP vs UDP",
        "When should I choose UDP over TCP?",
        (
            "Why would a video call use UDP instead of TCP?",
            "Explain the tradeoffs between TCP and UDP for real-time traffic.",
            "What does UDP give up compared with TCP?",
        ),
    ),
    PromptGroup(
        "h04",
        "HTTP 401 vs 403",
        "What is the difference between HTTP 401 and 403?",
        (
            "Why does a 403 mean I am authenticated but not allowed?",
            "Explain when an API should return 401 instead of 403.",
            "Is 401 about authentication and 403 about authorization?",
        ),
        hard_negative_of="h03",
    ),
    PromptGroup(
        "h05",
        "HTTP 200 vs 204",
        "When should an API return 204 instead of 200?",
        (
            "Why use 204 No Content for a successful DELETE?",
            "Explain the difference between a 200 and a 204 response.",
            "Does a 204 response include a body?",
        ),
        hard_negative_of="h04",
    ),
    PromptGroup(
        "h06",
        "horizontal vs vertical scaling",
        "What is the difference between horizontal and vertical scaling?",
        (
            "When should I scale out instead of scaling up?",
            "Explain the tradeoffs of adding machines versus making one machine bigger.",
            "Why does horizontal scaling need stateless services?",
        ),
    ),
    PromptGroup(
        "h07",
        "sharding vs partitioning",
        "How is sharding different from partitioning a database?",
        (
            "Is sharding just partitioning across machines?",
            "Explain the difference between table partitioning and sharding.",
            "When does partitioning become sharding?",
        ),
        hard_negative_of="h06",
    ),
    PromptGroup(
        "h08",
        "eventual vs strong consistency",
        "What does eventual consistency give up compared with strong consistency?",
        (
            "Why do distributed databases choose eventual consistency?",
            "Explain the tradeoff between strong and eventual consistency.",
            "When is eventual consistency unacceptable?",
        ),
    ),
    PromptGroup(
        "h09",
        "read-through vs write-through cache",
        "How does a read-through cache differ from a write-through cache?",
        (
            "Explain the difference between read-through and write-through caching.",
            "When should I use read-through instead of write-through?",
            "Which cache pattern keeps the cache and database in sync on writes?",
        ),
        hard_negative_of="h08",
    ),
    PromptGroup(
        "h10",
        "cache-aside vs read-through",
        "What is the difference between cache-aside and read-through caching?",
        (
            "Why is cache-aside also called lazy loading?",
            "Explain cache-aside versus read-through with an example.",
            "Which pattern puts the cache lookup in the application?",
        ),
        hard_negative_of="h09",
    ),
    PromptGroup(
        "h11",
        "liveness vs readiness probe",
        "What is the difference between a liveness probe and a readiness probe?",
        (
            "Why does a failing readiness probe stop traffic but a liveness probe restart the pod?",
            "Explain when to use a liveness probe instead of a readiness probe.",
            "Should a slow dependency fail readiness or liveness?",
        ),
    ),
    PromptGroup(
        "h12",
        "blue-green vs canary",
        "How does a canary release differ from blue-green deployment?",
        (
            "Why use a canary instead of switching blue-green at once?",
            "Explain the difference between blue-green and canary deployments.",
            "Which deployment sends a small percentage of traffic to the new version?",
        ),
        hard_negative_of="h11",
    ),
    PromptGroup(
        "h13",
        "idempotent vs safe methods",
        "What is the difference between a safe and an idempotent HTTP method?",
        (
            "Why is PUT idempotent but POST is not?",
            "Explain safe versus idempotent methods with examples.",
            "Is DELETE idempotent even though it changes state?",
        ),
    ),
    PromptGroup(
        "h14",
        "optimistic vs pessimistic locking",
        "When should I use optimistic locking instead of pessimistic locking?",
        (
            "Explain the tradeoff between optimistic and pessimistic concurrency control.",
            "Why does optimistic locking retry on conflict?",
            "Which locking strategy is better under high contention?",
        ),
        hard_negative_of="h13",
    ),
    PromptGroup(
        "h15",
        "batch vs stream processing",
        "What is the difference between batch processing and stream processing?",
        (
            "When should I use streaming instead of a nightly batch job?",
            "Explain the tradeoffs between batch and stream processing.",
            "Why does stream processing have higher operational cost?",
        ),
        hard_negative_of="h14",
    ),
)


def iter_requests() -> list[dict]:
    out: list[dict] = []
    for g in GROUPS:
        out.append(
            {
                "id": f"{g.id}-c",
                "group": g.id,
                "topic": g.topic,
                "kind": "canonical",
                "prompt": g.canonical,
            }
        )
        for i, p in enumerate(g.paraphrases, start=1):
            out.append(
                {
                    "id": f"{g.id}-p{i}",
                    "group": g.id,
                    "topic": g.topic,
                    "kind": "paraphrase",
                    "prompt": p,
                }
            )
    return out


def main() -> None:
    path = Path(__file__).resolve().parent / "data" / "holdout.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        for rec in iter_requests():
            fh.write(json.dumps(rec) + "\n")
    print(f"wrote {path} ({len(iter_requests())} prompts, {len(GROUPS)} groups)")


if __name__ == "__main__":
    main()
