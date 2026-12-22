# Experiment 1: overload and the bounded queue

**Question.** What happens when 1,000 requests arrive together and the backend
can serve only 100 at a time? And under steady load from half to ten times
capacity?

**Short answer (after round 3).** Set `max_wait_s` from the clients'
deadline and the gateway runs at capacity under any overload with no missed
deadlines (round 2 below). Since round 3 the defaults are also safe: no
feedback loop, 0 work for departed clients, misses down from about 13,000 to
about 750 per steady run, more requests served in total than the original code
(4,157-4,224 vs 3,446-3,672), but at 10x still fewer than the original
(5.2-6.2 vs 6.6-7.3 req/s), because the default budget (the 30 s queue
timeout) equals the clients' deadline exactly. Recommended config:
`max_wait_s` = client deadline - typical request time - margin, and
`expected_service_s` = typical request time.

**Short answer (after round 2).** With the gateway told how long clients
will wait (`max_wait_s` 15 = 30 s deadline - 10 s request - 5 s margin), it
holds goodput at capacity under 2x and 10x load (10.9 and 9.8 req/s against
2.1-3.7 and 6.6-7.3 before), no admitted request misses its deadline, every
other request is refused in 0.00-0.04 s with a Retry-After of 16-20 s, and the
backend does no work for departed clients. A cold burst is handled perfectly
only when the gateway is also given a starting guess of the request duration;
without one it admits 400 requests that then miss the deadline. And with the
defaults (no `max_wait_s`), goodput at 10x is still below the original code's,
for a reason found in round 2 (abandoned streams teach the gateway that
requests are short). Details below.

**Short answer (round 1).** The original gateway never refuses: it keeps every
client waiting until it gives up, and then the backend still starts work for
hundreds of clients who have already left. The round-1 changes fix the
refusal path (a capped queue answers 503 + Retry-After in about 1 s in a burst
and 0.01-0.04 s under steady load), the correctness bugs (spill that waited, a
timeout per backend, a probe leak, a hidden pool), and work for departed
clients (from about 400 requests started for nobody per burst to 0). **They do
not improve goodput under sustained overload, and with an unlimited queue they
make it worse**: a strict FIFO queue whose wait reaches the client deadline
serves almost nobody in time. A capped queue of 200 is exactly at the edge for
a 30 s deadline and 10 s requests. Round 2 (not run yet) addresses both.

## Setup

| | |
|---|---|
| Backend | `fake_backend.py`: OpenAI-compatible SSE, **100 slots**, 100 tokens, first after 0.1 s then one per 0.1 s (about 10 s per request). Answers 503 at once when all slots are busy (never queues). Stops generating when the caller disconnects. Logs start, end, tokens and outcome per request. |
| Gateway | `uvicorn gateway.asgi:app`, one process, `--backlog 4096`. One backend: `max_concurrency` 100, `admission` "queue", `first_token_timeout_s` 30, `stream_idle_timeout_s` 30. Cache off (`GATEWAY_CACHE_ENABLED=0`, plus the bypass header), embedder `hashing` (nothing loaded), Redis 8.12.2 on 6390 for the rate limiter, tenant limits 10^8 rpm so no 429 can occur (none did). Exact config: `gateway_backends.json` in every run directory. |
| Load | `loadgen.py`: open loop (send times fixed in advance), aiohttp with **no client connection limit**, uvloop. Unique prompt per request (`rid=<id>` plus a random nonce). Client deadline **30 s from the scheduled send time**; at the deadline the client closes the connection. |
| Scenarios | `burst`: 1,000 requests at t = 0. `steady`: 5, 10, 20, 100, then 5 req/s, 120 s each (0.5x, 1x, 2x, 10x, 0.5x of the 10 req/s capacity; 16,800 requests). |
| Repeats | 3 per scenario per variant, each on a freshly started backend and gateway, Redis db flushed. Seeds 20261223, 20261224, 20261225 (`--seed 20261222 + rep`). |
| Variants | `baseline`: commit `441d35e` (gateway code unchanged). `after`: commit `cd8cf2c` (round-1 changes). `after_nocancel`: `cd8cf2c` with `GATEWAY_CANCEL_ON_DISCONNECT=0`. `round2`: commit `fb79fab`. Scenario suffixes: `_q200` `"max_queue": 200`; `_wait15` `"max_wait_s": 15`; `_hint10` `"expected_service_s": 10`. |
| Machine | Apple M3, 8 cores, 16 GB, macOS 27.2.1, on AC power. Python 3.11.11, FastAPI 0.166.0, Starlette 1.10.0, uvicorn 0.56.0, httpx 0.29.0, aiohttp 3.14.5, uvloop 0.24.0, redis-py 8.2.0. Load generator, gateway and backend all on this one machine. |
| OS setting | `kern.ipc.somaxconn` raised from 128 to 4096 (`sudo sysctl -w`, reset at reboot). At 128 a control burst lost 133 of 1,000 connections in the kernel before any server saw them. |

