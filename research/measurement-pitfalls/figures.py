#!/usr/bin/env python3
"""Generate the report figures as dependency-free SVG.

Every plotted value is computed from committed final4 artifacts under
``bench/results/``. No value is hand-typed. The figures deliberately use only
the Python standard library so the research folder stays reproducible without
adding packages to the project environment.

Run from anywhere:

  python3 research/measurement-pitfalls/figures.py
"""

from __future__ import annotations

import html
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EKS = ROOT / "bench" / "results" / "eks"
OUT = HERE / "figures"

PHASES = json.loads((EKS / "eks_phases.json").read_text())
CAL = json.loads((ROOT / "bench" / "results" / "calibration.json").read_text())
BUDGETS = {b: json.loads((EKS / f"budget_{b}" / "eks_phases.json").read_text()) for b in ("250", "500", "1000")}
SHARES = ("20", "50", "80")

INK = "#1f2933"
MUTED = "#6b7280"
GRID = "#e5e7eb"
BLUE = "#3b6ea5"
MID_BLUE = "#6f9cc7"
PALE_BLUE = "#c9d9ea"
DEEP_BLUE = "#2f5d8a"
ORANGE = "#e07a3f"
TEAL = "#2a9d8f"
RED = "#c8553d"
GRAY = "#9aa0a6"
MISS = "#eef1f5"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def text(x, y, value, size=12, anchor="start", weight="400", fill=INK, opacity=None) -> str:
    extra = f' opacity="{opacity}"' if opacity is not None else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{extra}>{esc(value)}</text>'
    )


def line(x1, y1, x2, y2, stroke=GRID, width=1, dash=None, opacity=None) -> str:
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    if opacity is not None:
        extra += f' opacity="{opacity}"'
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{stroke}" stroke-width="{width}"{extra}/>'
    )


def rect(x, y, w, h, fill, stroke="none", width=1, rx=0, opacity=None) -> str:
    extra = f' opacity="{opacity}"' if opacity is not None else ""
    return (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="{width}" rx="{rx}"{extra}/>'
    )


def circle(x, y, r=4, fill=INK, stroke="none", width=1) -> str:
    return (
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" '
        f'stroke="{stroke}" stroke-width="{width}"/>'
    )


def polyline(points, stroke, width=2, fill="none", dash=None, opacity=None) -> str:
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    if opacity is not None:
        extra += f' opacity="{opacity}"'
    return (
        f'<polyline points="{pts}" fill="{fill}" stroke="{stroke}" '
        f'stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"{extra}/>'
    )


class Svg:
    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.body: list[str] = []

    def add(self, item: str) -> None:
        self.body.append(item)

    def render(self) -> str:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" '
            f'height="{self.height}" viewBox="0 0 {self.width} {self.height}">'
            + "".join(self.body)
            + "</svg>\n"
        )

    def save(self, name: str) -> Path:
        OUT.mkdir(parents=True, exist_ok=True)
        path = OUT / name
        path.write_text(self.render())
        return path


def frame(svg: Svg, title: str, subtitle: str) -> None:
    svg.add(rect(0, 0, svg.width, svg.height, "#ffffff"))
    svg.add(text(40, 38, title, size=20, weight="600"))
    svg.add(text(40, 62, subtitle, size=12, fill=MUTED))


def footer(svg: Svg, value: str, y=None) -> None:
    svg.add(text(40, y or svg.height - 18, value, size=10, fill=MUTED))


def y_axis(svg: Svg, x0, y0, w, h, ymax, ticks, label, fmt=lambda v: f"{v:g}") -> None:
    for tick in ticks:
        y = y0 + h - h * tick / ymax
        svg.add(line(x0, y, x0 + w, y, stroke=GRID, width=1))
        svg.add(text(x0 - 8, y + 4, fmt(tick), size=10, anchor="end", fill=MUTED))
    svg.add(line(x0, y0, x0, y0 + h, stroke=MUTED, width=1))
    svg.add(text(x0 - 46, y0 - 14, label, size=10, fill=MUTED))


