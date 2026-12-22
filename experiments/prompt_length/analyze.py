"""Tables and graphs for experiment 2 (prompt length vs TTFT / TPOT).

  python experiments/prompt_length/analyze.py experiments/prompt_length/results

Reads every <model>/main.jsonl, <model>/outputs.jsonl and
<model>/fix16k/main.jsonl; writes summary.json, summary.md and PNGs into the
results directory. Percentiles are nearest-rank; with 5 runs p95 and p99 are
the slowest run, and the tables say so.
"""

from __future__ import annotations

import collections
import json
import math
import statistics as st
import sys
from pathlib import Path

ARMS = ("direct", "gw_bypass", "gw_cache")
ARM_LABEL = {
    "direct": "direct to Ollama",
    "gw_bypass": "gateway, cache bypassed",
    "gw_cache": "gateway, cache on",
}


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[max(0, math.ceil(p / 100 * len(xs)) - 1)]


def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "min": min(xs),
        "p50": pct(xs, 50),
        "p95": pct(xs, 95),
        "p99": pct(xs, 99),
        "max": max(xs),
        "mean": st.mean(xs),
        "stdev": st.stdev(xs) if len(xs) > 1 else 0.0,
    }


def load(path: Path):
    return [json.loads(line) for line in path.open()] if path.exists() else []


def ok(r):
    return r.get("status") == 200 and r.get("ttft_s") is not None


def fit_quadratic(points):
    """Least squares ttft = a + b*n + c*n^2 (normal equations, 3x3)."""
    s = [[0.0] * 3 for _ in range(3)]
    t = [0.0] * 3
    for n, y in points:
        v = [1.0, n, n * n]
        for i in range(3):
            t[i] += v[i] * y
            for j in range(3):
                s[i][j] += v[i] * v[j]
    # Gaussian elimination.
    m = [[*row, t[i]] for i, row in enumerate(s)]
    for i in range(3):
        piv = max(range(i, 3), key=lambda r: abs(m[r][i]))
        m[i], m[piv] = m[piv], m[i]
        for r in range(3):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [a - f * b for a, b in zip(m[r], m[i], strict=True)]
    return [m[i][3] / m[i][i] for i in range(3)]