There is no model, GPU or generation setting: the backend is synthetic on
purpose, so every wait measured is the gateway's.

## Commands

```bash
# baseline: run from a worktree at the unchanged commit
git worktree add --detach /tmp/wt 441d35e
cd /tmp/wt && PYTHON=$OLDPWD/.venv/bin/python VARIANT=baseline REPS=3 \
  SCENARIOS="burst_unlimited steady" RESULTS=$OLDPWD/experiments/overload_queue/results \
  bash experiments/overload_queue/run_matrix.sh
# after (commit cd8cf2c)
VARIANT=after REPS=3 SCENARIOS="burst_unlimited burst_q200 steady steady_q200" \
  bash experiments/overload_queue/run_matrix.sh
GATEWAY_CANCEL_ON_DISCONNECT=0 VARIANT=after_nocancel REPS=3 \
  SCENARIOS="burst_unlimited steady" bash experiments/overload_queue/run_matrix.sh
# round 2 (commit fb79fab)
VARIANT=round2 REPS=3 SCENARIOS="burst_unlimited burst_wait15 burst_wait15_hint10 steady steady_wait15" \
  bash experiments/overload_queue/run_matrix.sh
# tables and graphs
python experiments/overload_queue/analyze.py experiments/overload_queue/results
# the code-reading checks, on the router as it was
PYTHONPATH=src:. python experiments/overload_queue/confirm_router.py
```

## What the code did before (checked, then confirmed by running it)

| # | Finding | Confirmed how |
|---|---|---|
| 1 | Any number of requests could wait; 30 s hard-coded | 1,000 waiters at once (`confirm_router.py`) |
| 2 | `admission: spill` was never read: spill backends queued too | a spill backend waited the full timeout |
| 3 | The 30 s applied per backend, one after another | 2 backends x 0.3 s = 0.6 s |
| 4 | The 503 after a timeout had no Retry-After | header absent |
| 5 | A client that left while queued stayed queued, then took a slot | 3 departed clients all started on the backend; in the burst, 387-432 per run |
| 6 | A newcomer could take a freed slot ahead of an older waiter | only when it arrives in the same event-loop tick as the release; a test with slightly different timing did not show it |
| 7 | httpx's default pool (100 connections, 5 s wait) was a second, hidden queue | `max_concurrency` 150: the backend never saw more than 100; 50 got 503 after 5.3 s, recorded as backend transport errors |
| 8 | A cancelled waiter kept a half-open circuit probe | probe count 0 -> 1 after the cancel |

## Round-1 changes (commit `cd8cf2c`)

- `max_queue` (default 0 = unlimited, as before) and `queue_timeout_s` (default
  30, as before) per backend. The cap is checked before joining, with no await
  between check and join, so it is exact under simultaneous arrivals.
- `spill` never waits. A request joins **one** queue (shortest expected wait)
  and all waiting shares **one deadline**.
- FIFO with direct hand-off: a freed slot goes to the oldest waiter.
- Refusals happen before any byte is streamed: 503 `no_backend_available`,
  `Retry-After`, and `x-gateway-refusal: queue_full | queue_timeout |
  circuit_open | all_busy`. Tenant rate limits stay 429.
- Retry-After = (waiting + 1) x mean service time / slots, mean service time
  an EWMA (alpha 0.2) of slot hold times, stretched by a random 0-25 %.
- A queued request is cancelled when its client disconnects
  (`GATEWAY_CANCEL_ON_DISCONNECT`, default on; uvicorn does not do this).
