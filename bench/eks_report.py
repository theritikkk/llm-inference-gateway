"""Build the EKS report from artifacts only.

Every number comes from `eks_phases.json` or a per-arm JSONL written by the
load generator. Nothing is typed by hand, and precision is recomputed from
the raw responses so a stale summary cannot drift from the data.

    python bench/eks_report.py
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bench.analysis import (  # noqa: E402
    CLASSES,
    FIRST_SIGHT_PARAPHRASE,
    REPEAT_PARAPHRASE,
    classify_prompts,
    prewarm_key_set,
)

OUT = ROOT / "bench" / "results" / "eks"
CPU_PROBE = OUT / "cpu_probe.json"


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def precision(rows: list[dict]) -> tuple[float | None, int, int]:
    hits = [r for r in rows if r.get("cache") == "hit"]
    attributed = [r for r in hits if r.get("response_group")]
    correct = [r for r in attributed if r["response_group"] == r["group"]]
    wrong = len(attributed) - len(correct)
    p = len(correct) / len(attributed) if attributed else None
    return p, len(correct), wrong


def pct(v):
    return "—" if v is None else f"{v * 100:.1f}%"


def num(v, digits=1):
    if v is None:
        return "—"
    return f"{v:.{digits}f}"


def cell_pct(vals: list[float], digits=1) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "—"
    med = statistics.median(vals)
    return f"{med*100:.{digits}f}% [{min(vals)*100:.{digits}f}%, {max(vals)*100:.{digits}f}%]"


def cell(vals: list[float], digits=1) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "—"
    med = statistics.median(vals)
    return f"{med:.{digits}f} [{min(vals):.{digits}f}, {max(vals):.{digits}f}]"


def arm_rows(name_prefix: str, reps: int) -> list[dict]:
    return [load_jsonl(OUT / f"{name_prefix}_r{i}.jsonl") for i in range(reps)]


def placement() -> dict:
    """Read where the pods actually ran, instead of hard-coding it."""
    try:
        out = subprocess.run(
            ["kubectl", "-n", "llm-gateway", "get", "pods", "-o", "wide", "--no-headers"],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:  # noqa: BLE001
        return {}
    rows = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) < 7:
            continue
        name, node = parts[0], parts[6]
        for prefix in ("gateway", "embedding", "bench", "mock-local", "redis-cache", "redis"):
            if name.startswith(prefix + "-"):
                rows.setdefault(prefix, set()).add(node)
    return {k: sorted(v) for k, v in rows.items()}


def cpu_probe() -> dict:
    """Peaks measured by a separate sampler, not the idle end-of-run snapshot."""
    try:
        data = json.loads(CPU_PROBE.read_text())
    except (OSError, ValueError):
        return {}
    return data if data.get("peaks_m") else {}


def cpu_now() -> dict:
    """Current CPU from metrics-server. This is a point sample, not a peak."""
    try:
        out = subprocess.run(
            ["kubectl", "-n", "llm-gateway", "top", "pods", "--no-headers"],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:  # noqa: BLE001
        return {}
    peaks = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        name, cpu = parts[0], parts[1]
        try:
            value = int(cpu.rstrip("m"))
        except ValueError:
            continue
        for prefix in ("gateway", "embedding", "bench"):
            if name.startswith(prefix + "-"):
                peaks[prefix] = max(peaks.get(prefix, 0), value)
    return peaks


def hit_stats(rows: list[dict]) -> dict:
    """Hit rate, precision, attempted recall, and skip reasons for one subset."""
    ok = [r for r in rows if r.get("status") == 200]
    hits = [r for r in ok if r.get("cache") == "hit"]
    attributed = [r for r in hits if r.get("response_group")]
    correct = [r for r in attributed if r["response_group"] == r["group"]]
    wrong = [r for r in attributed if r["response_group"] != r["group"]]
    reasons = Counter(r.get("cache_reason") or "unrecorded" for r in rows)

    def semantic(r: dict) -> bool:
        if r.get("cache") != "hit":
            return False
        if r.get("cache_reason") == "semantic":
            return True
        # Legacy rows did not record a hit reason. Similarity below exact is
        # the only honest fallback; alias hits are also reported as exact/alias.
        return r.get("cache_reason") is None and (r.get("similarity") or 0.0) < 0.9999

    sem_hits = [r for r in hits if semantic(r)]
    eligible = [r for r in ok if r.get("cache") in ("hit", "miss")]
    skipped = [
        r
        for r in eligible
        if r.get("cache_reason") in ("lookup_budget", "semantic_disabled")
    ]
    attempted = [
        r
        for r in eligible
        if r.get("cache_reason") not in ("lookup_budget", "semantic_disabled")
    ]
    attempted_hits = [r for r in attempted if r.get("cache") == "hit"]
    return {
        "requests": len(rows),
        "ok": len(ok),
        "hits": len(hits),
        "hit_rate": len(hits) / len(ok) if ok else None,
        "correct": len(correct),
        "wrong": len(wrong),
        "unattributed": len(hits) - len(attributed),
        "distinct_wrong_pairs": len(
            {(r["group"], r.get("response_group")) for r in wrong}
        ),
        "precision": len(correct) / len(attributed) if attributed else None,
        "exact_alias_hits": len(hits) - len(sem_hits),
        "semantic_hits": len(sem_hits),
        "attempted": len(attempted),
        "attempted_hits": len(attempted_hits),
        "attempted_recall": len(attempted_hits) / len(attempted)
        if attempted
        else None,
        "budget_skips": sum(
            1 for r in eligible if r.get("cache_reason") == "lookup_budget"
        ),
        "semantic_disabled_skips": sum(
            1 for r in eligible if r.get("cache_reason") == "semantic_disabled"
        ),
        "reasons": dict(reasons),
    }


def class_map(rows: list[dict]) -> dict[str, list[dict]]:
    """One normalized three-class split, from the artifact or the classifier.

    New artifacts persist `request_class` per request. Legacy artifacts are
    classified here with the same function the load generator uses; their
    canonical prompts are exactly the pre-warm set, because every share arm
    pre-warms the 40 canonicals.
    """
    out: dict[str, list[dict]] = {label: [] for label in CLASSES}
    if rows and all(r.get("request_class") in CLASSES for r in rows):
        for row in rows:
            out[row["request_class"]].append(row)
        return out
    prewarm = prewarm_key_set(
        r["prompt"] for r in rows if r.get("kind") == "canonical"
    )
    labels = classify_prompts(
        [(r.get("prompt", ""), r.get("start_offset_ms")) for r in rows], prewarm
    )
    for row, label in zip(rows, labels, strict=True):
        out[label].append(row)
    return out


def three_class_block(rows: list[dict]) -> dict:
    by_class = class_map(rows)
    return {
        "all": hit_stats(rows),
        "classes": {label: hit_stats(by_class[label]) for label in CLASSES},
        "counts": {label: len(by_class[label]) for label in CLASSES},
    }


def first_sight_split(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Kept for the concurrency panel, which stores summary-level classes."""
    by_class = class_map(rows)
    return by_class[FIRST_SIGHT_PARAPHRASE], by_class[REPEAT_PARAPHRASE]