def analyze_model(d: Path) -> dict:
    main = load(d / "main.jsonl")
    outs = load(d / "outputs.jsonl")
    fix = load(d / "fix16k" / "main.jsonl")
    meta = json.loads((d / "main_meta.json").read_text())
    res: dict = {"meta": meta, "failures": [], "lengths": {}, "outputs": {}}

    # The 16k gateway arms of the first run hit the stall bug (fixed in
    # aa78b4e); their re-measurement replaces them, with its own direct arm.
    cells = collections.defaultdict(list)
    for r in main:
        if r["kind"] != "main":
            continue
        if not ok(r):
            res["failures"].append(
                {k: r.get(k) for k in ("arm", "target", "round", "status", "error", "e2e_s")}
            )
            continue
        cells[(r["target"], r["arm"])].append(r)
    fix_main = [r for r in fix if r["kind"] == "main"]
    if fix_main:
        for arm in ARMS:
            cells[(16384, arm)] = [r for r in fix_main if r["arm"] == arm and ok(r)]
        res["fix16k_failures"] = [r["arm"] for r in fix_main if not ok(r)]
        res["fix16k_meta"] = json.loads((d / "fix16k" / "main_meta.json").read_text())

    # Prefill speed from Ollama's own timings (direct arm), and a reuse check:
    # a prompt that was not computed would show a prefill far faster than
    # others of its length.
    for (t, arm), rs in sorted(cells.items()):
        row = {
            "prompt_tokens": stats([r.get("prompt_tokens") for r in rs]),
            "ttft_s": stats([r["ttft_s"] for r in rs]),
            "tpot_ms": stats([r["tpot_s"] * 1000 for r in rs if r.get("tpot_s")]),
            "e2e_s": stats([r["e2e_s"] for r in rs]),
            "completion_tokens": stats([r.get("completion_tokens") for r in rs]),
        }
        if arm == "direct":
            pf = [
                r["prompt_tokens"] / r["prompt_eval_duration_s"]
                for r in rs
                if r.get("prompt_eval_duration_s")
            ]
            row["prefill_tok_s"] = stats(pf)
            row["server_tpot_ms"] = stats(
                [
                    1000 * r["eval_duration_s"] / r["completion_tokens"]
                    for r in rs
                    if r.get("eval_duration_s") and r.get("completion_tokens")
                ]
            )
            row["load_s_max"] = max((r.get("load_duration_s") or 0) for r in rs)
            med = st.median(pf) if pf else None
            row["suspect_reuse"] = [round(x) for x in pf if med and x > 3 * med]
        res["lengths"].setdefault(str(t), {})[arm] = row

    # Gateway overhead, paired: same length, same round, gateway minus direct.
    for t in sorted({t for t, _ in cells}):
        direct = {r["round"]: r for r in cells[(t, "direct")]}
        for arm in ("gw_bypass", "gw_cache"):
            diffs = [
                r["ttft_s"] - direct[r["round"]]["ttft_s"]
                for r in cells[(t, arm)]
                if r["round"] in direct
            ]
            res["lengths"][str(t)][arm]["ttft_minus_direct_s"] = stats(diffs)

    # Fit TTFT (direct) against prompt tokens.
    pts = [
        (r["prompt_tokens"], r["ttft_s"])
        for (t, arm), rs in cells.items()
        if arm == "direct"
        for r in rs
    ]
    a, b, c = fit_quadratic(pts)
    res["ttft_fit"] = {"a_s": a, "b_s_per_tok": b, "c_s_per_tok2": c}

    # Output sweep.
    oc = collections.defaultdict(list)
    for r in outs:
        if r["kind"] == "outputs":
            if ok(r):
                oc[(r["target"], r["n_out"], r["arm"])].append(r)
            else:
                res["failures"].append({k: r.get(k) for k in ("arm", "target", "n_out", "status")})
    for (t, n, arm), rs in sorted(oc.items()):
        row = {
            "ttft_s": stats([r["ttft_s"] for r in rs]),
            "tpot_ms": stats([r["tpot_s"] * 1000 for r in rs if r.get("tpot_s")]),
            "e2e_s": stats([r["e2e_s"] for r in rs]),
            "completion_tokens": stats([r.get("completion_tokens") for r in rs]),
            # e2e predicted by ttft + (n - 1) * tpot from the 128-token main run.
        }
        res["outputs"].setdefault(str(t), {}).setdefault(str(n), {})[arm] = row

    # Drift: the same 1k-token direct request at the start of every round.
    res["controls"] = {}
    for name, rows in (("main", main), ("outputs", outs), ("fix16k", fix)):
        ctl = [r for r in rows if r["kind"] == "control" and ok(r)]
        res["controls"][name] = [
            {
                "round": r["round"],
                "ttft_s": round(r["ttft_s"], 3),
                "tpot_ms": round(r["tpot_s"] * 1000, 1) if r.get("tpot_s") else None,
                "prefill_tok_s": round(r["prompt_tokens"] / r["prompt_eval_duration_s"])
                if r.get("prompt_eval_duration_s")
                else None,
            }
            for r in ctl
        ]
    return res


def fmt(x, nd=2):
    return "-" if x is None else f"{x:.{nd}f}"