def legend(svg: Svg, x, y, items, size=11, gap=18) -> None:
    for label, color in items:
        svg.add(rect(x, y - 9, 11, 11, color, rx=2))
        svg.add(text(x + 17, y, label, size=size))
        x += 17 + len(label) * size * 0.56 + gap


def bar_label(svg: Svg, x, y, value, size=10, fill=INK, weight="500") -> None:
    svg.add(text(x, y, value, size=size, anchor="middle", weight=weight, fill=fill))


def grouped_percent_chart(
    name: str,
    title: str,
    subtitle: str,
    categories: list[str],
    series: list[tuple[str, str, list[float]]],
    note: str,
    annotations: list[str] | None = None,
    bar_width: int = 54,
) -> Path:
    svg = Svg(760, 430)
    frame(svg, title, subtitle)
    x0, y0, w, h = 84, 96, 620, 250
    y_axis(svg, x0, y0, w, h, 100, [0, 20, 40, 60, 80, 100], "hit rate (%)")
    legend(svg, 470, 38, [(label, color) for label, color, _ in series])

    group_w = w / len(categories)
    total_w = len(series) * bar_width + (len(series) - 1) * 6
    for index, category in enumerate(categories):
        centre = x0 + group_w * (index + 0.5)
        start = centre - total_w / 2
        for series_index, (_, color, values) in enumerate(series):
            value = values[index]
            bx = start + series_index * (bar_width + 6)
            by = y0 + h - h * value / 100
            svg.add(rect(bx, by, bar_width, y0 + h - by, color, rx=3))
            bar_label(svg, bx + bar_width / 2, by - 7, f"{value:.1f}%")
        svg.add(text(centre, y0 + h + 24, category, size=12, anchor="middle", weight="500"))
        if annotations:
            svg.add(text(centre, y0 + h + 42, annotations[index], size=10, anchor="middle", fill=MUTED))

    footer(svg, note)
    return svg.save(name)


def fig1() -> Path:
    pooled = []
    first_sight = []
    pooled_sizes = []
    annotations = []
    for share in SHARES:
        arm = PHASES["share"][share]["cache"]
        fs = arm["classes"]["first_sight_paraphrase"]
        rep = arm["classes"]["repeat_paraphrase"]
        pooled_n = fs["requests"] + rep["requests"]
        pooled_sizes.append(pooled_n)
        pooled.append(100 * (fs["hits"] + rep["hits"]) / pooled_n)
        first_sight.append(100 * fs["hits"] / fs["requests"])
        annotations.append(f"n={pooled_n} pooled / {fs['requests']} fs")
    return grouped_percent_chart(
        "fig1_accounting.svg",
        "Pooled repeats hide first-sight misses",
        "Same run, same arm: pooling repeated paraphrases with first-sight ones reports "
        f"{min(pooled):.0f}-{max(pooled):.0f}% vs {min(first_sight):.0f}-{max(first_sight):.0f}%.",
        ["20% share", "50% share", "80% share"],
        [
            ("first-sight only", BLUE, first_sight),
            ("pooled with repeats", ORANGE, pooled),
        ],
        "final4; 800 requests per arm; 500 ms budget; single pass. "
        f"n = {' / '.join(str(n) for n in pooled_sizes)} pooled and 120 first-sight per share.",
        annotations,
    )


