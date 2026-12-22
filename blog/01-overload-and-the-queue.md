---
title: "1,000 requests, 100 slots: three rounds of fixing my LLM gateway's queue"
description: "I overloaded my LLM gateway on purpose, measured what happened, fixed it, and found that my first fix made things worse. Notes on queues, deadlines and Retry-After."
date: 2026-12-23
tags: [llm, inference, gateway, load-testing, queueing]
---

# 1,000 requests, 100 slots: three rounds of fixing my LLM gateway's queue

My LLM inference gateway sits between clients and model backends: it
authenticates, rate-limits, caches, and routes each chat request to a
backend that has a free slot. This post asks a simple question: **what does it
do when far more requests arrive than the backend can serve?**

The honest answer turned out to be "nothing useful," and it took three rounds
of changes to fix. The first round made one important number worse. Here is
the whole story, with the numbers, including the parts I got wrong.

## The setup

To measure the gateway, and not a model, I used a fake backend:

- **100 slots**, and **10 s per request** (100 tokens, one every 0.1 s). So the
  capacity is exactly **10 requests per second**.
- When all slots are busy it answers `503` at once. It never queues.
- It logs when each request started and ended, so I can count work done for
  clients who had already left.

The load generator is **open loop**: send times are fixed in advance and do
not wait for answers, like real independent users. Every client gives up
after **30 s**. Everything ran on one Apple M3 laptop, 3 runs per
configuration.

Two scenarios:

- **Burst:** 1,000 requests at the same instant.
- **Steady:** 2 minutes each at 0.5x, 1x, 2x, 10x, then 0.5x of capacity
  (16,800 requests).

The number that matters is **goodput: requests answered within the client's
30 s, per second.** A response that arrives after the client gave up is not
throughput, it is waste.

## What the original code did

I read the code first, then confirmed each point by running it. Eight problems:

1. **The queue had no limit.** In the burst, 1,000 requests were waiting at once.
2. **`admission: spill` was ignored.** Backends meant to never wait queued anyway.
3. **The 30 s timeout applied per backend**, one after another.
4. **No Retry-After** on the 503.
5. **A client that left while queued stayed in the queue,** then took a slot.
   In each burst, **387-432 requests started on the backend after their client
   had already gone.**
6. **A newcomer could grab a freed slot** ahead of a request that had already
   waited, if it arrived at the right instant.
7. **httpx's default connection pool (100 connections) was a hidden second queue.**
8. A cancelled waiter could keep a circuit-breaker probe.

In practice it never refused anything. It made clients wait 30 s and time out:
in the burst, 200 answered, **800 gave up, 0 refused.**

Under steady load at 10x, the original code answered **6.6-7.3 requests/s in
time**, and about **13,000 requests per run** missed their deadline.

## Round 1: a bounded, fair queue (and a surprise)

The obvious fixes:

- A **cap** on the queue (`max_queue`) and a **503 with Retry-After** when full.
  The refusal reason goes in a header (`x-gateway-refusal`).
- **First-in, first-out with direct hand-off:** a freed slot goes to the oldest
  waiter, so a newcomer can never overtake it.
- **Cancel the wait when the client disconnects.** (uvicorn does not do this for you.)
- **One deadline** across all backends; spill never waits; a connection pool
  sized to the backend.
- Retry-After **estimated from the queue** rather than a fixed number:
  roughly (people ahead of you + 1) x average service time / slots.

Some of it worked exactly as hoped:

- With a cap of 200, the burst got **700 fast refusals (in about 1 s)** instead
  of 700 silent 30-second waits.
- Work for departed clients **dropped to 0**. With the disconnect cancel turned
  off, it came straight back (429-491 per burst).

But at 10x load, **goodput collapsed to 0-2.5 requests/s**, worse than the
code I was "fixing." The reason is classic, and I should have seen it coming:

> With a strict FIFO queue whose wait is as long as the client's deadline,
> every request waits about 29 s, gets a slot with about 1 s left, and its
> client hangs up. The server stays 100 % busy serving people who have left.

The old code was accidentally *unfair*: a newcomer could grab a freed slot
(problem 6 above), so some fresh requests got through. That
unfairness had been protecting goodput.

Two more things went wrong in round 1:

- **The circuit breaker opened under overload** in 4 of 9 runs (never before),
  refusing about 4,000 requests each time. My instant hand-off sent the next
  request before the backend had freed its own slot. The backend said
  "busy" (503), and the gateway counted "busy" as "broken."
- **Retry-After was wrong at the start:** 7-8 s when the real wait was about
  20 s. In the first second nothing has finished, so the estimate had nothing
  to measure.

A cap of 200 was no cure either: 200 waiting / 100 slots x 10 s = 20 s of
waiting + 10 s of work = exactly the 30 s deadline. A third of admitted
requests still missed it. **A queue limit has to come from the deadline, not
from a round number.**

## Round 2: refuse what cannot finish in time

The fix is to stop measuring the queue in *requests* and start measuring it
in *seconds*:

- **`max_wait_s`:** if a request's expected wait is longer than this, refuse it
  at once (`wait_too_long`). I set it to 30 s deadline - 10 s of work - 5 s
  margin = **15 s**.