- The circuit permit is taken after the slot, not before the wait.
- The upstream pool is `max_concurrency` + 8 connections.
- Metrics: `gateway_backend_queue_length`, `gateway_backend_queue_wait_seconds{outcome}`,
  `gateway_admission_refusals_total{reason}`, `gateway_client_gone_before_start_total`.
- 18 new tests (`tests/test_admission_queue.py`): the cap, timeouts, one
  deadline, spill, FIFO hand-off, cancellation (including a slot handed over at
  the instant of cancel), slot release after errors, 1,000 simultaneous
  arrivals, the Retry-After estimate, pool sizing, config validation, and the
  disconnect cancel. Full suite: 388 passed.

## Results

Ranges are min-max over the 3 runs; latency percentiles are the median of the
3 runs' p50/p95/p99. Full per-run numbers: `results/summary.md`,
`results/summary.json`. Raw data: every run directory.

### Burst of 1,000

| variant | ok within 30 s | refused | client gave up | time to refusal p50/p95/p99 | requests started on the backend after their client left |
|---|---|---|---|---|---|
| baseline | 200 | 0 | 800 | - | 428, 387, 432 |
| after, unlimited queue | 200 | 0 | 800 | - | 0, 1, 0 |
| after, unlimited, cancel off | 200 | 0 | 800 | - | 429, 491, 465 |
| after, `max_queue` 200 | 200 | 700 | 100 | 0.99 / 1.10 / 1.10 s | 0, 0, 0 |

- Only 200 succeed in every variant: the third batch of 100 starts at about
  20.2 s and ends at about 30.3 s, just after the 30 s deadline. With the cap,
  those 100 are the "client gave up" column.
- The cap turns 700 silent 30 s waits into 503s in about 1 s. The 1 s is the
  gateway parsing, authenticating and rate-limit-checking 1,000 requests on one
  event loop (one Redis call each); it is not queueing.
- Retry-After in the burst was 7-8 s, while the real wait for a place was
  about 20 s. At t = 1 s no request has finished, so the estimate used its
  fallback service time (queue_timeout_s / 10 = 3 s) instead of the real 10 s.
  **The estimate is wrong at a cold start.**
- Cancel-on-disconnect is what removes the work for departed clients: with it
  off, the new code starts 429-491 requests for nobody, like the baseline.

### Steady load (capacity 10 req/s), goodput = ok within 30 s per second

| variant | 0.5x | 1x | 2x | 10x | back to 0.5x | recovery after 10x |
|---|---|---|---|---|---|---|
| baseline | 5.0 | 9.9-10.0 | 2.1-3.7 | **6.6-7.3** | 4.6 | 40-48 s |
| after, unlimited | 5.0 | 10.0 | 2.9-3.0 | **0-2.5** | 4.6 | 50 s |
| after, unlimited, cancel off | 5.0 | 10.0 | 2.8-2.9 | 0.0-2.5 | 4.6 | 9-50 s |
| after, `max_queue` 200 | 5.0 | 10.0 | **5.7-6.0** | 1.5-2.2 | 5.0 | 40 s |

| variant | backend slot-seconds spent after the client left (per run) | refusals at 10x | time to refusal at 2x/10x p50 |
|---|---|---|---|
| baseline | 311, 355, 259 | 6-29 | 26-30 s |
| after, unlimited | 281, 713, 630 | 3-4,240 | 29 s |
| after, `max_queue` 200 | **5, 5, 4** | 10,798-10,800 | **0.01 / 0.00 s** |

What this shows, including what goes against the hypothesis:

1. **Below capacity nothing changes**, as it should (0.5x and 1x identical).
2. **A capped queue answers fast and wastes almost no backend work** (4-5
   slot-seconds against 259-713), and at 2x doubles goodput (5.7-6.0 against
   2.1-3.7 req/s). Retry-After under steady load was 23-26 s, against a real
   wait of about 20 s plus the 0-25 % spread.