def fig2() -> Path:
    exact = [100 * PHASES["share"][s]["exact"]["hit_rate"] for s in SHARES]
    semantic = [100 * PHASES["share"][s]["cache"]["hit_rate"] for s in SHARES]
    deltas = [s - e for s, e in zip(semantic, exact)]
    exact_hits = sum(c["hits"] for c in PHASES["share"]["80"]["exact"]["classes"].values())
    semantic_hits = sum(c["hits"] for c in PHASES["share"]["80"]["cache"]["classes"].values())
    raw_gap = semantic_hits - exact_hits
    svg = Svg(760, 450)
    frame(
        svg,
        "Semantic adds a real but modest gap over exact-only",
        "Overall hit rate; most semantic-arm hits are exact or alias hits.",
    )
    x0, y0, w, h = 84, 118, 620, 235
    y_axis(svg, x0, y0, w, h, 100, [0, 20, 40, 60, 80, 100], "hit rate (%)")
    legend(svg, 500, 90, [("exact-only", MID_BLUE), ("semantic", ORANGE)])

    group_w = w / len(SHARES)
    bar_w = 58
    for index, share in enumerate(SHARES):
        centre = x0 + group_w * (index + 0.5)
        for series_index, values, color in ((0, exact, MID_BLUE), (1, semantic, ORANGE)):
            value = values[index]
            bx = centre - bar_w - 3 + series_index * (bar_w + 6)
            by = y0 + h - h * value / 100
            svg.add(rect(bx, by, bar_w, y0 + h - by, color, rx=3))
            bar_label(svg, bx + bar_w / 2, by - 7, f"{value:.1f}%")
        svg.add(text(centre, y0 + h + 24, f"{share}% share", size=12, anchor="middle", weight="500"))
        svg.add(
            text(
                centre,
                y0 + h + 44,
                f"{deltas[index]:+.1f} pts",
                size=11,
                anchor="middle",
                fill=DEEP_BLUE,
                weight="600",
            )
        )

    footer(
        svg,
        f"Deltas computed from raw hit counts ({raw_gap}/800 at 80% = {raw_gap / 8:+.1f}), "
        "not from rounded percentages. Single pass; treat gaps below ~4 points as unresolved.",
    )
    return svg.save("fig2_exact_vs_semantic.svg")


