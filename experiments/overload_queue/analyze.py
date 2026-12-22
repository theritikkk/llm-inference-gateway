"""Summarise and plot the overload runs.

    python experiments/overload_queue/analyze.py experiments/overload_queue/results

Reads results/<variant>/<scenario>/rep<k>/{requests.jsonl.gz, backend.jsonl.gz,
samples.jsonl, loadgen_meta.json} and writes results/summary.json,
results/summary.md and results/*.png. Every number comes from the raw files;
nothing is smoothed or dropped. Percentiles are nearest-rank.

Definitions
- ok: the stream finished ([DONE]) before the 30 s client deadline.
- refused: an HTTP error status (503/429) before the deadline.
- deadline: the client was still waiting (or streaming) at 30 s and left.
- time to refusal: from the scheduled send time to the error response.
- backend work for departed clients: backend slot-seconds and tokens spent on
  a request after its client had left (the client's t_end for a "deadline"
  request). The fake backend emits token i at t_start + ttft + i * interval,
  so tokens after departure are counted exactly from that schedule.
- queue length: the gateway's gateway_backend_queue_length gauge when the
  build has it; otherwise (baseline) gateway in-flight requests minus the
  backend's running requests, which counts the same waiting requests plus
  any request between admission and its first token (at most ~0.1 s each).
- recovery (steady): after the 10x phase ends, the time until the first
  request R of the last phase such that R and every later request finished ok
  with TTFT below 2x the p95 TTFT of the first 0.5x phase.
"""

from __future__ import annotations

import gzip
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

TTFT_S = 0.1
INTERVAL_S = 0.1
TOKENS = 100


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, round(p / 100 * len(xs) + 0.5) - 1))
    return xs[k]


def dist(xs: list[float]) -> dict:
    return {
        "n": len(xs),
        "p50": pct(xs, 50),
        "p95": pct(xs, 95),
        "p99": pct(xs, 99),
        "max": max(xs) if xs else None,
    }


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists() and path.with_name(path.name + ".gz").exists():
        path = path.with_name(path.name + ".gz")
    op = gzip.open if path.suffix == ".gz" else open
    with op(path, "rt") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def departed_work(reqs: list[dict], backend: list[dict]) -> dict:
    left = {r["rid"]: r["t_end"] for r in reqs if r["outcome"] == "deadline"}
    slot_s = 0.0
    tokens = 0
    started_after = 0
    for b in backend:
        if b.get("outcome") == "rejected" or b.get("rid") not in left:
            continue
        t_left = left[b["rid"]]
        if b["t_start"] >= t_left:
            started_after += 1
        slot_s += max(0.0, b["t_end"] - max(b["t_start"], t_left))
        for i in range(b["tokens"]):
            if b["t_start"] + TTFT_S + i * INTERVAL_S > t_left:
                tokens += 1
    total_slot = sum(b["t_end"] - b["t_start"] for b in backend if b.get("outcome") != "rejected")
    return {
        "slot_seconds_after_client_left": round(slot_s, 2),
        "tokens_after_client_left": tokens,
        "requests_started_after_client_left": started_after,
        "total_backend_slot_seconds": round(total_slot, 2),
    }


def queue_series(samples: list[dict], t0: float) -> list[tuple[float, float, str]]:
    out = []
    for s in samples:
        gw = s.get("gw") or {}
        q = [v for k, v in gw.items() if k.startswith("gateway_backend_queue_length")]
        if q:
            out.append((s["t"] - t0, sum(q), "gauge"))
            continue
        inflight = gw.get("gateway_inflight_requests")
        be = (s.get("be") or {}).get("active")
        if inflight is not None and be is not None:
            out.append((s["t"] - t0, max(0.0, inflight - be), "estimate"))
    return out


def sender_health(reqs: list[dict], samples: list[dict]) -> dict:
    late = [r["t_sent"] - r["t_sched"] for r in reqs]
    return {
        "send_late_max_s": round(max(late), 4) if late else None,
        "sends_late_over_100ms": sum(1 for x in late if x > 0.1),
        "loop_lag_max_s": max((s.get("loop_lag_max_s", 0) for s in samples), default=None),
        "connection_errors": sum(1 for r in reqs if r.get("exc")),
    }