3. **At 10x, the baseline has the best goodput (6.6-7.3 req/s), and the fixed
   FIFO queue the worst (0-2.5).** With an unlimited FIFO queue every request
   waits about as long as the deadline, so most get a slot with about 1 s left,
   stream for that second and are abandoned (`after` rep 2-3: 15,750 admitted,
   0 timed out in the queue, 0 ok at 10x). The baseline was not strictly FIFO:
   a newcomer could grab a freed slot (finding 6), so some fresh requests were
   served at once. That unfairness accidentally protected goodput.
4. **`max_queue` 200 is exactly at the edge**: 200 waiting / 100 slots x 10 s
   = 20 s of queue + 10 s of service = 30 s = the deadline. At 10x the
   requests that are admitted finish at p50 29.98 s and a third miss. The cap
   must be sized from the deadline, not picked as a round number.
5. **The circuit breaker opened under overload in 4 of 9 unlimited-queue runs
   of the new code** (`after` rep 1; `after_nocancel` rep 1-3; 3,534-4,368
   `circuit_open` refusals each) and in none of the baseline runs. Cause: when
   a client leaves mid-stream the gateway frees its slot at once and the
   hand-off sends the next request immediately, before the backend has freed
   its own slot, so the backend answers 503 "all slots busy" (3-9 per run), and
   those 503s count as backend failures. The baseline had the same race, but
   its waiter woke a little later. This is a real defect: an overloaded backend
   saying "busy" is not a broken backend. It also adds run-to-run variance to
   the unlimited-queue rows above.
6. Recovery after 10x (all requests ok with normal TTFT again) took 40-50 s in
   every variant except one `nocancel` run (9 s, during an open circuit). It is
   dominated by draining what was already queued.

## Round 2 (commit `fb79fab`)

Changes, each answering a round-1 finding:

- **Refuse waits that cannot finish in time** (finding 3-4): `max_wait_s`
  (default: the queue timeout). A request whose expected wait is longer is
  refused at once (`wait_too_long`) instead of joining.
- **Busy is not broken** (finding 5): a 429/503 from the backend is retried
  once on the same slot after about 0.1 s (0.05-0.15 s, random) and never
  counts as a circuit-breaker failure; if still busy, 503 `backend_busy`.
  Other 5xx, connection errors and timeouts still count.
- **Cold-start estimate** (Retry-After 7-8 s vs a real 20 s): before any
  request has completed, the service time is `expected_service_s` (default
  queue_timeout_s / 10), raised to the age of the oldest running request.
- **Wait estimate from slot ages** (found by a smoke test before the runs, not
  in round 1): the round-1 formula (W + 1) x S / slots assumes requests finish
  at spread-out times. In a burst they finish together, so waiter 101 on 100
  slots waits 2 S, not 1.01 S; with the old formula a smoke run admitted 50
  requests that missed the deadline. The estimate now works out when each
  running request's slot frees (S - its age) and gives the newcomer the
  (W mod slots)-th of those, W div slots turns later.
- A backend that failed this request in phase 1 is not queued on again.
- Tests: 396 pass (8 new).

### Burst of 1,000 (3 runs each; identical counts in all 3)

| variant | ok | refused | missed the deadline | time to refusal p50/p95/p99 | Retry-After p50 (max) | backend work for departed clients (slot-s) |
|---|---|---|---|---|---|---|
| baseline | 200 | 0 | 800 | - | - | 44-50 |
| round 1, `max_queue` 200 | 200 | 700 | 100 | 0.99/1.10/1.10 s | 7 (8) s | 4-17 |
| round 2, defaults | 200 | 0 | 800 | - | - | 10-38 |
| round 2, `max_wait_s` 15 | 200 | 400 | **400** | 1.04/1.12/1.13 s | 20 (23) s | 6-8 |
| round 2, `max_wait_s` 15 + `expected_service_s` 10 | 200 | **800** | **0** | 0.92/1.11/1.16 s | 22-23 (25) s | **0** |

- With the starting guess the burst is handled as well as it can be: the 200
  that can finish do, the other 800 hear no within about 1 s, and the backend
  does no wasted work.
- **Without a guess it is wrong at a cold start:** the gateway guesses 3 s
  (queue_timeout_s / 10) and admits 400 waiters it expects to wait under 15 s;
  they would have waited 20-30 s. No request has finished in the first second,
  so nothing better is known. The guess is a number the operator knows (the
  typical generation time); a gateway restarted under a burst needs it.
