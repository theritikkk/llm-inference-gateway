"""Render an SVG timeline from the dashboard screenshot OCR.

Reads `bench/results/screenshot_timeline.csv` (written by
`screenshot_timeline.py`) and emits `docs/screenshots/evolution-timeline.svg`.

The chart is deliberately made from the captures only: hit rate is
hits/(hits+misses), which excludes bypassed (uncacheable) requests, and the
latency panel uses the client-side p95 tiles. Frames whose OCR produced an
impossible value (for example "138s" read from "1.38s") are skipped.

    python bench/screenshot_evolution_chart.py
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "bench" / "results" / "screenshot_timeline.csv"
OUT = ROOT / "docs" / "screenshots" / "evolution-timeline.svg"

W, H = 1200, 590
LEFT, RIGHT = 78, 1130
TOP0, TOP1 = 96, 280
BOT0, BOT1 = 336, 520

# Session bounds in seconds after midnight (02:20 to 03:30).
T0, T1 = 2 * 3600 + 20 * 60, 3 * 3600 + 30 * 60


def secs(name: str) -> int:
    m = re.search(r"at (\d\d)\.(\d\d)\.(\d\d)", name)
    if not m:
        raise ValueError(name)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])


def ms(value: str) -> float | None:
    v = (value or "").strip()
    if v.endswith("ms"):
        return float(v[:-2].replace(",", ""))
    if v.endswith("s"):
        return float(v[:-1].replace(",", "")) * 1000
    return None


def load() -> list[dict]:
    by_time: dict[int, dict] = {}
    with CSV.open() as fh:
        for row in csv.DictReader(fh):
            if not row["requests"] or not row["hits"] or not row["misses"]:
                continue
            hits, misses = int(row["hits"]), int(row["misses"])
            cacheable = hits + misses
            if cacheable <= 0:
                continue
            p95h, p95m = ms(row["p95_hit"]), ms(row["p95_miss"])
            if not p95h or not p95m or p95h > 10_000 or p95m > 10_000:
                continue
            t = secs(row["file"])
            if not (T0 <= t <= T1):
                continue
            by_time[t] = {
                "t": t,
                "hit_rate": 100.0 * hits / cacheable,
                "p95h": p95h,
                "p95m": p95m,
                "requests": int(row["requests"]),
            }
    return [by_time[k] for k in sorted(by_time)]


def x(t: int) -> float:
    return LEFT + (t - T0) / (T1 - T0) * (RIGHT - LEFT)


def y_top(hr: float) -> float:
    return TOP1 - hr / 100.0 * (TOP1 - TOP0)


def y_bot(v: float) -> float:
    # log scale 10 ms .. 3000 ms
    import math

    v = max(10.0, min(3000.0, v))
    lo, hi = math.log10(10), math.log10(3000)
    return BOT1 - (math.log10(v) - lo) / (hi - lo) * (BOT1 - BOT0)


def hhmm(t: int) -> str:
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}"


PHASES = [
    (T0, 2 * 3600 + 42 * 60, "cold smoke", "#eef6ff"),
    (2 * 3600 + 42 * 60, 2 * 3600 + 53 * 60, "repeats / new corpus", "#f0fff4"),
    (2 * 3600 + 53 * 60, 3 * 3600 + 16 * 60, "warming / mixed corpus", "#f6f8fa"),
    (3 * 3600 + 16 * 60, T1, "50 concurrent, 2 nodes", "#fff0f0"),
]


def segments(rows: list[dict], key: str, gap: int = 180) -> list[list[str]]:
    """Split into polyline segments so a long gap in the captures is not drawn
    as if the value moved smoothly across it."""
    out: list[list[str]] = []
    current: list[str] = []
    prev_t: int | None = None
    for r in rows:
        if prev_t is not None and r["t"] - prev_t > gap:
            if current:
                out.append(current)
            current = []
        if key == "hit_rate":
            y = y_top(r["hit_rate"])
        else:
            y = y_bot(r[key])
        current.append(f'{x(r["t"]):.1f},{y:.1f}')
        prev_t = r["t"]
    if current:
        out.append(current)
    return out


def main() -> int:
    rows = load()
    if not rows:
        raise SystemExit("no rows; run bench/screenshot_timeline.py first")

    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="-apple-system, Segoe UI, Helvetica, Arial, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        '<text x="24" y="30" font-size="19" font-weight="700" fill="#1f2328">'
        "Dashboard captures, 22 Nov 02:27–03:26 (pre-fix)</text>",
        '<text x="24" y="52" font-size="12.5" fill="#57606a">'
        "Each marker is one screenshot from screenshots/. Hit rate = hits/(hits+misses), "
        "excluding bypass. Latency is the client-side p95 TTFT tile. Lines break where "
        "the captures stop.</text>",
    ]

    for start, end, label, color in PHASES:
        x0, x1 = x(start), x(end)
        out.append(
            f'<rect x="{x0:.1f}" y="{TOP0 - 8}" width="{x1 - x0:.1f}" '
            f'height="{BOT1 - TOP0 + 8}" fill="{color}" opacity="0.85"/>'
        )
        out.append(
            f'<text x="{(x0 + x1) / 2:.1f}" y="{TOP0 - 16}" font-size="10.5" '
            f'fill="#57606a" text-anchor="middle">{escape(label)}</text>'
        )

    # Gridlines and axes.
    out.append(
        f'<line x1="{LEFT}" y1="{TOP1}" x2="{RIGHT}" y2="{TOP1}" stroke="#d0d7de"/>'
    )
    out.append(
        f'<line x1="{LEFT}" y1="{BOT1}" x2="{RIGHT}" y2="{BOT1}" stroke="#d0d7de"/>'
    )
    for hr in (0, 25, 50, 75, 100):
        y = y_top(hr)
        out.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{RIGHT}" y2="{y:.1f}" '
            f'stroke="#eaeef2" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{LEFT - 10}" y="{y + 4:.1f}" font-size="10.5" fill="#57606a" '
            f'text-anchor="end">{hr}%</text>'
        )
    for v in (10, 30, 100, 300, 1000, 3000):
        y = y_bot(v)
        out.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{RIGHT}" y2="{y:.1f}" '
            f'stroke="#eaeef2" stroke-width="1"/>'
        )
        label = f"{v} ms"
        out.append(
            f'<text x="{LEFT - 10}" y="{y + 4:.1f}" font-size="10.5" fill="#57606a" '
            f'text-anchor="end">{label}</text>'
        )
    for t in range(T0, T1 + 1, 600):
        xt = x(t)
        out.append(
            f'<line x1="{xt:.1f}" y1="{BOT1}" x2="{xt:.1f}" y2="{BOT1 + 5}" stroke="#8c959f"/>'
        )
        out.append(
            f'<text x="{xt:.1f}" y="{BOT1 + 19}" font-size="10.5" fill="#57606a" '
            f'text-anchor="middle">{hhmm(t)}</text>'
        )

    out.append(
        f'<text x="{LEFT}" y="{TOP0 - 34}" font-size="12" font-weight="600" '
        'fill="#1f2328">Cache hit rate</text>'
    )
    out.append(
        f'<text x="{LEFT}" y="{BOT0 - 16}" font-size="12" font-weight="600" '
        'fill="#1f2328">p95 time to first token (log scale)</text>'
    )

    # Hit-rate line and sample markers. Segments break where the captures stop.
    for seg in segments(rows, "hit_rate"):
        out.append(
            f'<polyline points="{" ".join(seg)}" fill="none" stroke="#1a7f37" '
            'stroke-width="2.2" stroke-linejoin="round"/>'
        )
    for r in rows:
        out.append(
            f'<circle cx="{x(r["t"]):.1f}" cy="{y_top(r["hit_rate"]):.1f}" r="2" '
            'fill="#1a7f37"/>'
        )

    # p95 hit / miss lines + markers.
    for seg in segments(rows, "p95h"):
        out.append(
            f'<polyline points="{" ".join(seg)}" fill="none" stroke="#2da44e" '
            'stroke-width="2" stroke-dasharray="5 3"/>'
        )
    for seg in segments(rows, "p95m"):
        out.append(
            f'<polyline points="{" ".join(seg)}" fill="none" stroke="#bc4c00" stroke-width="2"/>'
        )

    # Callouts chosen from the CSV: cold start and the 50-concurrent collapse.
    # The white halo keeps the labels legible where they cross the lines.
    callouts = [
        (rows[0]["t"], rows[0]["p95h"], "cold: 8 requests, 25% hit", -8, -26),
        (3 * 3600 + 20 * 60 + 42, 1410, "p95 hit 1.41 s ≈ p95 miss 1.46 s", -310, -34),
    ]
    for t, v, label, dx, dy in callouts:
        out.append(
            f'<circle cx="{x(t):.1f}" cy="{y_bot(v):.1f}" r="4" fill="#1f2328"/>'
        )
        out.append(
            f'<text x="{x(t) + dx:.1f}" y="{y_bot(v) + dy:.1f}" font-size="10.5" '
            f'fill="#1f2328" stroke="#ffffff" stroke-width="3" paint-order="stroke">'
            f"{escape(label)}</text>"
        )

    # Legend.
    legend = [
        ("#1a7f37", "", "hit rate (hits / cacheable)"),
        ("#2da44e", "5 3", "p95 TTFT · hit"),
        ("#bc4c00", "", "p95 TTFT · miss"),
    ]
    lx = LEFT
    for color, dash, label in legend:
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(
            f'<line x1="{lx}" y1="{BOT1 + 44}" x2="{lx + 22}" y2="{BOT1 + 44}" '
            f'stroke="{color}" stroke-width="2.2"{dash_attr}/>'
        )
        out.append(
            f'<text x="{lx + 29}" y="{BOT1 + 48}" font-size="11" fill="#57606a">'
            f"{escape(label)}</text>"
        )
        lx += 210

    out.append(
        f'<text x="{RIGHT}" y="{BOT1 + 48}" font-size="10.5" fill="#8c959f" '
        'text-anchor="end">source: bench/results/screenshot_timeline.csv</text>'
    )
    out.append("</svg>")

    OUT.write_text("\n".join(out) + "\n")
    print(f"wrote {OUT} ({len(rows)} points)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