def summarize_rep(rep: Path) -> dict:
    reqs = load_jsonl(rep / "requests.jsonl.gz")
    backend = load_jsonl(rep / "backend.jsonl.gz")
    samples = load_jsonl(rep / "samples.jsonl")
    meta = json.loads((rep / "loadgen_meta.json").read_text())
    t0 = meta["t0"]
    out: dict = {"sender": sender_health(reqs, samples)}
    phases: dict[str, list[dict]] = defaultdict(list)
    for r in reqs:
        phases[r["phase"]].append(r)
    out["phases"] = {}
    for ph, rs in sorted(phases.items()):
        ok = [r for r in rs if r["outcome"] == "ok"]
        refused = [r for r in rs if r["outcome"] == "refused"]
        dur = (max(r["t_sched"] for r in rs) - min(r["t_sched"] for r in rs)) or None
        out["phases"][ph] = {
            "requests": len(rs),
            "outcomes": dict(Counter(r["outcome"] for r in rs)),
            "statuses": dict(Counter(str(r.get("status")) for r in rs)),
            "refusal_reasons": dict(Counter(r.get("refusal") or r.get("code") for r in refused)),
            "ok_rate": round(len(ok) / len(rs), 4),
            "goodput_rps": round(len(ok) / dur, 3) if dur else None,
            "e2e_ok_s": dist([r["t_end"] - r["t_sched"] for r in ok]),
            "ttft_ok_s": dist([r["t_first"] - r["t_sched"] for r in ok if "t_first" in r]),
            "time_to_refusal_s": dist([r["t_end"] - r["t_sched"] for r in refused]),
            "retry_after_s": dist(
                [float(r["retry_after"]) for r in refused if r.get("retry_after")]
            ),
        }
    out["departed"] = departed_work(reqs, backend)
    q = queue_series(samples, t0)
    out["queue"] = {
        "source": q[0][2] if q else None,
        "max": max((v for _, v, _ in q), default=None),
    }
    # Recovery: only for the steady schedule (phase names p0_..p4_).
    names = sorted(phases)
    if len(names) == 5:
        first = phases[names[0]]
        base_p95 = pct([r["t_first"] - r["t_sched"] for r in first if "t_first" in r], 95)
        overload_end = max(r["t_sched"] for r in phases[names[3]])
        last = sorted(phases[names[4]], key=lambda r: r["t_sched"])
        good = [r["outcome"] == "ok" and (r["t_first"] - r["t_sched"]) < 2 * base_p95 for r in last]
        rec = None
        for i in range(len(last)):
            if all(good[i:]):
                rec = last[i]["t_sched"] - overload_end
                break
        out["recovery_s"] = round(rec, 2) if rec is not None else None
        out["recovery_ttft_bound_s"] = round(2 * base_p95, 3) if base_p95 else None
        # Queue length when the overload phase ended and when it was last > 0.
        after = [(t, v) for t, v, _ in q if t + t0 >= overload_end]
        nonzero = [t for t, v in after if v > 0.5]
        out["queue_drained_s_after_overload"] = (
            round(max(nonzero) - (overload_end - t0), 1) if nonzero else 0.0
        )
    return out


def spread(vals: list[float | None]) -> dict:
    v = [x for x in vals if x is not None]
    if not v:
        return {"n": 0}
    return {
        "mean": round(statistics.mean(v), 3),
        "min": round(min(v), 3),
        "max": round(max(v), 3),
        "runs": [round(x, 3) for x in v],
    }


def main() -> None:
    root = Path(sys.argv[1])
    summary: dict = {}
    for variant in sorted(p for p in root.iterdir() if p.is_dir() and p.name != "control"):
        for sc in sorted(p for p in variant.iterdir() if p.is_dir()):
            reps = sorted(p for p in sc.iterdir() if (p / "loadgen_meta.json").exists())
            if reps:
                summary.setdefault(variant.name, {})[sc.name] = {
                    p.name: summarize_rep(p) for p in reps
                }
    (root / "summary.json").write_text(json.dumps(summary, indent=1))
    write_md(root, summary)
    try:
        plots(root, summary)
    except ImportError:
        print("matplotlib not installed: no graphs")