def write_md(root: Path, all_res: dict) -> None:
    out = []
    for model, res in all_res.items():
        out.append(f"## {model}\n")
        out.append(
            "TTFT and TPOT per prompt length. p50 / p95 / p99 (nearest rank; with 5 "
            "runs p95 = p99 = the slowest run), then min-max. Gateway - direct: "
            "paired by round, median (min to max).\n"
        )
        out.append(
            "| prompt | arm | prompt tokens | TTFT p50/p95/p99 s | TTFT min-max | "
            "TPOT p50/p95/p99 ms | gateway - direct TTFT s | Ollama prefill tok/s |"
        )
        out.append("|---|---|---|---|---|---|---|---|")
        for t, arms in sorted(res["lengths"].items(), key=lambda kv: int(kv[0])):
            for arm in ARMS:
                row = arms.get(arm)
                if not row:
                    continue
                tt, tp, pt = row["ttft_s"], row["tpot_ms"], row["prompt_tokens"]
                ov = row.get("ttft_minus_direct_s")
                ovs = (
                    f"{ov['p50']:+.2f} ({ov['min']:+.2f} to {ov['max']:+.2f})"
                    if ov and ov.get("n")
                    else "-"
                )
                pf = row.get("prefill_tok_s")
                out.append(
                    f"| {t} | {arm} | {pt.get('min')}-{pt.get('max')} | "
                    f"{fmt(tt.get('p50'))}/{fmt(tt.get('p95'))}/{fmt(tt.get('p99'))} | "
                    f"{fmt(tt.get('min'))}-{fmt(tt.get('max'))} | "
                    f"{fmt(tp.get('p50'), 1)}/{fmt(tp.get('p95'), 1)}/{fmt(tp.get('p99'), 1)} | "
                    f"{ovs} | {fmt(pf['p50'], 0) if pf else '-'} |"
                )
        f = res["ttft_fit"]
        out.append(
            f"\nDirect TTFT fit: {f['a_s']:.3f} s + {f['b_s_per_tok'] * 1000:.3f} ms/token "
            f"x n + {f['c_s_per_tok2'] * 1e6:.4f} us/token^2 x n^2.\n"
        )
        out.append("Output sweep (TPOT p50 ms / e2e p50 s / tokens generated p50):\n")
        out.append("| prompt | answer | direct | gateway, cache bypassed |")
        out.append("|---|---|---|---|")
        for t, ns in sorted(res["outputs"].items(), key=lambda kv: int(kv[0])):
            for n, arms in sorted(ns.items(), key=lambda kv: int(kv[0])):
                cellv = []
                for arm in ("direct", "gw_bypass"):
                    r = arms.get(arm)
                    cellv.append(
                        f"{fmt(r['tpot_ms'].get('p50'), 1)} / {fmt(r['e2e_s'].get('p50'), 1)}"
                        f" / {r['completion_tokens'].get('p50')}"
                        if r
                        else "-"
                    )
                out.append(f"| {t} | {n} | {cellv[0]} | {cellv[1]} |")
        out.append("\nControl (same 1k-token direct request each round): ")
        for name, ctl in res["controls"].items():
            out.append(
                f"- {name}: TTFT "
                + ", ".join(fmt(c["ttft_s"]) for c in ctl)
                + " s; prefill "
                + ", ".join(str(c["prefill_tok_s"]) for c in ctl)
                + " tok/s"
            )
        out.append(f"\nFailures: {len(res['failures'])}")
        for fl in res["failures"]:
            out.append(f"- {fl}")
        sus = {t: a["direct"].get("suspect_reuse") for t, a in res["lengths"].items()}
        out.append(f"\nPrefill > 3x the median of its length (reuse check): {sus}\n")
    (root / "summary.md").write_text("\n".join(out) + "\n")


