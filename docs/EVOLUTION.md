# How this project evolved

This page reconstructs the path from the first working gateway to the measured
system, using the raw screen captures in `screenshots/` (22 Nov, 02:27–03:26).
Those 319 frames are **operational snapshots** of the dashboard, not the
authoritative benchmark. The corrected, reproducible numbers live in
[`RESULTS.md`](RESULTS.md) and
[`bench/results/eks/eks_experiment.md`](../bench/results/eks/eks_experiment.md);
this page is about *how the system got there*.

Representative frames were cropped to remove the browser chrome (which showed
the old admin token in the URL) and committed under `docs/screenshots/`. The
unmodified originals stay in `screenshots/` and are gitignored. OCR of all 319
frames is in
[`bench/results/screenshot_timeline.csv`](../bench/results/screenshot_timeline.csv).

![Dashboard timeline](screenshots/evolution-timeline.svg)

The stable signal is not the hit rate — it moves with the workload. It is the
gap between the green dashed line (p95 on a hit) and the orange line (p95 on a
miss). That gap closes from ~03:17, when 50 clients were pointed at two
2-vCPU nodes.

## The phases, in pictures

<table>
<tr>
<td width="33%"><img src="screenshots/evolution-01-cold-smoke.jpeg" width="330"><br>
<b>1 · Cold smoke</b> — 02:29:47<br>
8 requests, 2 hits / 6 misses, <b>25%</b><br>
p95 41 ms hit / 196 ms miss<br>
<i>Nothing cached yet; a hit is already 5× faster.</i></td>
<td width="33%"><img src="screenshots/evolution-02-mixed-load.jpeg" width="330"><br>
<b>2 · First repeat load</b> — 02:43:48<br>
93 requests, 12 hits / 32 misses / 49 bypass, <b>27%</b><br>
p95 389 ms / 501 ms<br>
<i>Paraphrase-heavy and still cold: most traffic goes upstream.</i></td>
<td width="33%"><img src="screenshots/evolution-03-exact-hits.jpeg" width="330"><br>
<b>3 · Exact-repeat burst</b> — 02:44:34<br>
80 requests, 48 hits / 1 miss / 31 bypass, <b>98%</b><br>
p95 7 ms / 141 ms<br>
<i>Same prompts again: exact/alias hits, not semantic recall.</i></td>
</tr>
<tr>
<td><img src="screenshots/evolution-04-warming.jpeg" width="330"><br>
<b>4 · Warmed and serving</b> — 02:59:51<br>
140 requests, 99 hits / 38 misses / 3 bypass, <b>72%</b><br>
p95 304 ms / 614 ms<br>
<i>The cache absorbs most of a mixed corpus.</i></td>
<td><img src="screenshots/evolution-05-50-concurrent.jpeg" width="330"><br>
<b>5 · 50 concurrent</b> — 03:20:42<br>
97 requests, 37 hits / 33 misses / 27 bypass, <b>53%</b><br>
p95 <b>1.41 s</b> / <b>1.46 s</b><br>
<i>p95 hit ≈ p95 miss: queueing, not lookup, sets the tail.</i></td>
<td><img src="screenshots/evolution-06-large-run.jpeg" width="330"><br>
<b>6 · Large cumulative run</b> — 03:26:29<br>
845 requests, 694 hits / 126 misses / 25 bypass, <b>85%</b><br>
p95 943 ms / 1.87 s<br>
<i>Big totals, but the hit tail still waits behind saturated CPU.</i></td>
</tr>
</table>

## What the captures show

| phase | frame | requests | hit / miss / bypass | hit rate* | p95 hit | p95 miss | reading |
|---|---|---:|---|---:|---:|---:|---|
| cold smoke | 02:29:47 | 8 | 2 / 6 / — | 25.0% | 41 ms | 196 ms | empty cache; `n=2` hits |
| paraphrase-heavy, cold | 02:43:48 | 93 | 12 / 32 / 49 | 27.3% | 389 ms | 501 ms | most prompts unseen |
| exact-repeat burst | 02:44:34 | 80 | 48 / 1 / 31 | 98.0% | 7 ms | 141 ms | same prompts repeated |
| steady repeats | 02:46:09 | 265 | 226 / 39 / — | 85.3% | 181 ms | 363 ms | cache warm under repeat load |
| new prompt set | 02:52:25 | 182 | 68 / 111 / 3 | 38.0% | 569 ms | 793 ms | semantic path not finding matches |
| exact flood | 02:53:11 | 78 | 77 / 1 / — | 98.7% | 32 ms | 161 ms | one small set, repeated |
| mixed, warmed | 02:59:51 | 140 | 99 / 38 / 3 | 72.3% | 304 ms | 614 ms | cache absorbs the majority |
| larger run | 03:02:58 | 430 | 345 / 63 / 22 | 84.6% | 565 ms | 868 ms | high cumulative hit rate |
| **50 concurrent** | **03:20:42** | 97 | 37 / 33 / 27 | 52.9% | **1.41 s** | **1.46 s** | **tail collapsed; hit ≈ miss** |
| 50 concurrent, end | 03:26:29 | 845 | 694 / 126 / 25 | 84.6% | 943 ms | 1.87 s | large totals, 1–2 s tail |
| **now (post-fix)** | live | 90 | 43 / 47 / 0 | 47.8% | **70 ms** | **195 ms** | p50 **2.3 ms** / 173 ms |