def write_md(root: Path, summary: dict) -> None:
    lines = []
    for variant, scs in summary.items():
        for sc, reps in scs.items():
            lines.append(f"## {variant} / {sc} ({len(reps)} runs)\n")
            phases = sorted({ph for r in reps.values() for ph in r["phases"]})
            lines.append(
                "| phase | requests | ok within 30 s | refused | client gave up | "
                "goodput req/s | ok e2e p50/p95/p99 s | time to refusal p50/p95/p99 s |"
            )
            lines.append("|---|---|---|---|---|---|---|---|")
            for ph in phases:
                rs = [r["phases"][ph] for r in reps.values() if ph in r["phases"]]

                def rng(f, rs=rs):
                    v = [f(x) for x in rs]
                    v = [x for x in v if x is not None]
                    if not v:
                        return "-"
                    lo, hi = min(v), max(v)
                    return f"{lo:g}" if lo == hi else f"{lo:g}-{hi:g}"

                def trip(key, rs=rs):
                    parts = []
                    for q in ("p50", "p95", "p99"):
                        v = [x[key][q] for x in rs if x[key][q] is not None]
                        parts.append(f"{statistics.median(v):.2f}" if v else "-")
                    return "/".join(parts)

                lines.append(
                    f"| {ph} | {rng(lambda x: x['requests'])} "
                    f"| {rng(lambda x: x['outcomes'].get('ok', 0))} "
                    f"| {rng(lambda x: x['outcomes'].get('refused', 0))} "
                    f"| {rng(lambda x: x['outcomes'].get('deadline', 0))} "
                    f"| {rng(lambda x: x['goodput_rps'])} "
                    f"| {trip('e2e_ok_s')} | {trip('time_to_refusal_s')} |"
                )
            dep = [r["departed"] for r in reps.values()]
            lines.append("")
            lines.append(
                "Backend work after the client left (per run): slot-seconds "
                + ", ".join(str(d["slot_seconds_after_client_left"]) for d in dep)
                + "; requests started after the client left "
                + ", ".join(str(d["requests_started_after_client_left"]) for d in dep)
                + "; tokens "
                + ", ".join(str(d["tokens_after_client_left"]) for d in dep)
                + "."
            )
            rec = [r.get("recovery_s") for r in reps.values()]
            if any(x is not None for x in rec) or "recovery_s" in next(iter(reps.values())):
                lines.append(
                    "Recovery after 10x (s, per run): " + ", ".join(str(x) for x in rec) + "."
                )
            health = [r["sender"] for r in reps.values()]
            lines.append(
                "Sender: max send lateness "
                + ", ".join(str(h["send_late_max_s"]) for h in health)
                + " s; max event-loop lag "
                + ", ".join(str(h["loop_lag_max_s"]) for h in health)
                + " s; connection errors "
                + ", ".join(str(h["connection_errors"]) for h in health)
                + ".\n"
            )
    (root / "summary.md").write_text("\n".join(lines))