- Retry-After is now 20-25 s; the next slot actually frees at about 20 s.
- Defaults (no `max_wait_s`) behave as in round 1 in a burst.

### Steady load, goodput (ok within 30 s per second; capacity 10)

| variant | 0.5x | 1x | 2x | 10x | back to 0.5x | recovery after 10x |
|---|---|---|---|---|---|---|
| baseline | 5.0 | 9.9-10.0 | 2.1-3.7 | 6.6-7.3 | 4.6 | 40-48 s |
| round 1, unlimited | 5.0 | 10.0 | 2.9-3.0 | 0-2.5 | 4.6 | 50 s |
| round 1, `max_queue` 200 | 5.0 | 10.0 | 5.7-6.0 | 1.5-2.2 | 5.0 | 40 s |
| round 2, defaults | 5.0 | 10.0 | 4.5-6.7 | 3.6-4.1 | 4.7 | 35 s |
| round 2, `max_wait_s` 15 | 5.0 | 10.0 | **10.9-11.0** | **9.8** | **5.0** | **30 s** |

| variant | missed the deadline (all phases) | refused | time to refusal p50/p99 at 10x | Retry-After at 10x p50 (max) | ok e2e p50/p99 at 10x | departed-client slot-s |
|---|---|---|---|---|---|---|
| round 2, defaults | 5,413-5,769 | 7,695-7,770 | 0.00/0.14 s | 69 (242) s | 21.1/30.0 s | 35-44 |
| round 2, `max_wait_s` 15 | **0** | 11,898-11,913 | 0.00/0.04 s | 17 (20) s | 25.2/25.3 s | **0** |

- **With `max_wait_s` 15 the gateway runs at capacity under any overload**
  and nobody it admits misses the deadline: every admitted request waits about
  15 s and finishes at about 25 s. Goodput at 2x reads 10.9 (above 10) because
  phases are counted by send time: requests sent at the end of the 2x phase
  are served from the queue during the next phase.
- The queue held steady at 146-148 waiters at 2x and 10x, the size a
  15 s wait allows on 100 slots of 10 s, worked out by the gateway rather than
  configured.
- **The circuit breaker never opened** (0 `circuit_open` in 6 runs, against 4
  of 9 in round 1). The backend's busy 503 happened 4 times per default run and
  each time the one retry succeeded; it did not happen in the `max_wait_s` runs.
- **With the defaults, goodput at 10x (3.6-4.1) is still below the original
  code's (6.6-7.3)**, and Retry-After reached 242 s. Cause, from the logs:
  with the default limit (the 30 s queue timeout, equal to the client
  deadline) admitted requests wait close to 30 s, so their clients give up
  about 1 s into the stream. The gateway learns the service time from slot
  hold times, so it learns that requests take about 1 s (median backend hold
  at 10x: 1.00 s, 2,620 of 3,312 cancelled; with `max_wait_s` 15: 10.15 s,
  0 cancelled). It then expects short waits, admits more (queue up to 1,938-1,961 in the 3 runs),
  and more clients give up: a feedback loop. The fix is to learn only from
  requests that finished normally, not from ones cut short by the client.
  **Not done in round 2**; the code and results here are as measured.
- The gateway cannot know the client deadline unless told. `max_wait_s` is
  that knowledge in config; a per-request deadline header would be the general
  form.

## Round 3 (commit `f7aa5e9`)

Changes, answering the round-2 finding:

- The service time is learned only from requests that ran to the end
  (`success`). A stream cut short by its client, or one that failed, is no
  longer counted.
- Without `max_wait_s`, a request is refused unless it is expected to
  *finish* (wait + its own service time) within `queue_timeout_s` of
  arriving; before, it only had to *start* in time.
- Tests: 398 pass (2 new).

Runs: defaults only (`burst_unlimited`, `steady`), 3 each.