\* Hit rate is `hits / (hits + misses)`, excluding bypassed requests. The
dashboard's own tile does the same. "—" means OCR did not recover the bypass
count for that frame; the hit and miss counts are still exact. Every row is one
frame, not an aggregate; the counters reset when the cache is flushed or the
page is reloaded.

Across all 147 parsed frames: 15 had a p95 hit under 100 ms, 41 were
100–500 ms, 56 were 500 ms–1 s, and 35 were above 1 s. Every frame above 1 s
falls between 03:17:43 and 03:24:58; no earlier frame has a hit tail that slow.
The frames are correlated (many per minute), so this is a description of the
session, not 147 independent samples.

The last row is a **43-second live window**, not a benchmark: 30 cold
canonicals (30 misses), then 30 unseen paraphrases (13 similarity hits = 43.3%),
then 30 exact repeats (30 hits). That live window is why a single "hit rate"
number is meaningless without the workload mix. The old three-repetition
43–54% figure that used the same label is retracted: it mixed first-sight
paraphrases with later repeats. The corrected three-class run (bypass vs
exact-only vs semantic behind generation-fenced flushes) is now in
[`RESULTS.md`](RESULTS.md) and
[`bench/results/eks/eks_experiment.md`](../bench/results/eks/eks_experiment.md).

## Flowgraph

```mermaid
flowchart TD
    A["<b>v1 · laptop prototype</b><br/>FastAPI · Redis · in-process FastEmbed<br/>SSE · failover · token buckets · /metrics"]
    B["<b>v2 · semantic cache</b><br/>cosine 0.84 · numeric/negation/antonym guards<br/>exact fast path · alias pointers · single-flight"]
    C["<b>v3 · first EKS run</b><br/>2× t4g.small · NodePort (no ELB)<br/>50 concurrent · token in dashboard URL"]
    D["<b>v4 · scale-out</b><br/>embedding Deployment · 2 gateway replicas<br/>separate cache / limiter Redis"]

    E{"Investigation<br/>03:17–03:26 captures"}
    F["<b>cache problem</b><br/>budget wrapped the <i>whole</i> lookup<br/>and skipped misses were never stored"]
    G["<b>capacity problem</b><br/>50 clients on 2× t4g.small<br/>p95 hit ≈ p95 miss"]

    H["<b>v5 · fixes</b><br/>budget → embedding only · CacheWriter<br/>atomic hosted cap + refund<br/>session cookie · login throttle · IP allow-list"]
    I["<b>v6 · corrected run</b><br/>25 concurrent · 3 reps · shuffled arm order<br/>report generated from JSONL · min/median/max"]
    J["<b>now</b><br/>3-node EKS · bypass vs exact-only vs semantic<br/>first-sight 39–44% attempted (18–31% e2e)<br/>repeat traffic 8.9× faster wall"]

    A --> B --> C --> D --> E
    E -->|"semantic hit rate low"| F
    E -->|"tail 1.4 s on hits too"| G
    F --> H
    G --> H
    H --> I --> J

    classDef early fill:#eef6ff,stroke:#5794f2,color:#1f2328;
    classDef bug fill:#fff0f0,stroke:#cf222e,color:#82071e;
    classDef fix fill:#eefbf1,stroke:#1a7f37,color:#0a3622;
    classDef now fill:#f6f8fa,stroke:#1f2328,color:#1f2328;
    class A,B,C,D early;
    class E,F,G bug;
    class H,I fix;
    class J now;
```