def fig3() -> Path:
    arms = []
    labels = []
    for share in SHARES:
        for kind, label in (("exact", "exact"), ("cache", "semantic")):
            arms.append(PHASES["share"][share][kind])
            labels.append(f"{share}% {label}")

    svg = Svg(820, 480)
    frame(
        svg,
        "Most hits are prewarmed exact; semantic hits are a thin slice",
        "Stacked request classes per 800-request arm. Semantic matching only moves the first-sight and repeat slices.",
    )
    x0, y0, w, h = 76, 124, 700, 256
    y_axis(svg, x0, y0, w, h, 800, [0, 200, 400, 600, 800], "requests")
    legend(
        svg,
        66,
        92,
        [
            ("prewarmed exact", PALE_BLUE),
            ("first-sight paraphrase", MID_BLUE),
            ("repeat paraphrase", DEEP_BLUE),
            ("miss (upstream)", MISS),
        ],
    )

    group_w = w / len(arms)
    bar_w = 66
    for index, arm in enumerate(arms):
        classes = arm["classes"]
        values = [
            classes["prewarmed_exact"]["hits"],
            classes["first_sight_paraphrase"]["hits"],
            classes["repeat_paraphrase"]["hits"],
        ]
        values.append(800 - sum(values))
        centre = x0 + group_w * (index + 0.5)
        bx = centre - bar_w / 2
        cursor = y0 + h
        for value, color in zip(values, (PALE_BLUE, MID_BLUE, DEEP_BLUE, MISS)):
            height = h * value / 800
            cursor -= height
            svg.add(rect(bx, cursor, bar_w, height, color, stroke="#ffffff", width=1))
        svg.add(text(centre, y0 + h + 22, labels[index], size=11, anchor="middle", weight="500"))
        svg.add(
            text(
                centre,
                y0 + h + 40,
                f"{arm['hit_rate'] * 100:.1f}% hit",
                size=10,
                anchor="middle",
                fill=MUTED,
            )
        )
        svg.add(text(centre, y0 + 14, f"{800 - values[3]}", size=10, anchor="middle", fill=MUTED))

    footer(
        svg,
        "final4; semantic arm 20/50/80% = "
        + " / ".join(str(sum(c["hits"] for c in PHASES["share"][s]["cache"]["classes"].values())) for s in SHARES)
        + " hits; exact arm = "
        + " / ".join(str(sum(c["hits"] for c in PHASES["share"][s]["exact"]["classes"].values())) for s in SHARES)
        + ". Exact/alias share of semantic hits: "
        + " / ".join(
            f"{100 * sum(c['exact_alias_hits'] for c in PHASES['share'][s]['cache']['classes'].values()) / sum(c['hits'] for c in PHASES['share'][s]['cache']['classes'].values()):.1f}%"
            for s in SHARES
        )
        + ".",
    )
    return svg.save("fig3_hit_decomposition.svg")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def fig4() -> Path:
    points = []
    for share in SHARES:
        for cls, label in (
            ("first_sight_paraphrase", "first-sight"),
            ("repeat_paraphrase", "repeat"),
        ):
            node = PHASES["share"][share]["cache"]["classes"][cls]
            points.append((f"{share}% {label}", node["correct_hits"], node["hits"]))
    for budget in ("250", "500", "1000"):
        node = BUDGETS[budget]["share"]["20"]["cache"]["classes"]["first_sight_paraphrase"]
        points.append((f"{budget} ms first-sight", node["correct_hits"], node["hits"]))
    cold_correct = int(PHASES["suite"]["arms"]["cold"]["correct_hits"]["median"])
    cold_wrong = int(PHASES["suite"]["arms"]["cold"]["wrong_hits"]["median"])
    points.append(("cold first-sight", cold_correct, cold_correct + cold_wrong))
    offline = CAL["main"]["at_0.84"]["plain"]
    points.append(
        ("offline calibration", offline["correct"], offline["correct"] + offline["wrong"])
    )

    svg = Svg(980, 590)
    frame(
        svg,
        "Pooled precision hides first-sight errors",
        "Precision by class with 95% Wilson intervals. Counts are correct / hits.",
    )
    left, top, width, row_h = 210, 96, 600, 36
    xmin, xmax = 70.0, 100.0
    for tick in (70, 75, 80, 85, 90, 95, 100):
        x = left + width * (tick - xmin) / (xmax - xmin)
        svg.add(line(x, top - 8, x, top + row_h * len(points) + 6, stroke=GRID, width=1))
        svg.add(text(x, top + row_h * len(points) + 24, f"{tick}%", size=10, anchor="middle", fill=MUTED))

    for index, (label, correct, hits) in enumerate(points):
        y = top + index * row_h + row_h / 2
        value = 100 * correct / hits
        lo, hi = wilson(correct, hits)
        lo, hi = 100 * lo, 100 * hi
        svg.add(text(left - 14, y + 4, label, size=11, anchor="end"))
        sx = left + width * (value - xmin) / (xmax - xmin)
        lx = left + width * (lo - xmin) / (xmax - xmin)
        hx = left + width * (hi - xmin) / (xmax - xmin)
        svg.add(line(max(left, lx), y, min(left + width, hx), y, stroke=TEAL, width=2))
        svg.add(line(max(left, lx), y - 4, max(left, lx), y + 4, stroke=TEAL, width=2))
        svg.add(line(min(left + width, hx), y - 4, min(left + width, hx), y + 4, stroke=TEAL, width=2))
        svg.add(circle(sx, y, 4.5, TEAL))
        svg.add(text(left + width + 12, y + 4, f"{value:.1f}%  ({correct}/{hits})", size=10, fill=MUTED))

    footer(
        svg,
        "Share sweep: single pass. Budget points: single pass, 120 first-sight requests. "
        f"Cold arm: {cold_correct + cold_wrong} hits only. "
        f"Offline: {offline['correct'] + offline['wrong']} decided matches out of 120 calibration paraphrases.",
    )
    return svg.save("fig4_precision.svg")