def plots(root: Path, summary: dict) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    order = ["baseline", "after", "after_nocancel", "round2", "round3"]
    variants = sorted(summary, key=lambda v: (order.index(v) if v in order else len(order), v))
    colors = {"ok": "#2a9d8f", "refused": "#e9c46a", "deadline": "#e76f51", "error": "#264653"}

    # 1. Burst outcomes per variant/scenario (mean of runs, min-max whiskers).
    bursts = [(v, sc) for v in variants for sc in summary[v] if sc.startswith("burst")]
    if bursts:
        fig, ax = plt.subplots(figsize=(11, 4.2))
        x = range(len(bursts))
        bottom = [0.0] * len(bursts)
        for oc in ("ok", "refused", "deadline", "error"):
            vals = []
            for v, sc in bursts:
                runs = [
                    r["phases"]["burst"]["outcomes"].get(oc, 0) for r in summary[v][sc].values()
                ]
                vals.append(statistics.mean(runs) if runs else 0)
            ax.bar(x, vals, bottom=bottom, label=oc, color=colors[oc])
            bottom = [b + v for b, v in zip(bottom, vals, strict=True)]
        ax.set_xticks(
            list(x), [f"{v}\n{sc.removeprefix('burst_')}" for v, sc in bursts], fontsize=8
        )
        ax.set_ylabel("requests (mean of runs)")
        ax.set_title("1,000-request burst: outcome within the 30 s client deadline")
        ax.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0))
        fig.tight_layout()
        fig.savefig(root / "burst_outcomes.png", dpi=150)
        plt.close(fig)

        # 2. How fast each outcome arrives (all runs pooled), per variant/scenario.
        fig, ax = plt.subplots(figsize=(8, 4))
        for v, sc in bursts:
            ts = []
            for rep in (root / v / sc).iterdir():
                if (rep / "requests.jsonl.gz").exists():
                    for r in load_jsonl(rep / "requests.jsonl.gz"):
                        ts.append((r["t_end"] - r["t_sched"], r["outcome"]))
            for oc, ls in (("ok", "-"), ("refused", "--")):
                xs = sorted(t for t, o in ts if o == oc)
                if xs:
                    ax.plot(
                        xs, [i / len(ts) for i in range(1, len(xs) + 1)], ls, label=f"{v}/{sc} {oc}"
                    )
        ax.set_xlabel("seconds from send")
        ax.set_ylabel("fraction of all requests")
        ax.set_title("Burst: when clients get an answer (success or refusal)")
        ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(root / "burst_time_to_answer.png", dpi=150)
        plt.close(fig)

    # 3. Steady: queue length over time and goodput per phase.
    steadies = [(v, sc) for v in variants for sc in summary[v] if sc.startswith("steady")]
    if steadies:
        fig, ax = plt.subplots(figsize=(9, 4))
        palette = plt.get_cmap("tab10")
        for k, (v, sc) in enumerate(steadies):
            styles = iter(["-", "--", ":", "-."])
            for rep in sorted((root / v / sc).iterdir()):
                if not (rep / "loadgen_meta.json").exists():
                    continue
                meta = json.loads((rep / "loadgen_meta.json").read_text())
                q = queue_series(load_jsonl(rep / "samples.jsonl"), meta["t0"])
                ax.plot(
                    [t for t, _, _ in q],
                    [v_ for _, v_, _ in q],
                    next(styles, "-"),
                    color=palette(k % 10),
                    lw=0.9,
                    label=f"{v}/{sc}/{rep.name}",
                )
        for edge in (120, 240, 360, 480):
            ax.axvline(edge, color="grey", lw=0.5)
        ax.set_xlabel("seconds (phases: 0.5x, 1x, 2x, 10x, 0.5x)")
        ax.set_ylabel("requests waiting in the gateway")
        ax.set_title("Steady load: gateway queue length")
        ax.legend(fontsize=6)
        fig.tight_layout()
        fig.savefig(root / "steady_queue.png", dpi=150)
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(9, 4))
        width = 0.8 / len(steadies)
        for j, (v, sc) in enumerate(steadies):
            phases = sorted(next(iter(summary[v][sc].values()))["phases"])
            means = [
                statistics.mean(r["phases"][ph]["goodput_rps"] for r in summary[v][sc].values())
                for ph in phases
            ]
            ax.bar([i + j * width for i in range(len(phases))], means, width, label=f"{v}/{sc}")
        ax.set_xticks(
            [i + 0.4 - width / 2 for i in range(5)],
            ["5 rps", "10 rps", "20 rps", "100 rps", "5 rps"],
        )
        ax.axhline(10, color="grey", lw=0.5, ls="--")
        ax.set_ylabel("ok within 30 s, per second")
        ax.set_title("Steady load: goodput (capacity = 10 req/s)")
        ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(root / "steady_goodput.png", dpi=150)
        plt.close(fig)

    # 4. Backend work spent after the client left.
    cells = [(v, sc) for v in variants for sc in summary[v]]
    fig, ax = plt.subplots(figsize=(8, 4))
    vals = [
        statistics.mean(
            r["departed"]["slot_seconds_after_client_left"] for r in summary[v][sc].values()
        )
        for v, sc in cells
    ]
    ax.bar(range(len(cells)), vals, color="#e76f51")
    ax.set_xticks(range(len(cells)), [f"{v}\n{sc}" for v, sc in cells], fontsize=7)
    ax.set_ylabel("backend slot-seconds (mean of runs)")
    ax.set_title("Backend work done after the client had already left")
    fig.tight_layout()
    fig.savefig(root / "departed_work.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