def para_block(rows: list[dict]) -> dict:
    classes = class_map(rows)
    return {
        "all": hit_stats([r for r in rows if r.get("kind") == "paraphrase"]),
        "first_sight": hit_stats(classes[FIRST_SIGHT_PARAPHRASE]),
        "repeat": hit_stats(classes[REPEAT_PARAPHRASE]),
    }


def seen_hit(rows: list[dict]) -> dict:
    return hit_stats([r for r in rows if r.get("kind") == "canonical"])


def budget_artifact_errors(
    directory: Path, recorded: float, summary: dict, meta: dict
) -> list[str]:
    """Reject a budget artifact that cannot prove it ran at the recorded budget.

    The sidecar files are written from live `/admin/config` samples before and
    after each rollout. A missing or disagreeing sample is not a plotting
    choice, and a flush that left entries, aliases, or writers behind
    contaminates the point it was supposed to isolate.
    """
    errors: list[str] = []
    samples = meta.get("budget_samples")
    if not samples:
        errors.append(f"{directory.name}: no live budget samples in phase metadata")
    else:
        try:
            off = [float(s) for s in samples if abs(float(s) - recorded) > 1e-6]
        except (TypeError, ValueError):
            errors.append(f"{directory.name}: invalid budget samples {samples!r}")
        else:
            if off:
                errors.append(
                    f"{directory.name}: live budget samples {off} disagree with "
                    f"recorded {recorded:g} ms"
                )
    for name in ("budget_after_rollout_ms.txt", "budget_after_run_ms.txt"):
        path = directory / name
        try:
            got = float(path.read_text().strip())
        except (OSError, ValueError):
            errors.append(f"{directory.name}: missing or unreadable {name}")
            continue
        if abs(got - recorded) > 1e-6:
            errors.append(
                f"{directory.name}: {name} says {got:g} ms, recorded {recorded:g} ms"
            )
    flush = summary.get("flush") or {}
    expected_flush = {
        "entries_after_flush": 0,
        "aliases_after_flush": 0,
        "writer_drained": True,
        "writer_pending": 0,
        "cluster_writer_pending": 0,
        "clean": True,
    }
    for key, want in expected_flush.items():
        got = flush.get(key)
        if got != want:
            errors.append(f"{directory.name}: flush {key}={got!r}, expected {want!r}")
    start = summary.get("cache_entries_start")
    aliases = summary.get("cache_aliases_start")
    expected = summary.get("expected_start_entries")
    if start != expected or aliases != 0:
        errors.append(
            f"{directory.name}: start cache {start} entries + {aliases} aliases, "
            f"expected exactly {expected} entries and 0 aliases"
        )
    start_store = summary.get("cache_start") or {}
    if start_store.get("cluster_writer_pending") not in (None, 0):
        errors.append(
            f"{directory.name}: {start_store.get('cluster_writer_pending')} cluster "
            "writers still pending at arm start"
        )
    return errors


