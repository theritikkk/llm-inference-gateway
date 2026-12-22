"""Simplified figures for the blog posts, from the experiment results.

python blog/make_figures.py
"""

import json
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
R1 = ROOT / "experiments/overload_queue/results"
sys.path.insert(0, str(ROOT / "experiments/overload_queue"))
from analyze import load_jsonl, queue_series  # noqa: E402

OUT = ROOT / "blog/img"
S = json.loads((R1 / "summary.json").read_text())
LINES = [
    ("baseline", "steady", "original code", "#7f7f7f"),
    ("after", "steady", "round 1: fair FIFO queue", "#d62728"),
    ("round3", "steady", "round 3: defaults", "#ff7f0e"),
    ("round2", "steady_wait15", "max_wait_s = 15 s", "#2ca02c"),
]

# Goodput per phase, mean of 3 runs.
fig, ax = plt.subplots(figsize=(8, 4))
phases = ["p0_5rps", "p1_10rps", "p2_20rps", "p3_100rps", "p4_5rps"]
labels = ["0.5x", "1x", "2x", "10x", "back to 0.5x"]
w = 0.8 / len(LINES)
for j, (v, sc, name, color) in enumerate(LINES):
    vals = [
        statistics.mean(r["phases"][p]["goodput_rps"] for r in S[v][sc].values()) for p in phases
    ]
    ax.bar([i + (j - 1.5) * w for i in range(len(phases))], vals, w, label=name, color=color)
ax.axhline(10, ls="--", lw=0.8, color="k")
ax.text(4.45, 10.15, "capacity", fontsize=8, ha="right")
ax.set_xticks(range(len(phases)), labels)
ax.set_xlabel("offered load (capacity = 10 requests/s)")
ax.set_ylabel("requests answered within 30 s, per s")
ax.legend(fontsize=8, loc="upper left")
fig.tight_layout()
fig.savefig(OUT / "overload_goodput.png", dpi=160)
plt.close(fig)

# Queue length, run 1 of each.
fig, ax = plt.subplots(figsize=(8, 4))
for v, sc, name, color in LINES:
    rep = R1 / v / sc / "rep1"
    meta = json.loads((rep / "loadgen_meta.json").read_text())
    q = queue_series(load_jsonl(rep / "samples.jsonl"), meta["t0"])
    ax.plot([t for t, _, _ in q], [x for _, x, _ in q], lw=1.2, color=color, label=name)
for x in (120, 240, 360, 480):
    ax.axvline(x, color="k", lw=0.4)
for x, lab in zip((60, 180, 300, 420, 550), labels, strict=True):
    ax.text(x, 3000, lab, ha="center", fontsize=8)
ax.set_ylim(0, 3150)
ax.set_xlabel("seconds")
ax.set_ylabel("requests waiting in the gateway")
ax.legend(fontsize=8, loc="center left")
fig.tight_layout()
fig.savefig(OUT / "overload_queue_length.png", dpi=160)
plt.close(fig)

# Burst outcomes.
B = [
    ("baseline", "burst_unlimited", "original"),
    ("after", "burst_q200", "max_queue 200"),
    ("round2", "burst_wait15", "max_wait 15 s"),
    ("round2", "burst_wait15_hint10", "max_wait 15 s\n+ 10 s guess"),
]
fig, ax = plt.subplots(figsize=(7, 3.8))
bottom = [0] * len(B)
for oc, color, lab in (
    ("ok", "#2ca02c", "answered"),
    ("refused", "#bcbd22", "refused at once (503)"),
    ("deadline", "#d62728", "client gave up at 30 s"),
):
    vals = [
        statistics.mean(r["phases"]["burst"]["outcomes"].get(oc, 0) for r in S[v][sc].values())
        for v, sc, _ in B
    ]
    ax.bar(range(len(B)), vals, bottom=bottom, color=color, label=lab)
    bottom = [b + x for b, x in zip(bottom, vals, strict=True)]
ax.set_xticks(range(len(B)), [n for _, _, n in B], fontsize=8)
ax.set_ylabel("requests (of 1,000)")
ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1, 1))
fig.tight_layout()
fig.savefig(OUT / "overload_burst.png", dpi=160)
plt.close(fig)