- **Busy is not broken:** a backend `429`/`503` gets one quick retry on the
  same slot and never counts against the circuit breaker. Real errors still do.
- **A starting guess** for the service time (`expected_service_s`), used until
  the first requests finish, and raised to the age of the oldest running
  request.

A smoke test before the real runs caught one more mistake. My wait formula,
(W + 1) x S / slots, assumes requests finish at evenly spread times. In a
burst they all start together and **finish together**, so waiter number 101
on 100 slots waits two full service times, not one. The estimate now works out
when each *running* request's slot will free (service time minus its age),
which is exact for bursts and the same as before for spread-out traffic.

Results with `max_wait_s = 15`:

| steady load | 2x | 10x | missed deadline (per run) | wasted backend work |
|---|---|---|---|---|
| original code | 2.1-3.7 | 6.6-7.3 | 13,099-13,345 | 259-355 slot-s |
| round 1, FIFO | 2.9-3.0 | 0-2.5 | 9,564-14,100 | 281-713 slot-s |
| **round 2, max_wait 15 s** | **10.9-11.0** | **9.8** | **0** | **0** |

(Goodput at 2x reads slightly above 10 because phases are counted by send time:
requests sent at the end of the 2x phase are served during the next one.)

- **Full capacity even at 10x overload,** and nobody who was admitted missed
  their deadline: they all finished at about 25 s.
- Everyone else got a `503` in **0.00-0.04 s** with a Retry-After of 16-20 s.
- The queue settled at about 147 waiters by itself. I never configured a length.
- The circuit breaker never opened.

![Goodput by load level](img/overload_goodput.png)

The burst, too, was handled perfectly, **but only with the starting guess**:

| 1,000-request burst | answered | refused at once | gave up at 30 s |
|---|---|---|---|
| original | 200 | 0 | 800 |
| max_queue 200 | 200 | 700 | 100 |
| max_wait 15 s, no guess | 200 | 400 | **400** |
| **max_wait 15 s + 10 s guess** | **200** | **800** | **0** |

![Burst outcomes](img/overload_burst.png)

Without the guess, a freshly started gateway cannot know requests take 10 s
until one has finished, so it admits 400 that will not make it. The guess is
a number an operator knows: the typical generation time.

## Round 3: a feedback loop in the defaults

With the default settings (no `max_wait_s`), round 2 still did worse than the
original at 10x, and Retry-After reached **242 s**. The logs explained why:

1. By default, waits could approach the 30 s queue timeout, which is also the
   client deadline. So clients hung up about 1 s into their answer.
2. The gateway learned "how long a request takes" from those cut-off streams.
   It learned **1.00 s instead of 10 s** (2,620 of 3,312 requests cancelled).
3. Believing requests were short, it expected short waits, admitted more
   (the queue grew to 1,867), and more clients hung up.

**The fix:** learn the service time only from requests that ran to the end. I
also made the default limit "expected to *finish* within the queue timeout"
instead of "expected to *start*."

![Queue length over time](img/overload_queue_length.png)

After round 3, the defaults are safe: no feedback loop, 1.2-1.3 slot-seconds of
wasted work, misses down from about 13,000 to about 750 per run, and more
requests served in total than the original (4,157-4,224 vs 3,446-3,672).
**But at 10x specifically, the defaults still answer fewer than the original
(5.2-6.2 vs 6.6-7.3 req/s).** I predicted this before the run: the default
budget (30 s) is exactly the clients' deadline, so admitted requests finish at
29.95 s and some just miss. The gateway cannot know a client's deadline unless
it is told, and that is exactly what `max_wait_s` is for.

## What I would tell someone building one

- **Measure goodput, not throughput.** A response after the client's deadline
  is pure cost.
- **Bound the queue in seconds, from the deadline.** "Expected wait + service
  time must fit in the client's budget." A request count is only right for
  one service time.
- **A fair FIFO queue can be the worst choice under overload.** It serves the
  oldest request, which is the one most likely to be abandoned.
- **Cancel queued work when the client leaves.** Your framework may not.
- **Overloaded is not broken.** Do not let "busy" responses trip a circuit breaker.
- **Never learn from cut-off requests.** An estimate fed by abandoned work
  turns overload into a feedback loop.
- **Have a cold-start guess.** A restarted gateway knows nothing until the
  first request finishes.
- **Test your estimate against bursts.** Formulas that assume spread-out
  arrivals are wrong when everything starts at once.

The config I ended up recommending for a backend:

```json
{
  "admission": "queue",
  "max_wait_s": 15,
  "expected_service_s": 10
}
```

with `max_wait_s` = client deadline - typical request time - a margin, and
`expected_service_s` = typical request time.

## Limitations

- One laptop runs the load generator, the gateway and the fake backend. At
  100 req/s in the first baseline run, the load generator sent requests up to
  0.87 s late; late sends only make results look worse, and both versions used
  the same generator.
- The fake backend's requests all take exactly 10 s. Real generation times
  vary, which makes every wait estimate less accurate.
- Clients never retry. Real ones do, which adds load.
- 3 runs per configuration. The differences above are large compared with the
  spread between runs, except where the circuit breaker opened in round 1.

All scripts, raw data, exact commands, commit hashes and seeds are in the
repository under `experiments/overload_queue/`.