| steady, defaults | 2x goodput | 10x goodput | ok, all phases | missed the deadline | refused | Retry-After at 10x p50 (max) | departed-client slot-s |
|---|---|---|---|---|---|---|---|
| baseline | 2.1-3.7 | 6.6-7.3 | 3,446-3,672 | 13,099-13,345 | 7-29 | - | 259-355 |
| round 2 | 4.5-6.7 | 3.6-4.1 | 3,336-3,644 | 5,413-5,769 | 7,695-7,770 | 69 (242) s | 35-44 |
| **round 3** | **8.9-9.5** | **5.2-6.2** | **4,157-4,224** | **718-783** | 11,853-11,864 | 23 (26) s | **1.2-1.3** |
| round 2, `max_wait_s` 15 | 10.9-11.0 | 9.8 | 4,887-4,902 | 0 | 11,898-11,913 | 17 (20) s | 0 |

- The feedback loop is gone: Retry-After is 23-26 s (it was up to 242 s), the
  backend did 1.2-1.3 slot-seconds of work for departed clients, and there
  were no busy 503s.
- **As predicted before the run, the default sits on the edge:** admitted
  requests finish at p50 29.95 s against a 30 s client deadline, so 435-563
  per run at 10x still miss it. At 10x the defaults therefore serve fewer
  than the original code (5.2-6.2 vs 6.6-7.3 req/s), though more over the
  whole run. The gateway cannot know the client's deadline unless it is told;
  `max_wait_s` (or, in future, a per-request deadline header) is how.
- The burst with defaults is unchanged (200 ok, 800 missed): with no request
  finished yet, the default guess (3 s) admits everyone. A burst needs
  `expected_service_s` (round 2).

### Graphs

- `results/burst_outcomes.png`: outcome per variant.
- `results/burst_time_to_answer.png`: when clients get an answer.
- `results/steady_queue.png`: queue length over time, every run.
- `results/steady_goodput.png`: goodput per phase.
- `results/departed_work.png`: backend work after the client left.

## Design decisions (and how to defend them)

- **Why refuse instead of queue?** A request that will finish after the
  client's deadline is worth nothing, but it still costs a slot. Refusing it
  early is cheaper for both sides, and Retry-After lets a client choose.
- **Why check the cap before joining?** Checking after (join, then count)
  lets a burst overshoot. Here check and join happen with no await in between
  on one event loop, so the cap is exact without a lock.
- **Why FIFO with hand-off?** Fairness and a bounded worst case. Round 1 shows
  the cost: under sustained overload FIFO serves the oldest request, which is
  the one most likely to miss its deadline. The usual answers are a queue
  sized from the deadline, refusing when the expected wait is too long, or
  serving newest-first under overload (round 2 options).
- **Why Retry-After from the queue rather than a fixed value?** It tells a
  client roughly when it would actually be served; the random 0-25 % keeps
  clients refused together from coming back together. Round 1 found its
  weakness: with no finished request yet, the estimate has nothing to go on.
- **Why cancel on disconnect?** uvicorn does not cancel a handler when its
  client leaves; without this, the gateway queues and then starts work for
  nobody, which with a real model is a full prompt computation.
- **Why a fake backend?** So that the backend is never the variable: exact
  capacity, exact service time, and an exact count of work for departed
  clients. The cost: no GPU behaviour (no slowdown as batches grow).

## Limitations

- `max_wait_s` 15 and `expected_service_s` 10 were chosen from the known
  deadline (30 s) and request time (10 s) of this test. They are seconds, so
  they stay right when slots or traffic change, but they still have to match
  the real clients and model.
- The fake backend's requests all take the same 10 s; real generation times
  vary, which makes every wait estimate less accurate than here.

- One machine: load generator, gateway and backend share 8 cores. The gateway
  is one process.
- The load generator is one Python process. At 100 req/s in the baseline runs
  it sent requests up to 0.87 s late (p99 0.26 s) and its event loop stalled up
  to 1.05 s (run 1); in every other run sends were at most 0.12 s late. Late
  sends count against the deadline, so they can only lower success.
- The 30 s queue timeout equals the 30 s client deadline, and the third burst
  batch ends about 0.3 s after it; small timing changes move results at these
  edges.
- Clients never retry. Real clients do, and retries add load.
- The baseline queue length is an estimate (gateway in-flight minus backend
  running); the new code reads its own gauge.
- The work-for-departed-clients figures count slot time and tokens; with a
  real model, each request started for nobody also costs its prompt
  computation, which the fake backend does not model.
- 3 runs per configuration; differences between variants are large compared
  with the spread except where the circuit breaker opened (finding 5).