def plots(root: Path, all_res: dict) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"direct": "#1f77b4", "gw_bypass": "#ff7f0e", "gw_cache": "#2ca02c"}
    marks = {"llama3.2_3b": "o", "llama3.1_8b": "s"}

    for key, ylabel, fname, log in (
        ("ttft_s", "time to first token, s (p50, bars = min-max)", "ttft_vs_prompt.png", True),
        ("tpot_ms", "time per output token, ms (p50, bars = min-max)", "tpot_vs_prompt.png", False),
    ):
        fig, ax = plt.subplots(figsize=(9, 4.8))
        for model, res in all_res.items():
            for k, arm in enumerate(ARMS):
                xs, ys, lo, hi = [], [], [], []
                for t, arms in sorted(res["lengths"].items(), key=lambda kv: int(kv[0])):
                    s = arms.get(arm, {}).get(key, {})
                    if not s.get("n"):
                        continue
                    xs.append(int(t) * (1 + 0.04 * (k - 1)))
                    ys.append(s["p50"])
                    lo.append(s["p50"] - s["min"])
                    hi.append(s["max"] - s["p50"])
                ax.errorbar(
                    xs,
                    ys,
                    yerr=[lo, hi],
                    marker=marks.get(model, "o"),
                    ms=4,
                    lw=1,
                    capsize=2,
                    color=colors[arm],
                    ls="-" if "3b" in model else "--",
                    label=f"{model} - {ARM_LABEL[arm]}",
                )
        ax.set_xscale("log", base=2)
        if log:
            ax.set_yscale("log")
        ax.set_xlabel("prompt tokens")
        ax.set_ylabel(ylabel)
        ax.legend(fontsize=7, loc="upper left")
        ax.grid(alpha=0.3, which="both")
        fig.tight_layout()
        fig.savefig(root / fname, dpi=150)
        plt.close(fig)

    # Gateway overhead (paired).
    fig, ax = plt.subplots(figsize=(9, 4.2))
    for model, res in all_res.items():
        for k, arm in enumerate(("gw_bypass", "gw_cache")):
            xs, ys, lo, hi = [], [], [], []
            for t, arms in sorted(res["lengths"].items(), key=lambda kv: int(kv[0])):
                s = arms.get(arm, {}).get("ttft_minus_direct_s", {})
                if not s.get("n"):
                    continue
                xs.append(int(t) * (1 + 0.05 * (k - 0.5) + (0.1 if "8b" in model else 0)))
                ys.append(s["p50"])
                lo.append(s["p50"] - s["min"])
                hi.append(s["max"] - s["p50"])
            ax.errorbar(
                xs,
                ys,
                yerr=[lo, hi],
                marker=marks.get(model, "o"),
                ms=4,
                lw=0,
                elinewidth=1,
                capsize=2,
                color=colors[arm],
                label=f"{model} - {ARM_LABEL[arm]}",
            )
    ax.axhline(0, color="k", lw=0.8)
    ax.set_xscale("log", base=2)
    ax.set_xlabel("prompt tokens")
    ax.set_ylabel("gateway TTFT - direct TTFT, s\n(same round; median, min-max)")
    ax.legend(fontsize=7)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(root / "gateway_overhead.png", dpi=150)
    plt.close(fig)

    # Output sweep: e2e vs answer length.
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), sharey=False)
    for ax, (model, res) in zip(axes, all_res.items(), strict=False):
        for t, ns in sorted(res["outputs"].items(), key=lambda kv: int(kv[0])):
            for arm in ("direct", "gw_bypass"):
                xs, ys = [], []
                for _n, arms in sorted(ns.items(), key=lambda kv: int(kv[0])):
                    r = arms.get(arm)
                    if r and r["tpot_ms"].get("n"):
                        xs.append(r["completion_tokens"]["p50"])
                        ys.append(r["tpot_ms"]["p50"])
                ax.plot(
                    xs,
                    ys,
                    marker="o",
                    ms=4,
                    color=colors[arm],
                    ls="-" if t == "1024" else "--",
                    label=f"{t}-token prompt, {ARM_LABEL[arm]}",
                )
        ax.set_xscale("log", base=2)
        ax.set_title(model, fontsize=10)
        ax.set_xlabel("tokens generated")
        ax.set_ylabel("time per output token, ms (p50)")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(root / "output_sweep_tpot.png", dpi=150)
    plt.close(fig)


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "experiments/prompt_length/results")
    all_res = {}
    for d in sorted(p for p in root.iterdir() if (p / "main.jsonl").exists()):
        all_res[d.name] = analyze_model(d)
    (root / "summary.json").write_text(json.dumps(all_res, indent=1))
    write_md(root, all_res)
    plots(root, all_res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