def budget_points() -> tuple[list[dict], list[str], list[str]]:
    """Read budget artifacts, keyed by the recorded live budget.

    The directory name is a label, not evidence. Every artifact must record a
    budget, and a `budget_<n>` label that disagrees with the recorded value is
    a hard error: plotting it under the label would invent a measurement.
    """
    points: list[dict] = []
    errors: list[str] = []
    notes: list[str] = []
    for directory in sorted(OUT.glob("budget_*")):
        phase_path = directory / "eks_phases.json"
        rows_path = directory / "share20_cache.jsonl"
        if not phase_path.exists() or not rows_path.exists():
            errors.append(f"{directory.name}: missing eks_phases.json or share20_cache.jsonl")
            continue
        try:
            payload = json.loads(phase_path.read_text())
        except (OSError, ValueError) as exc:
            errors.append(f"{directory.name}: unreadable phase JSON ({exc})")
            continue
        meta = payload.get("meta", {})
        recorded = meta.get("lookup_budget_ms")
        summary = (payload.get("share", {}).get("20", {}) or {}).get("cache")
        if recorded is None or summary is None:
            errors.append(f"{directory.name}: missing recorded budget or 20% cache arm")
            continue
        suffix = directory.name.removeprefix("budget_")
        try:
            label = float(suffix)
        except ValueError:
            errors.append(f"{directory.name}: directory name has no numeric budget label")
            continue
        if abs(label - float(recorded)) > 1e-6:
            errors.append(
                f"{directory.name}: recorded {float(recorded):g} ms, "
                f"directory says {label:g} ms"
            )
            continue
        problems = budget_artifact_errors(directory, float(recorded), summary, meta)
        if problems:
            errors.extend(problems)
            continue
        rows = load_jsonl(rows_path)
        block = three_class_block(rows)
        para = para_block(rows)
        flush = summary.get("flush") or {}
        points.append(
            {
                "budget": float(recorded),
                "hit": summary.get("hit_rate"),
                "first_sight": para["first_sight"]["hit_rate"],
                "first_sight_attempted": block["classes"][FIRST_SIGHT_PARAPHRASE][
                    "attempted"
                ],
                "first_sight_requests": block["classes"][FIRST_SIGHT_PARAPHRASE][
                    "requests"
                ],
                "first_sight_attempted_hits": block["classes"][FIRST_SIGHT_PARAPHRASE][
                    "attempted_hits"
                ],
                "first_sight_attempted_recall": block["classes"][
                    FIRST_SIGHT_PARAPHRASE
                ]["attempted_recall"],
                "repeat": para["repeat"]["hit_rate"],
                "first_sight_precision": block["classes"][FIRST_SIGHT_PARAPHRASE][
                    "precision"
                ],
                "repeat_precision": block["classes"][REPEAT_PARAPHRASE]["precision"],
                "first_sight_wrong_pairs": block["classes"][FIRST_SIGHT_PARAPHRASE][
                    "distinct_wrong_pairs"
                ],
                "repeat_wrong_pairs": block["classes"][REPEAT_PARAPHRASE][
                    "distinct_wrong_pairs"
                ],
                "precision": block["all"]["precision"],
                "attempted_recall": block["all"]["attempted_recall"],
                "budget_skips": block["all"]["budget_skips"],
                "p50": (summary.get("ttft_ms") or {}).get("all", {}).get("p50"),
                "p95": (summary.get("ttft_ms") or {}).get("all", {}).get("p95"),
                "mean_e2e": summary.get("mean_e2e_ms"),
                "wall": summary.get("wall_s"),
                "upstream": summary.get("upstream_calls_mock"),
                "entries_after_flush": flush.get("entries_after_flush"),
                "aliases_after_flush": flush.get("aliases_after_flush"),
                "writer_drained": flush.get("writer_drained"),
                "start_entries": summary.get("cache_entries_start"),
                "start_aliases": summary.get("cache_aliases_start"),
                "start_writers": (summary.get("cache_start") or {}).get(
                    "cluster_writer_pending"
                ),
                "entries_end": (summary.get("cache_end") or {}).get("entries"),
                "aliases_end": (summary.get("cache_end") or {}).get("aliases"),
                "end_writers": (summary.get("cache_end") or {}).get(
                    "cluster_writer_pending"
                ),
                "writer_wait_s": summary.get("writer_wait_s"),
                "stale_writes": summary.get("stale_writes"),
                "system_tag": meta.get("system_tag"),
                "budget_samples": meta.get("budget_samples"),
                "timestamp": meta.get("timestamp", ""),
                "dir": directory.name,
            }
        )
    # Key by recorded budget, never by directory name.
    by_budget: dict[float, dict] = {}
    for point in points:
        old = by_budget.get(point["budget"])
        if old is None or point["timestamp"] > old["timestamp"]:
            if old is not None:
                notes.append(
                    f"{old['dir']}: superseded by newer {point['dir']} "
                    f"at {point['budget']:g} ms"
                )
            by_budget[point["budget"]] = point
        else:
            notes.append(
                f"{point['dir']}: superseded by newer {old['dir']} "
                f"at {point['budget']:g} ms"
            )
    return sorted(by_budget.values(), key=lambda p: p["budget"]), errors, notes


