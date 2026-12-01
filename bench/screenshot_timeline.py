"""Extract dashboard metrics from the raw screenshot timeline with OCR.

The screenshots in `screenshots/` are operational captures from an earlier test
session. This script reads the metric tiles from each frame and writes a CSV so
the evolution classification is based on the frames themselves.

OCR is slow, so the raw text for each frame is cached in
`bench/results/screenshot_ocr/` and reused on the next run.

    python bench/screenshot_timeline.py
"""

from __future__ import annotations

import csv
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "screenshots"
CACHE = ROOT / "bench" / "results" / "screenshot_ocr"
OUT = ROOT / "bench" / "results" / "screenshot_timeline.csv"

TILES = re.compile(
    r"^\s*([\d,]+)\s+([\d.]+%)\s+([\d.,]+\s*(?:ms|s))\s+"
    r"([\d.,]+\s*(?:ms|s))\s+([\d.]+)\s+\$?([\d.,]+)\s*$",
    re.I | re.M,
)


def ocr(path: Path) -> str:
    cached = CACHE / (path.stem + ".txt")
    if cached.exists():
        return cached.read_text(errors="ignore")
    CACHE.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(
            ["tesseract", str(path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception:  # noqa: BLE001
        return ""
    cached.write_text(r.stdout)
    return r.stdout


def first(pattern: str, text: str, group: int = 1) -> str:
    m = re.search(pattern, text, flags=re.I | re.M)
    return m.group(group).strip() if m else ""


def tiles(text: str) -> tuple[str, ...]:
    """Return (requests, error rate, p95 hit, p95 miss, throughput, spend).

    The header row is followed by an icon row (`7 $`) and then the values, so
    this scans the lines after `REQUESTS ERROR RATE ...` for the value row
    instead of assuming a fixed offset.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "REQUESTS" in line.upper() and "THROUGHPUT" in line.upper():
            for candidate in lines[i : i + 4]:
                m = TILES.match(candidate)
                if m:
                    return tuple(g.strip() for g in m.groups())
    return ("",) * 6


def parse(text: str) -> dict:
    requests, err, p95h, p95m, tps, spend = tiles(text)

    # Hit rate is rendered as a large `27%` immediately above the `hit rate`
    # label, with a lookup count between them.
    hr = ""
    idx = text.upper().find("CACHE HIT RATE")
    if idx != -1:
        tail = text[idx:]
        for line in tail.splitlines()[:8]:
            m = re.fullmatch(r"\s*(\d{1,3})%\s*", line)
            if m:
                hr = m.group(1) + "%"
                break

    return {
        "requests": requests.replace(",", ""),
        "error_rate": err,
        "p95_hit": p95h,
        "p95_miss": p95m,
        "throughput": tps,
        "spend_usd": spend,
        "hit_rate": hr,
        "hits": first(r"\bhit\s+(\d+)", text),
        "misses": first(r"\bmiss\s+(\d+)", text),
        "bypass": first(r"\bbypass\s+(\d+)", text),
        "upstream_avoided": first(r"(\d+)\s+upstream avoided", text),
        "leaders": first(r"(\d+) leaders", text),
        "coalesced": first(r"(\d+) coalesced", text),
        "backend_ok": first(r"mock-local\s+healthy\s+closed\s+[\d/]+\s+(\d+)", text),
    }


def main() -> int:
    files = sorted(SRC.glob("Screenshot 2026-11-22 at *.png"))
    rows = []
    for i, path in enumerate(files, 1):
        rows.append({"file": path.name, **parse(ocr(path))})
        if i % 50 == 0:
            print(f"parsed {i}/{len(files)}", flush=True)

    with OUT.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    filled = sum(1 for r in rows if r["requests"])
    print(f"wrote {OUT} ({len(rows)} frames, {filled} with a requests value)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