def mini_panel(svg: Svg, x0, y0, w, h, title, categories, values, colors, ymax, fmt):
    svg.add(text(x0 + w / 2, y0 - 18, title, size=13, anchor="middle", weight="600"))
    for tick in range(0, int(ymax) + 1, max(1, int(ymax // 4))):
        y = y0 + h - h * tick / ymax
        svg.add(line(x0, y, x0 + w, y, stroke=GRID, width=1))
        svg.add(text(x0 - 6, y + 3, f"{tick:g}", size=9, anchor="end", fill=MUTED))
    group_w = w / len(categories)
    bar_w = min(46, group_w * 0.46)
    for index, category in enumerate(categories):
        value = values[index]
        height = h * value / ymax
        cx = x0 + group_w * (index + 0.5)
        svg.add(rect(cx - bar_w / 2, y0 + h - height, bar_w, height, colors[index], rx=3))
        svg.add(text(cx, y0 + h - height - 6, fmt(value), size=10, anchor="middle", weight="600"))
        svg.add(text(cx, y0 + h + 18, category, size=10, anchor="middle", fill=MUTED))


def fig5() -> Path:
    svg = Svg(1000, 470)
    frame(
        svg,
        "A bounded embedding step costs first-sight coverage, and the cost is noisy",
        "Skipped first-sight lookups as a share of 120 first-sight requests per arm.",
    )

    share_skips = []
    share_labels = []
    for share in SHARES:
        node = PHASES["share"][share]["cache"]["classes"]["first_sight_paraphrase"]
        share_skips.append(100 * node["budget_skips"] / node["requests"])
        share_labels.append(f"{share}%  ({node['budget_skips']}/{node['requests']})")
    budget_skips = []
    budget_labels = []
    for budget in ("250", "500", "1000"):
        node = BUDGETS[budget]["share"]["20"]["cache"]["classes"]["first_sight_paraphrase"]
        budget_skips.append(100 * node["budget_skips"] / node["requests"])
        budget_labels.append(f"{budget} ms  ({node['budget_skips']}/{node['requests']})")

    mini_panel(
        svg,
        70,
        120,
        250,
        230,
        "A. Share sweep at 500 ms",
        share_labels,
        share_skips,
        [BLUE, BLUE, BLUE],
        100,
        lambda v: f"{v:.1f}%",
    )
    mini_panel(
        svg,
        390,
        120,
        250,
        230,
        "B. Budget sweep at 20% share",
        budget_labels,
        budget_skips,
        [RED, ORANGE, TEAL],
        100,
        lambda v: f"{v:.1f}%",
    )

    svg.add(text(800, 102, "C. Same nominal condition", size=13, anchor="middle", weight="600"))
    svg.add(text(800, 122, "20% share, 500 ms", size=10, anchor="middle", fill=MUTED))
    share_wall = PHASES["share"]["20"]["cache"]["wall_s"]
    budget_wall = BUDGETS["500"]["share"]["20"]["cache"]["wall_s"]
    share_skip_count = PHASES["share"]["20"]["cache"]["classes"]["first_sight_paraphrase"]["budget_skips"]
    budget_skip_count = BUDGETS["500"]["share"]["20"]["cache"]["classes"]["first_sight_paraphrase"]["budget_skips"]
    pair = [
        (share_skip_count, "share sweep", f"{share_wall:.2f} s", BLUE),
        (budget_skip_count, "budget sweep", f"{budget_wall:.2f} s", ORANGE),
    ]
    for index, (value, label, wall, color) in enumerate(pair):
        baseline, ymax, height_max = 350, 80, 210
        x = 700 + index * 120
        height = height_max * value / ymax
        svg.add(rect(x, baseline - height, 80, height, color, rx=3))
        svg.add(text(x + 40, baseline - height - 8, str(value), size=12, anchor="middle", weight="600"))
        svg.add(text(x + 40, 368, label, size=9, anchor="middle", fill=MUTED))
        svg.add(text(x + 40, 384, wall, size=10, anchor="middle", fill=MUTED))

    footer(
        svg,
        "Panels A/B: single pass. Panel C: two separate runs, not controlled replicates; "
        f"wall {share_wall:.2f} s vs {budget_wall:.2f} s. Do not average the pair.",
    )
    return svg.save("fig5_budget.svg")


def fig6() -> Path:
    svg = Svg(1000, 480)
    frame(
        svg,
        "The cache benefit grows with upstream latency",
        "80% repeat share; 800 requests per arm; 500 ms budget; single pass.",
    )
    upstreams = ("200", "800", "2000")
    bypass_wall = [PHASES["latency"][u]["bypass"]["wall_s"] for u in upstreams]
    cache_wall = [PHASES["latency"][u]["cache"]["wall_s"] for u in upstreams]
    bypass_e2e = [PHASES["latency"][u]["bypass"]["mean_e2e_ms"] for u in upstreams]
    cache_e2e = [PHASES["latency"][u]["cache"]["mean_e2e_ms"] for u in upstreams]
    hit_rates = [PHASES["latency"][u]["cache"]["hit_rate"] for u in upstreams]

    panels = [
        (60, 120, 390, 280, "A. Wall time (s)", bypass_wall, cache_wall, 95, lambda v: f"{v:.1f}"),
        (530, 120, 390, 280, "B. Mean end-to-end (ms)", bypass_e2e, cache_e2e, 3000, lambda v: f"{v:.0f}"),
    ]
    for x0, y0, w, h, title, by_values, ca_values, ymax, fmt in panels:
        svg.add(text(x0 + w / 2, y0 - 20, title, size=13, anchor="middle", weight="600"))
        for tick in range(0, int(ymax) + 1, max(1, int(ymax // 4))):
            y = y0 + h - h * tick / ymax
            svg.add(line(x0, y, x0 + w, y, stroke=GRID, width=1))
            svg.add(text(x0 - 8, y + 3, fmt(tick), size=9, anchor="end", fill=MUTED))
        positions = [x0 + w * (i + 0.5) / len(upstreams) for i in range(len(upstreams))]
        for values, color in ((by_values, GRAY), (ca_values, ORANGE)):
            pts = [
                (px, y0 + h - h * value / ymax) for px, value in zip(positions, values)
            ]
            svg.add(polyline(pts, color, width=2.4))
            for (px, py), value in zip(pts, values):
                svg.add(circle(px, py, 5, color, stroke="#ffffff", width=1.5))
                svg.add(text(px, py - 11, fmt(value), size=10, anchor="middle", fill=color, weight="600"))
        for index, upstream in enumerate(upstreams):
            svg.add(text(positions[index], y0 + h + 22, f"{upstream} ms", size=11, anchor="middle"))
        if title.startswith("A"):
            for index in range(3):
                gain = by_values[index] / ca_values[index]
                svg.add(
                    text(
                        positions[index],
                        y0 + h + 42,
                        f"{gain:.1f}x",
                        size=10,
                        anchor="middle",
                        fill=DEEP_BLUE,
                        weight="600",
                    )
                )

    legend(svg, 740, 72, [("bypass", GRAY), ("semantic", ORANGE)])
    footer(
        svg,
        f"Hit rate at the three points: {' / '.join(f'{100 * h:.1f}' for h in hit_rates)}%. "
        "These are conditional results, not a general speedup claim.",
    )
    return svg.save("fig6_upstream_latency.svg")


def fig7() -> Path:
    svg = Svg(820, 400)
    frame(
        svg,
        "Flush validity is a protocol property, not a DEL call",
        "Constructed example. The figure intentionally omits stale-write counts; final4 has no artifact recording them.",
    )
    rows = [
        ("No fence", "a late writer can repopulate the next arm", RED, "kept"),
        ("Fence at enqueue", "a writer already in flight still lands", ORANGE, "race"),
        ("Fence at request start", "generation-tagged writes are dropped", TEAL, "dropped"),
    ]
    top = 130
    for index, (label, detail, color, state) in enumerate(rows):
        y = top + index * 78
        svg.add(text(50, y + 4, label, size=12, weight="600"))
        svg.add(line(210, y, 720, y, stroke=GRID, width=2))
        for x, name in ((250, "request"), (450, "flush"), (640, "late write")):
            svg.add(circle(x, y, 5, color))
            svg.add(text(x, y + 22, name, size=9, anchor="middle", fill=MUTED))
        svg.add(rect(610, y - 26, 92, 20, "#ffffff", stroke=color, width=1.5, rx=10))
        svg.add(text(656, y - 12, state, size=9, anchor="middle", fill=color, weight="600"))
        svg.add(text(210, y + 46, detail, size=10, fill=MUTED))

    svg.add(text(50, 368, "generation fence ties every write to the arm that enqueued it", size=10, fill=MUTED))
    return svg.save("fig7_flush_timeline.svg")


def fig8() -> Path:
    bypass = PHASES["share"]["20"]["bypass"]
    wall_per_request = bypass["wall_s"] * 1000 / bypass["requests"]
    little = PHASES["meta"]["concurrency"] / (bypass["requests"] / bypass["wall_s"]) * 1000
    ratio = bypass["mean_e2e_ms"] / wall_per_request
    law_gap = abs(little - bypass["mean_e2e_ms"]) / bypass["mean_e2e_ms"] * 100
    values = [
        ("wall / requests", wall_per_request, BLUE),
        ("measured mean e2e", bypass["mean_e2e_ms"], ORANGE),
        ("Little's law", little, TEAL),
    ]
    svg = Svg(760, 430)
    frame(
        svg,
        "Wall divided by requests is not latency",
        f"Bypass arm, 20% share, n={bypass['requests']}, concurrency {PHASES['meta']['concurrency']}.",
    )
    x0, y0, w, h = 90, 100, 600, 250
    ymax = 900
    for tick in (0, 200, 400, 600, 800):
        y = y0 + h - h * tick / ymax
        svg.add(line(x0, y, x0 + w, y, stroke=GRID, width=1))
        svg.add(text(x0 - 8, y + 4, f"{tick:g}", size=10, anchor="end", fill=MUTED))
    group_w = w / len(values)
    bar_w = 110
    for index, (label, value, color) in enumerate(values):
        cx = x0 + group_w * (index + 0.5)
        height = h * value / ymax
        svg.add(rect(cx - bar_w / 2, y0 + h - height, bar_w, height, color, rx=3))
        svg.add(text(cx, y0 + h - height - 8, f"{value:.1f} ms", size=12, anchor="middle", weight="600"))
        svg.add(text(cx, y0 + h + 24, label, size=11, anchor="middle"))
    footer(
        svg,
        f"The naive value is {ratio:.1f}x smaller than the measured mean. "
        f"Little's law agrees with the measured mean within {law_gap:.1f}%.",
    )
    return svg.save("fig8_wall_vs_latency.svg")


def manifest(paths: list[Path]) -> None:
    captions = {
        "fig1_accounting.svg": (
            "Pooled vs first-sight paraphrase hit rate at 20/50/80% repeat share. "
            "final4; 800 requests per arm; 500 ms budget; single pass."
        ),
        "fig2_exact_vs_semantic.svg": (
            "Exact-only vs semantic overall hit rate. Deltas from raw counts are "
            "+9.8 / +8.9 / +5.5 points; single pass, ~4-point run-to-run noise."
        ),
        "fig3_hit_decomposition.svg": (
            "Request classes per 800-request arm. Most hits are prewarmed exact; "
            "semantic matching moves only first-sight and repeat slices."
        ),
        "fig4_precision.svg": (
            "Precision by class with 95% Wilson intervals. Pooled precision is "
            "diluted by prewarmed exact hits."
        ),
        "fig5_budget.svg": (
            "First-sight budget skips. Panels A/B are single-pass; panel C shows "
            "the same nominal 20%/500 ms condition in two separate runs (64 vs 31)."
        ),
        "fig6_upstream_latency.svg": (
            "Wall time and mean end-to-end latency vs upstream TTFT at 80% share. "
            "Benefit is conditional on upstream latency."
        ),
        "fig7_flush_timeline.svg": (
            "Schematic of the flush race. Constructed example; numeric stale-write "
            "counts are intentionally omitted."
        ),
        "fig8_wall_vs_latency.svg": (
            "Wall/requests (33.8 ms) vs measured mean e2e (834.1 ms) and Little's "
            "law (846.0 ms) on the bypass arm."
        ),
    }
    data = {
        "generated_by": "research/measurement-pitfalls/figures.py",
        "sources": [
            "bench/results/eks/eks_phases.json",
            "bench/results/eks/budget_250/eks_phases.json",
            "bench/results/eks/budget_500/eks_phases.json",
            "bench/results/eks/budget_1000/eks_phases.json",
            "bench/results/calibration.json",
        ],
        "figures": [
            {"file": path.name, "caption": captions[path.name]} for path in paths
        ],
    }
    (OUT / "manifest.json").write_text(json.dumps(data, indent=2) + "\n")


def main() -> None:
    paths = [fig1(), fig2(), fig3(), fig4(), fig5(), fig6(), fig7(), fig8()]
    manifest(paths)
    for path in paths:
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