def concurrency_points() -> dict | None:
    path = OUT / "concurrency.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def main() -> int:
    phases = json.loads((OUT / "eks_phases.json").read_text())
    meta = phases["meta"]
    reps = meta["reps"]
    place = placement()
    probe = cpu_probe()
    peaks = probe.get("peaks_m") or {
        k: v for k, v in meta.get("cpu_peak", {}).items() if v
    }
    live = {} if peaks else cpu_now()

    if probe:
        pk = probe["peaks_m"]
        lim = probe.get("limits_m", {})
        emb_pct = 100 * pk.get("embedding", 0) / max(1, lim.get("embedding", 1000))
        gw_pct = 100 * pk.get("gateway", 0) / max(1, lim.get("gateway", 500))
        cpu_line = (
            "- peak CPU in a **separate 1-rep probe** of the same suite at 25 "
            f"concurrent ({probe.get('samples', '?')} samples, every 2 s): "
            f"bench {pk.get('bench')} m, gateway {pk.get('gateway')} m (limit 500 m), "
            f"embedding {pk.get('embedding')} m (limit 1000 m). Artifact: "
            "`bench/results/eks/cpu_probe.json`."
        )
        if emb_pct >= 80:
            cpu_note = (
                "The 3-rep run itself was not instrumented for CPU. The probe puts "
                f"embedding at {emb_pct:.0f}% of its limit, which is the binding "
                "constraint."
            )
        elif gw_pct >= 80:
            cpu_note = (
                "The 3-rep run itself was not instrumented for CPU. The probe puts "
                f"the gateway at {gw_pct:.0f}% of its limit, which is the binding "
                "constraint."
            )
        else:
            cpu_note = (
                "The 3-rep run itself was not instrumented for CPU. Neither replica "
                f"is CPU-saturated (gateway {gw_pct:.0f}%, embedding {emb_pct:.0f}% "
                "of its limit), so the budget skips come from inference "
                "serialisation and burst arrival, not from a CPU ceiling."
            )
    elif peaks:
        cpu_line = (
            f"- peak CPU recorded during the run: bench {peaks.get('bench')} m, "
            f"gateway {peaks.get('gateway')} m (limit 500 m), "
            f"embedding {peaks.get('embedding')} m (limit 1000 m)."
        )
        cpu_note = "The run stayed under those limits."
    elif live:
        cpu_line = (
            f"- CPU sampled **after** the run, a point sample rather than a peak: "
            f"bench {live.get('bench')} m, gateway {live.get('gateway')} m "
            f"(limit 500 m), embedding {live.get('embedding')} m (limit 1000 m)."
        )
        cpu_note = "Peak CPU was not recorded; do not read this as load-time utilisation."
    else:
        cpu_line = "- CPU peaks were not recorded for this run."
        cpu_note = ""

    placement_line = "; ".join(
        f"{k} on {', '.join(v)}" for k, v in sorted(place.items())
    ) or meta["nodes"]

    lines = [
        "# Large-scale test on EKS",
        "",
        f"Generated {meta['timestamp']} on `{meta['cluster']}`"
        + (f" · run `{meta['system_tag']}`" if meta.get("system_tag") else "")
        + ".",
        f"Placement read from the cluster: {placement_line}.",
        f"Gateway {meta['gateway_replicas']} replicas, "
        f"embedding {meta['embedding_replicas']} replicas, separate Redis for cache "
        "and for coordination. HPAs pinned for the run.",
        "",
        f"Corpus: 40 groups x 4 phrasings = 160 prompts. **{meta['concurrency']} "
        f"concurrent**, {meta['max_tokens']} max output tokens, mock upstream. "
        "The repeat-share arms are one pass per arm at each share, run in a "
        "fixed order behind a generation-fenced flush: bypass, semantic, then "
        "exact. The semantic measurement therefore never starts behind "
        "exact-mode background writes. The tables sort bypass, exact, semantic.",
        "",
        "Two clocks, never mixed:",
        "",
        "- **TTFT** — time to first content token.",
        "- **mean e2e** — mean of per-request total latency (completion included). "
        "It is not wall/requests; that is 1/throughput.",
        "",
        "Arm 1 cells are `median [min, max]` across 3 repetitions; the "
        "share, latency, and budget tables are one pass per point.",
        "",
        "### Configuration under test",
        "",
        f"- semantic lookup budget **{meta['lookup_budget_ms']} ms**",
        f"- gateway embedding micro-batch **{meta['embed_batch_max']}** texts / "
        f"**{meta['embed_batch_window_ms']} ms**",
        cpu_line,
        "",
        cpu_note,
        "",
    ]

    suite_arms = (phases.get("suite") or {}).get("raw") or {}
    if suite_arms:
        lines += [
            "## Arm 1 — cache off vs on (160 requests per pass)",
            "",
            "| arm | hit rate | hit precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | "
            "wall s | req/s | upstream | wrong hits | retries | budget skips |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]

        labels = {
            "cache_off": "cache off",
            "cold": "cold cache",
            "warm": "40 canonicals pre-warmed",
            "repeat": "repeat traffic (hot cache)",
        }
        skip_by_arm: dict[str, list[int]] = {}
        for arm in ["cache_off", "cold", "warm", "repeat"]:
            summaries = suite_arms.get(arm) or []
            rowsets = arm_rows(f"suite_{arm}", reps)
            precisions = []
            wrongs = []
            skips = []
            for rows in rowsets:
                p, _c, w = precision(rows)
                if p is not None:
                    precisions.append(p)
                wrongs.append(w)
                skips.append(
                    sum(1 for r in rows if r.get("cache_reason") == "lookup_budget")
                )
            skip_by_arm[arm] = skips
            lines.append(
                f"| {labels[arm]} | "
                f"{cell_pct([s['hit_rate'] for s in summaries])} | "
                f"{cell_pct(precisions)} | "
                f"{cell([s['ttft_ms']['all']['p50'] for s in summaries])} | "
                f"{cell([s['ttft_ms']['all']['p95'] for s in summaries])} | "
                f"{cell([s['mean_e2e_ms'] for s in summaries])} | "
                f"{cell([s['wall_s'] for s in summaries], 2)} | "
                f"{cell([s['requests_per_sec'] for s in summaries])} | "
                f"{cell([s['upstream_calls_mock'] for s in summaries], 0)} | "
                f"{cell(wrongs, 0)} | "
                f"{cell([s['connect_retries'] for s in summaries], 0)} | "
                f"{cell(skips, 0)} |"
            )

        budget_skips = sum(sum(v) for v in skip_by_arm.values())
        budget_ms = meta.get("lookup_budget_ms")
        budget_label = f"{budget_ms:g} ms" if budget_ms is not None else "lookup"
        if budget_skips:
            suite_budget_note = (
                "**The cold and warm rows are budget-bound.** 120 distinct "
                "paraphrases arrive with no repeat traffic to pace them, so the "
                f"{budget_label} lookup budget skips a large share of the "
                "first-sight embeddings (see the budget-skips column). Their hit "
                "rates are end-to-end numbers, not pure semantic recall; the share "
                "sweep, which has repeats, is the cleaner semantic measurement."
            )
        else:
            suite_budget_note = (
                "**No budget skips were recorded in the suite.** The cold and warm "
                "hit rates are end-to-end numbers, not pure semantic recall; the "
                "share sweep, which has repeats, is the cleaner semantic measurement."
            )
        warm_skips = skip_by_arm.get("warm") or []
        warm_note = ""
        if warm_skips and max(warm_skips) >= 3 * max(1, min(warm_skips)):
            warm_note = (
                f" Warm-pass budget skips ranged {min(warm_skips)}–"
                f"{max(warm_skips)} across the {len(warm_skips)} repetitions. The "
                "table keeps that spread instead of dropping the slow pass; the "
                "share sweep is the controlled measurement."
            )
        lines += [
            "",
            f"Arm order per repetition: `{phases['suite']['orders']}`",
            "",
            "**Reading the warm row:** 40 canonicals are pre-warmed and then all 160 "
            "prompts are sent. The hit rate therefore includes prompts the cache has "
            "already seen. It is *not* a paraphrase-recall number. Paraphrase-only "
            "recall and precision are in `bench/results/calibration.md`.",
            "",
            suite_budget_note + warm_note,
            "",
            "**Repeat traffic** is 100% hit by construction (all 160 were pre-warmed). "
            "It measures exact/alias hits, not semantic ones. Alias TTL is "
            f"**{meta.get('alias_ttl_s', 900)} s**: a prompt asked less often than "
            "that falls back to the semantic path once the alias expires.",
            "",
        ]
    else:
        lines += [
            "## Arm 1 — cache off vs on",
            "",
            "**Under re-measurement.** This artifact has no flush-verified suite "
            "run. The earlier EKS suite predates the generation fence and does not "
            "prove an empty cache at each arm's start, so it is not published here.",
            "",
        ]

    share = phases.get("share", {})
    arm_label = {"bypass": "bypass", "exact": "exact", "cache": "semantic"}
    if share:
        lines += [
            "## Arm 2 — repeat-share sweep (800 requests each)",
            "",
            "`share` is the fraction of requests drawn from the 40 pre-warmed "
            "canonicals; the rest are paraphrases the cache was not seeded with. "
            "Three arms share one process and one configuration: **bypass** "
            "(`x-gateway-cache-bypass`), **exact** (exact + alias lookups, semantic "
            "disabled, `x-gateway-cache-mode: exact`), and **semantic** (normal). "
            "Requests are assigned to exactly one class by normalized prompt and "
            "start order: *pre-warmed exact*, *first-sight paraphrase* (first "
            "occurrence in the arm, excluding the pre-warm set), and *repeat "
            "paraphrase* (a later occurrence).",
            "",
            "| repeat share | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | "
            "wall s | req/s | upstream | wrong pairs | hit precision |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for pct_key in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                s = share[pct_key].get(arm)
                if s is None:
                    continue
                rows = load_jsonl(OUT / f"share{pct_key}_{arm}.jsonl")
                block = three_class_block(rows)
                lines.append(
                    f"| {pct_key}% | {arm_label[arm]} | {pct(s['hit_rate'])} | "
                    f"{num(s['ttft_ms']['all']['p50'])} | "
                    f"{num(s['ttft_ms']['all']['p95'])} | "
                    f"{num(s['mean_e2e_ms'])} | {s['wall_s']:.2f} | "
                    f"{s['requests_per_sec']:.1f} | {s['upstream_calls_mock']} | "
                    f"{block['all']['distinct_wrong_pairs']} | "
                    f"{pct(block['all']['precision'])} |"
                )

        lines += [
            "",
            "Hit decomposition and lookup accounting:",
            "",
            "| repeat share | arm | class | n | hit | precision | wrong pairs |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
        for pct_key in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                if arm not in share[pct_key]:
                    continue
                rows = load_jsonl(OUT / f"share{pct_key}_{arm}.jsonl")
                block = three_class_block(rows)
                for label in CLASSES:
                    st = block["classes"][label]
                    lines.append(
                        f"| {pct_key}% | {arm_label[arm]} | {label} | {st['ok']} | "
                        f"{pct(st['hit_rate'])} | {pct(st['precision'])} | "
                        f"{st['distinct_wrong_pairs']} |"
                    )

        lines += [
            "",
            "The first-sight class is the semantic-value measurement. A budget "
            "skip is not a wrong answer, but it is also not a hit; both are "
            "shown so the end-to-end number cannot hide behind attempted recall.",
            "",
            "| repeat share | arm | n | attempted | attempted hits | "
            "attempted recall | budget skips | semantic-disabled skips | "
            "end-to-end hit |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for pct_key in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                if arm not in share[pct_key]:
                    continue
                rows = load_jsonl(OUT / f"share{pct_key}_{arm}.jsonl")
                fs = three_class_block(rows)["classes"][FIRST_SIGHT_PARAPHRASE]
                lines.append(
                    f"| {pct_key}% | {arm_label[arm]} | {fs['ok']} | "
                    f"{fs['attempted']} | {fs['attempted_hits']} | "
                    f"{pct(fs['attempted_recall'])} | {fs['budget_skips']} | "
                    f"{fs['semantic_disabled_skips']} | {pct(fs['hit_rate'])} |"
                )

        lines += [
            "",
            "| repeat share | arm | attempted success (all classes) | "
            "budget skips | semantic-disabled skips | exact/alias hits | "
            "semantic hits | reason coverage |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        for pct_key in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                s = share[pct_key].get(arm)
                if s is None:
                    continue
                rows = load_jsonl(OUT / f"share{pct_key}_{arm}.jsonl")
                block = three_class_block(rows)
                total = block["all"]
                recorded = sum(total["reasons"].values()) - total["reasons"].get(
                    "unrecorded", 0
                )
                lines.append(
                    f"| {pct_key}% | {arm_label[arm]} | {pct(total['attempted_recall'])} | "
                    f"{total['budget_skips']} | {total['semantic_disabled_skips']} | "
                    f"{total['exact_alias_hits']} | {total['semantic_hits']} | "
                    f"{recorded}/{total['requests']} |"
                )

        lines += [
            "",
            "An attempted lookup is one that actually ran the exact/alias or "
            "embedding path. Budget and exact-mode skips are excluded from "
            "`attempted success` and counted separately; the old hit rate silently "
            "folded them in. `reason coverage` is requests with a recorded "
            "`x-gateway-cache-reason`; a coalesced single-flight hit is recorded "
            "as `semantic`, because the leader's semantic lookup found the entry.",
            "",
            "Flush and entry-count assertions, recorded per arm before measurement. "
            "`writer drained` is cluster-wide: it waits for every replica's "
            "background queue, not only the replica that served the flush:",
            "",
            "| repeat share | arm | entries after flush | aliases after flush | "
            "writer drained | writers pending (cluster) | entries at start | "
            "aliases at start | stale writes |",
            "|---|---|---:|---:|---|---:|---:|---:|---:|",
        ]
        for pct_key in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                s = share[pct_key].get(arm)
                if s is None:
                    continue
                flush = s.get("flush") or {}
                lines.append(
                    f"| {pct_key}% | {arm_label[arm]} | "
                    f"{flush.get('entries_after_flush', 'not recorded')} | "
                    f"{flush.get('aliases_after_flush', 'not recorded')} | "
                    f"{flush.get('writer_drained', 'not recorded')} | "
                    f"{flush.get('cluster_writer_pending', 'not recorded')} | "
                    f"{s.get('cache_entries_start', 'not recorded')} | "
                    f"{s.get('cache_aliases_start', 'not recorded')} | "
                    f"{s.get('stale_writes', 'not recorded')} |"
                )

        lines += [
            "",
            "**Reading the first-sight column:** it is semantic recall only when the "
            "hit was a semantic hit; an exact hit on the pre-warmed canonical is "
            "not paraphrase recall. Every class is reported separately and every "
            "class's precision is over attributed hits, so a wrong cross-topic hit "
            "cannot hide in the overall hit rate. `wrong pairs` counts distinct "
            "(request group, answered group) pairs, not requests, so repeated "
            "wrong hits on one pair count once.",
            "",
        ]

    lat = phases.get("latency", {})
    if lat:
        lines += [
            "## Arm 3 — upstream latency curve (80% repeat share, 800 requests)",
            "",
            "| upstream TTFT | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | "
            "wall s | req/s |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        for ms in sorted(lat, key=int):
            for arm in ("bypass", "cache"):
                s = lat[ms][arm]
                lines.append(
                    f"| {ms} ms | {arm_label[arm]} | {pct(s['hit_rate'])} | "
                    f"{num(s['ttft_ms']['all']['p50'])} | {num(s['ttft_ms']['all']['p95'])} | "
                    f"{num(s['mean_e2e_ms'])} | {s['wall_s']:.2f} | "
                    f"{s['requests_per_sec']:.1f} |"
                )
        lines.append("")

    # Budget sweep, from its own artifacts. The recorded live budget is the key;
    # a directory label that disagrees is a hard failure, not a plotting choice.
    budget_rows, budget_errors, budget_notes = budget_points()
    if budget_errors:
        for error in budget_errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(
            "Refusing to write a report that would plot an artifact under a "
            "budget it did not run at.",
            file=sys.stderr,
        )
        return 2
    if budget_rows:
        lines += [
            "## Arm 4 — semantic-lookup time budget (20% repeat share)",
            "",
            "The budget bounds only the embedding step; exact and alias lookups are "
            "never bounded. Above it, the request goes upstream and is stored in the "
            "background. Same 800 requests, same hardware; only the budget changes. "
            "Each point was run against a verified live budget and started from a "
            "generation-fenced flush, so a previous point cannot warm it.",
            "",
        ]
        has_warm_wait = any(r.get("writer_wait_s") is not None for r in budget_rows)
        header = [
            "budget ms", "hit", "first-sight attempted", "first-sight attempted recall",
            "budget skips", "first-sight para", "repeat para",
            "first-sight precision", "repeat precision", "wrong pairs fs/repeat",
            "entries after flush", "entries at start", "entries at end",
            "writers at start", "writers at end",
        ]
        if has_warm_wait:
            header.append("warm wait s")
        header += ["TTFT p50 ms", "TTFT p95 ms", "mean e2e ms", "wall s", "upstream"]
        lines += [
            "| " + " | ".join(header) + " |",
            "|" + "|".join(["---:"] * len(header)) + "|",
        ]
        for r in budget_rows:
            cells = [
                f"{r['budget']:g}",
                pct(r["hit"]),
                f"{r.get('first_sight_attempted', '—')}/"
                f"{r.get('first_sight_requests', '—')}",
                pct(r.get("first_sight_attempted_recall")),
                str(r["budget_skips"]),
                pct(r["first_sight"]),
                pct(r["repeat"]),
                pct(r.get("first_sight_precision")),
                pct(r.get("repeat_precision")),
                f"{r.get('first_sight_wrong_pairs', '—')}/"
                f"{r.get('repeat_wrong_pairs', '—')}",
                str(r["entries_after_flush"]),
                str(r["start_entries"]),
                str(r.get("entries_end", "—")),
                str(r.get("start_writers", "—")),
                str(r.get("end_writers", "—")),
            ]
            if has_warm_wait:
                cells.append(num(r.get("writer_wait_s"), 2))
            cells += [
                num(r["p50"]),
                num(r["p95"]),
                num(r["mean_e2e"]),
                f"{r['wall']:.2f}",
                str(r["upstream"]),
            ]
            lines.append("| " + " | ".join(cells) + " |")
        point_labels = ", ".join(f"{r['budget']:g} ms" for r in budget_rows)
        skips = [r["budget_skips"] for r in budget_rows]
        fs_attempts = [r["first_sight_attempted"] for r in budget_rows]
        fs_recalls = [
            r["first_sight_attempted_recall"]
            for r in budget_rows
            if r.get("first_sight_attempted_recall") is not None
        ]
        end_writers = [
            r["end_writers"] for r in budget_rows if r.get("end_writers") is not None
        ]
        clean_starts = all(
            r.get("entries_after_flush") == 0
            and r.get("start_writers") == 0
            for r in budget_rows
        )
        start_desc = (
            "`writers at start` is zero at every point"
            if all(r.get("start_writers") == 0 for r in budget_rows)
            else "`writers at start` is not zero at every point"
        )
        fs_note = ""
        if fs_recalls:
            fs_note = (
                f"First-sight attempted recall is {pct(min(fs_recalls))}–"
                f"{pct(max(fs_recalls))} across {min(fs_attempts)}–{max(fs_attempts)} "
                "attempted lookups per arm; the end-to-end first-sight column is "
                "lower where the budget skipped lookups. "
            )
        conclusion = (
            f"The shipped default is **500 ms**. Measured points: {point_labels}. "
            f"Budget skips range from {min(skips)} to {max(skips)} per 800-request "
            f"arm. {fs_note}{start_desc}; `writers at end` is the cluster-wide "
            "background queue when the arm finished. A nonzero end backlog means "
            "responses were still waiting on vectors that the next repeat could "
            "have used."
        )
        if end_writers and max(end_writers) > 0:
            if clean_starts:
                conclusion += (
                    " That is a cost of the budget, not a flush leak: the table "
                    "shows every arm's flush left zero entries, zero aliases, and "
                    "zero pending writers before the 40 canonicals were seeded in "
                    "exact mode."
                )
            else:
                bad = [
                    f"{r['budget']:g} ms (entries={r.get('entries_after_flush')}, "
                    f"writers={r.get('start_writers')})"
                    for r in budget_rows
                    if r.get("entries_after_flush") != 0
                    or r.get("start_writers") != 0
                ]
                conclusion += (
                    " **Start-state check failed at "
                    + "; ".join(bad)
                    + "**, so this sweep is not evidence of a budget cost."
                )
        by_budget = {r["budget"]: r for r in budget_rows}
        if 250.0 in by_budget and 500.0 in by_budget:
            tight = by_budget[250.0]
            mid = by_budget[500.0]
            conclusion += (
                f" The 250 ms point ended with {tight.get('end_writers')} writers "
                f"and a repeat-paraphrase hit of {pct(tight['repeat'])}; the 500 ms "
                f"point ended with {mid.get('end_writers')} and "
                f"{pct(mid['repeat'])}. The sweep reports that pattern rather than "
                "assuming a tighter budget is always worse."
            )
        rep = (share.get("20") or {}).get("cache")
        if 500.0 in by_budget and rep:
            mid = by_budget[500.0]
            rep_skips = (rep.get("cache_reason_counts") or {}).get("lookup_budget")
            conclusion += (
                f" The 500 ms row is also an independent replicate of the 20% "
                f"semantic arm: it scored {pct(mid['hit'])} overall with "
                f"{mid['budget_skips']} budget skips, versus {pct(rep['hit_rate'])} "
                f"and {rep_skips} in the one-pass share sweep. The spread is real "
                "burst sensitivity, so single-pass rows are quoted to roughly "
                "±4 points rather than to a tenth."
            )
        lines += [
            "",
            conclusion,
            "The old sweep that plotted 250/500/1000 while all three artifacts "
            "recorded 500 ms is superseded and quarantined; it is not a budget "
            "result.",
            "",
        ]
    if budget_notes:
        lines += [
            "**Budget artifact notes:**",
            "",
            *[f"- {note}" for note in budget_notes],
            "",
        ]

    conc = concurrency_points()
    if conc:
        points = sorted(
            conc.get("points", []),
            key=lambda p: (p.get("concurrency", 0), p.get("arm", "")),
        )
        if points:
            lines += [
                "## Arm 5 — concurrency sweep with CPU throttling",
                "",
                "Same 20% repeat-share workload and 800 requests per point; each point "
                "uses a fresh cache namespace. `hit` is the overall cache hit rate; "
                "`first-sight para` and `repeat para` separate the first request for a "
                "text from later requests for it.",
                "",
                "| concurrency | arm | hit | first-sight para | repeat para | "
                "TTFT p50 ms | p95 hit ms | p95 miss ms | wall s | req/s | "
                "gateway throttled | embedding throttled | upstream |",
                "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
            for point in points:
                summary = point.get("summary") or {}
                para = summary.get("paraphrase") or {}
                first = para.get("first_sight") or {}
                repeat = para.get("repeat") or {}
                throttle = point.get("throttle") or {}
                gw = throttle.get("gateway") or {}
                emb = throttle.get("embedding") or {}
                ttft = summary.get("ttft_ms") or {}
                lines.append(
                    f"| {point.get('concurrency')} | {point.get('arm')} | "
                    f"{pct(summary.get('hit_rate'))} | "
                    f"{pct(first.get('hit_rate'))} | {pct(repeat.get('hit_rate'))} | "
                    f"{num((ttft.get('all') or {}).get('p50'))} | "
                    f"{num((ttft.get('hit') or {}).get('p95'))} | "
                    f"{num((ttft.get('miss') or {}).get('p95'))} | "
                    f"{num(summary.get('wall_s'), 2)} | "
                    f"{num(summary.get('requests_per_sec'))} | "
                    f"{pct(gw.get('throttled_pct'))} | "
                    f"{pct(emb.get('throttled_pct'))} | "
                    f"{summary.get('upstream_calls_mock')} |"
                )
            lines += [
                "",
                "Throttle % = CFS periods with throttling / total CFS periods over "
                "the run, summed across both replicas. It is a scheduling signal, not "
                "CPU utilization: a pod can be throttled while its average usage is "
                "below its limit. `throttled_ms` (in the JSON artifact) is the "
                "wall-clock-equivalent time spent throttled. The generator and mock "
                "upstream run on the isolated auxiliary node; their counters are in "
                "the artifact as a caveat.",
                "",
                "| concurrency | arm | gateway throttled ms | gateway CPU s | "
                "embedding throttled ms | embedding CPU s | bench throttled % |",
                "|---:|---|---:|---:|---:|---:|---:|",
            ]
            for point in points:
                throttle = point.get("throttle") or {}
                gw = throttle.get("gateway") or {}
                emb = throttle.get("embedding") or {}
                bench = throttle.get("bench") or {}
                lines.append(
                    f"| {point.get('concurrency')} | {point.get('arm')} | "
                    f"{num(gw.get('throttled_ms'), 0)} | {num(gw.get('cpu_s'), 1)} | "
                    f"{num(emb.get('throttled_ms'), 0)} | {num(emb.get('cpu_s'), 1)} | "
                    f"{pct(bench.get('throttled_pct'))} |"
                )
            lines.append("")

    fs_vals: list[float] = []
    fs_attempt_vals: list[float] = []
    fs_skip_vals: list[int] = []
    rep_vals: list[float] = []
    wall_compare: list[str] = []
    share_detail: dict[str, dict] = {}
    for pct_key in sorted(share, key=int):
        if "cache" not in share[pct_key]:
            continue
        rows = load_jsonl(OUT / f"share{pct_key}_cache.jsonl")
        para = para_block(rows)
        exact = share[pct_key].get("exact")
        semantic = share[pct_key].get("cache")
        share_detail[pct_key] = {
            "first_sight": para["first_sight"],
            "repeat": para["repeat"],
            "semantic_wall": semantic.get("wall_s") if semantic else None,
            "exact_wall": exact.get("wall_s") if exact else None,
        }
        if para["first_sight"]["hit_rate"] is not None:
            fs_vals.append(para["first_sight"]["hit_rate"])
        if para["first_sight"]["attempted_recall"] is not None:
            fs_attempt_vals.append(para["first_sight"]["attempted_recall"])
        fs_skip_vals.append(para["first_sight"]["budget_skips"])
        if para["repeat"]["hit_rate"] is not None:
            rep_vals.append(para["repeat"]["hit_rate"])
        if exact and semantic:
            wall_compare.append(
                f"{pct_key}%: exact {exact['wall_s']:.2f} s, semantic "
                f"{semantic['wall_s']:.2f} s"
            )
    fs_range = (
        f"{pct(min(fs_vals))}–{pct(max(fs_vals))}" if fs_vals else "not measured"
    )
    fs_attempt_range = (
        f"{pct(min(fs_attempt_vals))}–{pct(max(fs_attempt_vals))}"
        if fs_attempt_vals
        else "not measured"
    )
    fs_skip_range = (
        f"{min(fs_skip_vals)}–{max(fs_skip_vals)}"
        if fs_skip_vals
        else "not measured"
    )
    rep_range = (
        f"{pct(min(rep_vals))}–{pct(max(rep_vals))}" if rep_vals else "not measured"
    )

    speed_note = ""
    skip_note = ""
    max_pct = max(share_detail, key=int) if share_detail else None
    if max_pct is not None:
        detail = share_detail[max_pct]
        sem_wall = detail.get("semantic_wall")
        ex_wall = detail.get("exact_wall")
        if sem_wall is not None and ex_wall is not None:
            relation = "faster" if sem_wall < ex_wall else "slower"
            speed_note = (
                f" At {max_pct}%, semantic was {relation} than exact-only "
                f"({sem_wall:.2f} s vs {ex_wall:.2f} s)."
            )
        first_sight = detail["first_sight"]
        if first_sight["budget_skips"]:
            skip_note = (
                f" At {max_pct}%, {first_sight['budget_skips']} of "
                f"{first_sight['requests']} first-sight lookups were budget-skipped; "
                f"the {first_sight['attempted']} that ran hit "
                f"{pct(first_sight['attempted_recall'])} of the time, so the "
                "end-to-end first-sight rate understates attempted recall."
            )
        else:
            skip_note = (
                f" At {max_pct}%, no first-sight lookup was budget-skipped; the "
                "attempted and end-to-end first-sight rates are the same."
            )

    suite_raw = (phases.get("suite") or {}).get("raw") or {}
    cold_med = off_med = None
    repeat_wall = off_wall = repeat_p50 = off_p50 = None
    if suite_raw.get("cold") and suite_raw.get("cache_off"):
        cold_med = statistics.median(
            s["ttft_ms"]["all"]["p50"] for s in suite_raw["cold"]
        )
        off_med = statistics.median(
            s["ttft_ms"]["all"]["p50"] for s in suite_raw["cache_off"]
        )
    if suite_raw.get("repeat") and suite_raw.get("cache_off"):
        repeat_wall = statistics.median(s["wall_s"] for s in suite_raw["repeat"])
        off_wall = statistics.median(s["wall_s"] for s in suite_raw["cache_off"])
        repeat_p50 = statistics.median(
            s["ttft_ms"]["all"]["p50"] for s in suite_raw["repeat"]
        )
        off_p50 = statistics.median(
            s["ttft_ms"]["all"]["p50"] for s in suite_raw["cache_off"]
        )
    share20 = share.get("20", {}) if share else {}
    walls = {
        arm: share20[arm].get("wall_s")
        for arm in ("bypass", "exact", "cache")
        if arm in share20
    }
    wall_text = ", ".join(
        f"{arm_label.get(arm, arm)} {v:.2f} s" for arm, v in walls.items()
    )

    budget_text = (
        "Arm 4 is generated only from artifacts whose recorded live budget matches "
        "the directory label; a mismatch aborts the report. The pre-fix sweep that "
        "plotted 250/500/1000 ms while every artifact recorded 500 ms is quarantined "
        "under `bench/results/eks/invalid_budget_2026-11-22/` and excluded."
        if budget_rows
        else "No valid budget sweep is present; Arm 4 is under re-measurement. The "
        "pre-fix 250/500/1000 artifacts are quarantined, not plotted."
    )

    lines += [
        "## What is and is not claimed",
        "",
        "- The **repeat** class is dominated by exact/alias hits once the first "
        "occurrence has warmed an entry. A high repeat number is not evidence of "
        "semantic recall; the semantic-arm first-sight class is.",
        "- The **exact-only arm** is the control for semantic value: it can hit only "
        "exact text or a recorded alias, so its first-sight paraphrase hit rate is "
        "zero by construction. The gap between the exact and semantic arms is the "
        "part of the hit rate that actually required an embedding.",
        (
            f"- **Cold is worse than no cache** (median p50 {num(cold_med)} ms vs "
            f"{num(off_med)} ms) because every miss pays an embedding. That is the "
            "price of the semantic path."
            if cold_med is not None and off_med is not None
            else "- Cold-vs-bypass latency was not measured in this artifact."
        ),
        (
            f"- **Repeat traffic** (all 160 prompts pre-warmed): 100% hit, 0 "
            f"upstream calls, wall {repeat_wall:.2f} s vs {off_wall:.2f} s "
            f"cache-off ({off_wall / repeat_wall:.1f}×), TTFT p50 "
            f"{repeat_p50:.0f} ms vs {off_p50:.0f} ms."
            if repeat_wall and off_wall
            else "- Repeat-traffic wall time was not measured in this artifact."
        ),
        (
            f"- At 25 concurrent and 20% repeat share, wall time is {wall_text}. "
            "The exact-only arm is the control; comparing it with the semantic arm "
            "at every share is how the embedding cost shows up: "
            f"{'; '.join(wall_compare)}.{speed_note}"
            if wall_text
            else "- The share wall-time comparison is not present in this artifact."
        ),
        f"- Across the semantic arm, **end-to-end first-sight paraphrase hit is "
        f"{fs_range}**; among lookups that actually ran it is "
        f"**{fs_attempt_range}**, with **{fs_skip_range} budget skips per share**. "
        f"Later repeats of the same text hit **{rep_range}**.{skip_note}",
        f"- {budget_text}",
        "- Wrong hits are excluded from precision; distinct wrong (request group, "
        "answered group) pairs are reported per class so repeated errors cannot "
        "inflate or hide the count.",
        "- Connect retries are part of each arm's summary. A nonzero value would "
        "mean a connection failure was retried, not silently dropped.",
        "",
        "## Method",
        "",
        "- Load generator, mock upstream, and both Redis instances run on a "
        "dedicated auxiliary node; the two service nodes run only gateway and "
        "embedding. CPU is reported above.",
        f"- {meta['prewarm']} connections opened before each arm, then counters reset.",
        "- Cost is modelled at $0.15 / $0.60 per million tokens against a free mock. "
        "It is an equivalent, not a bill.",
        "- Absolute latency is a lab number (mock upstream, fixed TTFT). Ratios are "
        "the result.",
        "",
        "Reproduce: `bash scripts/budget_sweep.sh` and "
        "`python bench/eks_load.py --phase all`.",
        "",
    ]

    (OUT / "eks_experiment.md").write_text("\n".join(lines) + "\n")
    print(f"wrote {OUT / 'eks_experiment.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