The two branches matter: the cache bug made the **semantic path look useless**,
while the capacity problem made **even a hit slow**. Fixing only one would have
produced a misleading result. The earlier 50-concurrent result — cache slower
than bypass on a repeat-heavy workload — was the first problem; the 1.4 s hit
tail was the second.

## Earlier vs now

| | Earlier (captures, pre-fix) | Now |
|---|---|---|
| semantic lookup budget | wrapped exact + alias + embedding | embedding only; exact/alias never bounded |
| skipped misses | discarded → cache never warmed | queued to `CacheWriter`, stored in background |
| concurrency | 50 clients on 2× t4g.small | 25 clients, HPAs pinned during the run |
| topology | generator, mock, and Redis shared the two service nodes | generator, mock, and Redis on a dedicated third node; service nodes run only gateway + embedding |
| hit-tail behavior | p95 hit 1.41 s ≈ p95 miss 1.46 s | p95 hit 70 ms vs miss 195 ms (live sample) |
| paid-call cap | check-then-record race (TOCTOU) | atomic `reserve()`, refund when a free backend serves |
| admin auth | token in URL; raw token in cookie | login form, random session id, HttpOnly cookie, throttled, IP allow-list |
| measurement | one run, dashboard counters | 3 reps, shuffled arms, min/median/max, report from JSONL |
| mean latency | `wall / requests` (1/throughput) | mean per-request `total_ms` |
| cache scope headers | similarity + reason leaked in global scope | both suppressed in global scope |

## The live dashboard now

![Live dashboard](screenshots/dashboard.jpeg)

This is the post-fix UI on the EKS stack: session cookie, no token in the URL,
p50 hit 2.3 ms vs miss 173 ms, and 43 upstream calls avoided in a 90-request
window. The recent-request table shows only metadata — prompt text is never
rendered.

## Current request path

```mermaid
flowchart LR
    C[client] --> A[API key → tenant]
    A --> RL[Redis Lua token bucket<br/>requests + tokens]
    RL --> EX{exact / alias<br/>Redis GET}
    EX -->|hit| R1[replay cached answer]
    EX -->|miss| B{budget check<br/>embedding only}
    B -->|within 500 ms| SEM[embed → cosine → guards]
    SEM -->|hit| R1
    SEM -->|miss| SF[single-flight on<br/>nearest neighbour]
    B -->|exceeded| SF
    SF --> RT{router}
    RT -->|free slot| L[Ollama / mock local]
    RT -->|spill to paid| H[hosted backend<br/>atomic paid-call ceiling]
    L --> W[CacheWriter<br/>background embed + store]
    H --> W
    W --> E[(Redis cache)]
    E -.->|next request| EX
    R1 --> S[SSE with finalization<br/>before DONE]
    L --> S
    H --> S
```

When the hosted budget is exhausted, the router is called with
`allow_hosted=False`: free local backends still serve, and a request with no
local capacity fails rather than overspending. The cap is not a spill valve.

## Reading the captures honestly

- A dashboard tile is a **rolling, per-process** view. With two gateway
  replicas, a frame shows only the replica the browser is pinned to. The final
  report uses three shuffled repetitions and reads the JSONL artifacts, not the
  dashboard.
- High overall hit rates in the captures are driven by **exact repeats**. The
  benchmark splits "seen" from "unseen paraphrase" for that reason. A 98% frame
  is a repeat burst, not evidence of 98% semantic recall.
- The `p95 hit ≈ p95 miss` frame is the clearest evidence of **CPU saturation**:
  a healthy cache has a large gap between those two lines. It is not evidence
  that cache hits were actually computed slowly.
- The low semantic hit rate in the 02:50–02:52 frames is the **budget bug**:
  the lookup timeout covered exact/alias work too, and skipped misses were
  dropped. The fix is described in [`DESIGN.md`](DESIGN.md); the corrected
  measurement is in [`RESULTS.md`](RESULTS.md).
- No capture is used as a source of headline numbers. They are evidence of the
  states the system passed through. The only numbers quoted here are read from
  the OCR CSV or from the live `/admin/stats` call, and each row names its frame.

## Reproduce this page

```bash
# OCR all 319 frames (cached in bench/results/screenshot_ocr/)
python bench/screenshot_timeline.py

# Rebuild the SVG from the CSV
python bench/screenshot_evolution_chart.py
```

The raw `screenshots/` folder is 214 MB of near-duplicate frames and is
gitignored. The six representative crops and the SVG are committed. The OCR
cache is gitignored too; it is rebuilt on demand.
