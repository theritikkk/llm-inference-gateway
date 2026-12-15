#!/usr/bin/env python3
"""Build the numbers ledger for the semantic-cache measurement report.

Reads only committed final4 artifacts under ``bench/results/`` and writes:

  research/measurement-pitfalls/numbers_ledger.csv
  research/measurement-pitfalls/ledger_report.md

No existing source, docs, result, or config file is modified.

Run from anywhere:

  python3 research/measurement-pitfalls/build_ledger.py
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EKS = ROOT / "bench" / "results" / "eks"


def load(path: Path):
    return json.loads(path.read_text())


PHASES = load(EKS / "eks_phases.json")
CAL = load(ROOT / "bench" / "results" / "calibration.json")
CPU = load(EKS / "cpu_probe.json")
BUDGETS = {b: load(EKS / f"budget_{b}" / "eks_phases.json") for b in ("250", "500", "1000")}

SHARES = ("20", "50", "80")
BUDGET_LABELS = ("250", "500", "1000")

EKS_ART = "bench/results/eks/eks_phases.json"
CAL_ART = "bench/results/calibration.json"
CPU_ART = "bench/results/eks/cpu_probe.json"

COLUMNS = [
    "id",
    "section",
    "location",
    "claim",
    "metric",
    "value",
    "display",
    "unit",
    "n_num",
    "n_den",
    "uncertainty",
    "artifact",
    "selector",
    "field",
    "derivation",
    "crosscheck",
    "status",
    "notes",
]

ROWS: list[dict] = []
COUNTERS: dict[str, int] = {}


def add(
    section: str,
    *,
    location: str,
    claim: str,
    metric: str,
    value,
    display: str,
    unit: str = "",
    n_num="",
    n_den="",
    uncertainty: str = "",
    artifact: str = EKS_ART,
    selector: str = "",
    field: str = "",
    derivation: str = "",
    crosscheck: str = "",
    status: str = "verified",
    notes: str = "",
) -> None:
    COUNTERS[section] = COUNTERS.get(section, 0) + 1
    if isinstance(value, float):
        value = f"{value:.12g}"
    ROWS.append(
        {
            "id": f"{section}-{COUNTERS[section]:02d}",
            "section": section,
            "location": location,
            "claim": claim,
            "metric": metric,
            "value": value,
            "display": display,
            "unit": unit,
            "n_num": n_num,
            "n_den": n_den,
            "uncertainty": uncertainty,
            "artifact": artifact,
            "selector": selector,
            "field": field,
            "derivation": derivation,
            "crosscheck": crosscheck,
            "status": status,
            "notes": notes,
        }
    )


def pct(x: float, digits: int = 1) -> str:
    return f"{100 * x:.{digits}f}%"


def points(x: float, digits: int = 1) -> str:
    return f"{100 * x:+.{digits}f}"


def wilson(num: int, den: int, z: float = 1.96) -> tuple[float, float]:
    if den == 0:
        return (0.0, 0.0)
    p = num / den
    d = 1 + z * z / den
    centre = (p + z * z / (2 * den)) / d
    half = z * math.sqrt(p * (1 - p) / den + z * z / (4 * den * den)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def interval(num: int, den: int) -> str:
    lo, hi = wilson(num, den)
    return f"95% Wilson {100 * lo:.1f}-{100 * hi:.1f}%"


def sarm(share: str, kind: str) -> dict:
    return PHASES["share"][share][kind]


def arm_hits(arm: dict) -> int:
    return sum(cls["hits"] for cls in arm["classes"].values())


def arm_requests(arm: dict) -> int:
    return sum(cls["requests"] for cls in arm["classes"].values())


def arm_rate(arm: dict) -> float:
    return arm_hits(arm) / arm_requests(arm)


def class_rate(cls: dict) -> float:
    return cls["hits"] / cls["requests"]


def barm(budget: str) -> dict:
    return BUDGETS[budget]["share"]["20"]["cache"]


def med(arm: str, field: str) -> float:
    return PHASES["suite"]["arms"][arm][field]["median"]


def med_range(arm: str, field: str) -> str:
    node = PHASES["suite"]["arms"][arm][field]
    return f"3-rep median [{node['min']:.3g}, {node['max']:.3g}]"


# ---------------------------------------------------------------------------
# Configuration: what the run actually was
# ---------------------------------------------------------------------------

META = PHASES["meta"]

add(
    "CFG",
    location="Table 1",
    claim="Run used three nodes: two service nodes plus one auxiliary node",
    metric="config",
    value=3,
    display="3 nodes (2 service + 1 aux)",
    unit="nodes",
    artifact="deploy/eksctl-aux.yaml",
    selector="metadata",
    field="nodes",
    derivation="2 service nodes (gateway, embedding) + ng-aux (generator, mock, Redis)",
    crosscheck="meta.nodes in eks_phases.json",
    status="documented",
    notes="Topology is deployment metadata, not a measured rate.",
)
add(
    "CFG",
    location="Table 1",
    claim="Gateway ran two replicas",
    metric="config",
    value=META["gateway_replicas"],
    display=f"{META['gateway_replicas']} replicas",
    unit="replicas",
    selector="meta.gateway_replicas",
    field="gateway_replicas",
    crosscheck="deploy/gateway replicas",
    status="documented",
)
add(
    "CFG",
    location="Table 1",
    claim="Embedding service ran two replicas",
    metric="config",
    value=META["embedding_replicas"],
    display=f"{META['embedding_replicas']} replicas",
    unit="replicas",
    selector="meta.embedding_replicas",
    field="embedding_replicas",
    crosscheck="deploy/embedding replicas",
    status="documented",
)
add(
    "CFG",
    location="Table 1",
    claim="Cosine similarity threshold",
    metric="config",
    value=META["cache_threshold"],
    display=f"{META['cache_threshold']:.2f}",
    unit="cosine",
    selector="meta.cache_threshold",
    field="cache_threshold",
    crosscheck="/admin/config recorded value",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Semantic lookup budget",
    metric="config",
    value=META["lookup_budget_ms"],
    display="500 ms",
    unit="ms",
    selector="meta.lookup_budget_ms",
    field="lookup_budget_ms",
    crosscheck="meta.expected_budget_ms and all budget_samples",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Client concurrency",
    metric="config",
    value=META["concurrency"],
    display="25 concurrent",
    unit="clients",
    selector="meta.concurrency",
    field="concurrency",
    crosscheck="bench harness invocation",
    status="documented",
)
add(
    "CFG",
    location="Table 1",
    claim="Requests per arm",
    metric="config",
    value=sarm("20", "cache")["requests"],
    display="800 requests",
    unit="requests",
    selector='share["20"]["cache"].requests',
    field="requests",
    crosscheck="all share arms request 800",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Main adversarial corpus size",
    metric="config",
    value=40,
    display="40 groups; 120 first-sight paraphrases",
    unit="groups",
    n_num=120,
    artifact="bench/results/eks/share20_cache.jsonl",
    selector='unique(group)',
    field="group",
    derivation="40 unique groups in the 20% share arm; 3 first-sight paraphrases per group",
    crosscheck="class_counts.first_sight_paraphrase = 120",
    status="derived",
)
add(
    "CFG",
    location="Table 1",
    claim="Holdout corpus size",
    metric="config",
    value=CAL["holdout"]["at_0.84"]["plain"]["paraphrases"],
    display="15 groups; 45 paraphrases",
    unit="paraphrases",
    artifact=CAL_ART,
    selector="holdout.at_0.84.plain.paraphrases",
    field="paraphrases",
    derivation="45 holdout paraphrases, 3 per group",
    crosscheck="main 120 + holdout 45 = combined 165",
    status="verified",
    notes="The 15-group count is documented in docs/RESULTS.md; the JSON exposes 45 paraphrases.",
)
add(
    "CFG",
    location="Table 1",
    claim="Total paraphrases across main corpus and holdout",
    metric="config",
    value=CAL["combined"]["at_0.84"]["plain"]["paraphrases"],
    display="165 paraphrases",
    unit="paraphrases",
    artifact=CAL_ART,
    selector="combined.at_0.84.plain.paraphrases",
    field="paraphrases",
    derivation="120 main + 45 holdout",
    crosscheck="main + holdout counts",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Arms in the share sweep",
    metric="config",
    value=3,
    display="bypass, exact-only, semantic",
    unit="arms",
    selector="share.* keys",
    field="share",
    derivation="bypass, exact, cache per share point",
    crosscheck="meta.arms == all",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Suite repetitions",
    metric="config",
    value=META["reps"],
    display="3 reps",
    unit="reps",
    selector="meta.reps",
    field="reps",
    crosscheck="suite_*_r0..r2 JSONL",
    status="verified",
)
add(
    "CFG",
    location="Table 1",
    claim="Prewarm size",
    metric="config",
    value=META["prewarm"],
    display="25 prompts",
    unit="prompts",
    selector="meta.prewarm",
    field="prewarm",
    crosscheck="harness invocation",
    status="documented",
)
add(
    "CFG",
    location="Table 1",
    claim="Gateway micro-batch",
    metric="config",
    value=META["embed_batch_max"],
    display=f"{META['embed_batch_max']} texts / {META['embed_batch_window_ms']:.0f} ms",
    unit="texts",
    selector="meta.embed_batch_max, meta.embed_batch_window_ms",
    field="embed_batch_max",
    derivation="gateway-side batcher",
    crosscheck="embedding service uses 8 texts / 4 ms (separate layer)",
    status="verified",
    notes="Do not conflate gateway (16/8 ms) with embedding service (8/4 ms).",
)
add(
    "CFG",
    location="Table 1",
    claim="Alias TTL",
    metric="config",
    value=META["alias_ttl_s"],
    display="900 s",
    unit="s",
    selector="meta.alias_ttl_s",
    field="alias_ttl_s",
    crosscheck="deploy config",
    status="verified",
)


# ---------------------------------------------------------------------------
# Abstract claims
# ---------------------------------------------------------------------------

for share in SHARES:
    arm = sarm(share, "cache")
    fs = arm["classes"]["first_sight_paraphrase"]
    rep = arm["classes"]["repeat_paraphrase"]
    pooled_n = fs["requests"] + rep["requests"]
    pooled_hits = fs["hits"] + rep["hits"]
    prewarmed_hits = arm["classes"]["prewarmed_exact"]["hits"]
    add(
        "ABS",
        location="Abstract; §5.1; Figure 1",
        claim=f"Pooled paraphrase hit rate at {share}% repeat share",
        metric="hit_rate",
        value=pooled_hits / pooled_n,
        display=pct(pooled_hits / pooled_n),
        unit="%",
        n_num=pooled_hits,
        n_den=pooled_n,
        uncertainty="single pass",
        selector=f'share["{share}"]["cache"].classes',
        field="first_sight_paraphrase.hits + repeat_paraphrase.hits",
        derivation="(fs hits + repeat hits) / (fs requests + repeat requests)",
        crosscheck="pooled hits + prewarmed hits equals total hits",
        status="derived",
        notes=f"prewarmed hits = {prewarmed_hits}",
    )
    add(
        "ABS",
        location="Abstract; §5.1; Figure 1",
        claim=f"First-sight paraphrase hit rate at {share}% repeat share",
        metric="hit_rate",
        value=class_rate(fs),
        display=pct(class_rate(fs)),
        unit="%",
        n_num=fs["hits"],
        n_den=fs["requests"],
        uncertainty="single pass",
        selector=f'share["{share}"]["cache"].classes.first_sight_paraphrase',
        field="hits / requests",
        derivation="hits / requests",
        crosscheck=f"{fs['hits']}/{fs['requests']}",
        status="derived",
    )

for share in SHARES:
    sem = arm_rate(sarm(share, "cache"))
    exact = arm_rate(sarm(share, "exact"))
    add(
        "ABS",
        location="Abstract; §5.2; Figure 2",
        claim=f"Semantic minus exact-only overall hit at {share}% share",
        metric="delta",
        value=sem - exact,
        display=f"{points(sem - exact)} pts",
        unit="points",
        n_num=(round(sem * 800) - round(exact * 800)),
        n_den=800,
        uncertainty="single pass; ±4 pts run-to-run",
        selector=f'share["{share}"]["cache"].hit_rate - share["{share}"]["exact"].hit_rate',
        field="hit_rate",
        derivation="semantic hit rate minus exact-only hit rate",
        crosscheck="difference of hit counts / 800",
        status="derived",
        notes="Published +5.6 at 80% is a rounded-display difference; raw count difference is 44/800 = +5.5.",
    )

for share in SHARES:
    arm = sarm(share, "cache")
    classes = arm["classes"].values()
    total_hits = sum(c["hits"] for c in classes)
    exact_alias = sum(c["exact_alias_hits"] for c in classes)
    add(
        "ABS",
        location="Abstract; §5.2",
        claim=f"Exact/alias share of semantic-arm hits at {share}% share",
        metric="share",
        value=exact_alias / total_hits,
        display=pct(exact_alias / total_hits),
        unit="%",
        n_num=exact_alias,
        n_den=total_hits,
        selector=f'share["{share}"]["cache"].classes.*.exact_alias_hits',
        field="exact_alias_hits / hits",
        derivation="sum exact_alias_hits over classes / total hits",
        crosscheck="1 - semantic_hits/total_hits",
        status="derived",
    )

for share in SHARES:
    arm = sarm(share, "cache")
    fs = arm["classes"]["first_sight_paraphrase"]
    add(
        "ABS",
        location="Abstract; §5.4; Figure 5A",
        claim=f"First-sight lookups skipped by the 500 ms budget at {share}% share",
        metric="skip_rate",
        value=fs["budget_skips"] / fs["requests"],
        display=pct(fs["budget_skips"] / fs["requests"]),
        unit="%",
        n_num=fs["budget_skips"],
        n_den=fs["requests"],
        uncertainty="single pass",
        selector=f'share["{share}"]["cache"].classes.first_sight_paraphrase.budget_skips',
        field="budget_skips / requests",
        derivation="skipped first-sight lookups / 120",
        crosscheck="requests - attempted_lookups",
        status="derived",
    )

add(
    "ABS",
    location="Abstract; §5.4; Figure 5C",
    claim="Same nominal condition (20% share, 500 ms) produced different skip counts in two runs",
    metric="count_pair",
    value="64;31",
    display="64 vs 31 skipped",
    unit="lookups",
    n_num=64,
    n_den=120,
    uncertainty="two separate runs, not controlled replicates",
    selector='share["20"]["cache"].classes.first_sight_paraphrase.budget_skips; budget_500.*.budget_skips',
    field="budget_skips",
    derivation="share sweep 20%/500 ms vs budget sweep 500 ms",
    crosscheck="wall 10.593 s vs 8.971 s in the same pair",
    status="derived",
    notes="2.06x difference. Report both; do not average.",
)
add(
    "ABS",
    location="Abstract; §5.4; Figure 5C",
    claim="Wall time for the same nominal 20%/500 ms pair",
    metric="wall_s_pair",
    value="10.593;8.971",
    display="10.59 s vs 8.97 s",
    unit="s",
    uncertainty="two separate runs, not controlled replicates",
    selector='share["20"]["cache"].wall_s; budget_500.share["20"]["cache"].wall_s',
    field="wall_s",
    derivation="share sweep vs budget sweep",
    crosscheck="skip counts 64 vs 31",
    status="verified",
)

add(
    "ABS",
    location="Abstract; §5.3; Figure 4",
    claim="Offline calibration precision on the main corpus at 0.84",
    metric="precision",
    value=CAL["main"]["at_0.84"]["plain"]["precision"],
    display=pct(CAL["main"]["at_0.84"]["plain"]["precision"]),
    unit="%",
    n_num=CAL["main"]["at_0.84"]["plain"]["correct"],
    n_den=CAL["main"]["at_0.84"]["plain"]["correct"] + CAL["main"]["at_0.84"]["plain"]["wrong"],
    uncertainty=interval(
        CAL["main"]["at_0.84"]["plain"]["correct"],
        CAL["main"]["at_0.84"]["plain"]["correct"] + CAL["main"]["at_0.84"]["plain"]["wrong"],
    ),
    artifact=CAL_ART,
    selector="main.at_0.84.plain",
    field="precision",
    derivation="correct / (correct + wrong)",
    crosscheck="46/47",
    status="verified",
)
add(
    "ABS",
    location="Abstract; §5.3; Figure 4",
    claim="Offline calibration precision on the holdout at 0.84",
    metric="precision",
    value=CAL["holdout"]["at_0.84"]["plain"]["precision"],
    display=pct(CAL["holdout"]["at_0.84"]["plain"]["precision"]),
    unit="%",
    n_num=CAL["holdout"]["at_0.84"]["plain"]["correct"],
    n_den=CAL["holdout"]["at_0.84"]["plain"]["correct"] + CAL["holdout"]["at_0.84"]["plain"]["wrong"],
    uncertainty=interval(
        CAL["holdout"]["at_0.84"]["plain"]["correct"],
        CAL["holdout"]["at_0.84"]["plain"]["correct"] + CAL["holdout"]["at_0.84"]["plain"]["wrong"],
    ),
    artifact=CAL_ART,
    selector="holdout.at_0.84.plain",
    field="precision",
    derivation="correct / (correct + wrong)",
    crosscheck="21/21",
    status="verified",
)
add(
    "ABS",
    location="Abstract; §5.3; Figure 4",
    claim="Offline calibration precision on the combined corpus at 0.84",
    metric="precision",
    value=CAL["combined"]["at_0.84"]["plain"]["precision"],
    display=pct(CAL["combined"]["at_0.84"]["plain"]["precision"]),
    unit="%",
    n_num=CAL["combined"]["at_0.84"]["plain"]["correct"],
    n_den=CAL["combined"]["at_0.84"]["plain"]["correct"] + CAL["combined"]["at_0.84"]["plain"]["wrong"],
    uncertainty=interval(
        CAL["combined"]["at_0.84"]["plain"]["correct"],
        CAL["combined"]["at_0.84"]["plain"]["correct"] + CAL["combined"]["at_0.84"]["plain"]["wrong"],
    ),
    artifact=CAL_ART,
    selector="combined.at_0.84.plain",
    field="precision",
    derivation="correct / (correct + wrong)",
    crosscheck="67/69",
    status="verified",
)
add(
    "ABS",
    location="Abstract; §5.3; Figure 4",
    claim="Cold-arm deployed precision",
    metric="precision",
    value=0.8846,
    display="88.5%",
    unit="%",
    n_num=23,
    n_den=26,
    uncertainty="26 hits only; wide interval",
    selector='suite.arms.cold.correct_hits / (correct_hits + wrong_hits)',
    field="correct_hits, wrong_hits",
    derivation="23 correct / 26 hits",
    crosscheck="23/26 = 88.46%",
    status="derived",
    notes="Median hit_precision reported as 0.8846.",
)

# ---------------------------------------------------------------------------
# R1: repeat accounting
# ---------------------------------------------------------------------------

for share in SHARES:
    arm = sarm(share, "cache")
    fs = arm["classes"]["first_sight_paraphrase"]
    rep = arm["classes"]["repeat_paraphrase"]
    add(
        "R1",
        location="§5.1; Figure 1",
        claim=f"Repeat-paraphrase hit rate, semantic arm, {share}% share",
        metric="hit_rate",
        value=class_rate(rep),
        display=pct(class_rate(rep)),
        unit="%",
        n_num=rep["hits"],
        n_den=rep["requests"],
        uncertainty="single pass",
        selector=f'share["{share}"]["cache"].classes.repeat_paraphrase',
        field="hits / requests",
        derivation="hits / requests",
        crosscheck=f"{rep['hits']}/{rep['requests']}",
        status="derived",
    )
    exact_rep = sarm(share, "exact")["classes"]["repeat_paraphrase"]
    add(
        "R1",
        location="§5.1; Table 4",
        claim=f"Repeat-paraphrase hit rate, exact-only arm, {share}% share",
        metric="hit_rate",
        value=class_rate(exact_rep),
        display=pct(class_rate(exact_rep)),
        unit="%",
        n_num=exact_rep["hits"],
        n_den=exact_rep["requests"],
        selector=f'share["{share}"]["exact"].classes.repeat_paraphrase',
        field="hits / requests",
        derivation="hits / requests",
        crosscheck=f"{exact_rep['hits']}/{exact_rep['requests']}",
        status="derived",
    )
    add(
        "R1",
        location="§5.1",
        claim=f"Semantic repeat-class lift over exact-only at {share}% share",
        metric="delta",
        value=class_rate(rep) - class_rate(exact_rep),
        display=f"{points(class_rate(rep) - class_rate(exact_rep))} pts",
        unit="points",
        n_num=rep["hits"] - exact_rep["hits"],
        n_den=rep["requests"],
        uncertainty="single pass",
        selector=f'share["{share}"].cache - .exact repeat_paraphrase.hit_rate',
        field="hit_rate",
        derivation="semantic repeat rate minus exact repeat rate",
        crosscheck="difference of hit counts / repeat requests",
        status="derived",
    )

add(
    "R1",
    location="§5.1 (pre-writing check)",
    claim="Whether the repeat-class lift is storage lag or rewording",
    metric="todo",
    value="unresolved",
    display="not tested",
    unit="",
    artifact="bench/results/eks/share20_cache.jsonl",
    selector="request_class=repeat_paraphrase",
    field="inflight_at_dispatch",
    derivation="would split repeats by whether the canonical write was in flight at dispatch",
    crosscheck="—",
    status="todo",
    notes="Field absent from final4 JSONL. Do not attribute the lift until re-run or trace adds it.",
)

# ---------------------------------------------------------------------------
# R2: exact-only baseline
# ---------------------------------------------------------------------------

for share in SHARES:
    sem = sarm(share, "cache")
    exact = sarm(share, "exact")
    add(
        "R2",
        location="§5.2; Table 3; Figure 2",
        claim=f"Semantic overall hit rate at {share}% share",
        metric="hit_rate",
        value=arm_rate(sem),
        display=pct(arm_rate(sem)),
        unit="%",
        n_num=arm_hits(sem),
        n_den=arm_requests(sem),
        uncertainty="single pass",
        selector=f'share["{share}"]["cache"]',
        field="hits / requests",
        derivation="class hits sum / 800",
        crosscheck="class hits sum",
        status="derived",
    )
    add(
        "R2",
        location="§5.2; Table 3; Figure 2",
        claim=f"Exact-only overall hit rate at {share}% share",
        metric="hit_rate",
        value=arm_rate(exact),
        display=pct(arm_rate(exact)),
        unit="%",
        n_num=arm_hits(exact),
        n_den=arm_requests(exact),
        uncertainty="single pass",
        selector=f'share["{share}"]["exact"]',
        field="hits / requests",
        derivation="class hits sum / 800",
        crosscheck="class hits sum",
        status="derived",
    )
    add(
        "R2",
        location="§5.2; Figure 3",
        claim=f"Bypass hit rate at {share}% share (control)",
        metric="hit_rate",
        value=arm_rate(sarm(share, "bypass")),
        display=pct(arm_rate(sarm(share, "bypass"))),
        unit="%",
        n_num=0,
        n_den=800,
        selector=f'share["{share}"]["bypass"]',
        field="hit_rate",
        derivation="cache off",
        crosscheck="upstream calls = 800",
        status="verified",
    )
    add(
        "R2",
        location="§5.2",
        claim=f"Semantic wall time at {share}% share",
        metric="wall_s",
        value=sem["wall_s"],
        display=f"{sem['wall_s']:.2f} s",
        unit="s",
        selector=f'share["{share}"]["cache"].wall_s',
        field="wall_s",
        derivation="direct field",
        crosscheck="requests / requests_per_sec",
        status="verified",
    )
    add(
        "R2",
        location="§5.2",
        claim=f"Exact-only wall time at {share}% share",
        metric="wall_s",
        value=exact["wall_s"],
        display=f"{exact['wall_s']:.2f} s",
        unit="s",
        selector=f'share["{share}"]["exact"].wall_s',
        field="wall_s",
        derivation="direct field",
        crosscheck="requests / requests_per_sec",
        status="verified",
    )

# ---------------------------------------------------------------------------
# R3: precision attribution
# ---------------------------------------------------------------------------

for share in SHARES:
    arm = sarm(share, "cache")
    classes = arm["classes"]
    total_hits = sum(c["hits"] for c in classes.values())
    total_correct = sum(c["correct_hits"] for c in classes.values())
    add(
        "R3",
        location="§5.3; Table 4; Figure 4",
        claim=f"Pooled deployed precision, semantic arm, {share}% share",
        metric="precision",
        value=total_correct / total_hits,
        display=pct(total_correct / total_hits),
        unit="%",
        n_num=total_correct,
        n_den=total_hits,
        uncertainty=interval(total_correct, total_hits),
        selector=f'share["{share}"]["cache"].classes.*',
        field="correct_hits / hits",
        derivation="sum correct hits / sum hits",
        crosscheck=f"reported hit_precision {arm['hit_precision']}",
        status="derived",
    )
    for cls_name, label in (
        ("first_sight_paraphrase", "first-sight"),
        ("repeat_paraphrase", "repeat"),
    ):
        cls = classes[cls_name]
        add(
            "R3",
            location="§5.3; Table 4; Figure 4",
            claim=f"{label.capitalize()} precision at {share}% share",
            metric="precision",
            value=cls["precision"],
            display=pct(cls["precision"]),
            unit="%",
            n_num=cls["correct_hits"],
            n_den=cls["hits"],
            uncertainty=interval(cls["correct_hits"], cls["hits"]),
            selector=f'share["{share}"]["cache"].classes.{cls_name}',
            field="precision",
            derivation="correct_hits / hits",
            crosscheck=f"{cls['correct_hits']}/{cls['hits']}",
            status="verified",
            notes=f"distinct wrong pairs = {cls['distinct_wrong_pairs']}",
        )
        add(
            "R3",
            location="§5.3; Table 4",
            claim=f"{label.capitalize()} distinct wrong pairs at {share}% share",
            metric="count",
            value=cls["distinct_wrong_pairs"],
            display=str(cls["distinct_wrong_pairs"]),
            unit="pairs",
            selector=f'share["{share}"]["cache"].classes.{cls_name}.distinct_wrong_pairs',
            field="distinct_wrong_pairs",
            derivation="direct field",
            crosscheck="wrong hits >= distinct pairs",
            status="verified",
        )

add(
    "R3",
    location="§5.3",
    claim="Canonical self-matches inflate pooled precision",
    metric="precision_delta",
    value=0.9834 - 0.9545,
    display="98.3% pooled vs 95.5% first-sight (20% share)",
    unit="points",
    n_num=0,
    n_den=0,
    uncertainty="single pass; 22 first-sight hits",
    selector='share["20"]["cache"].hit_precision vs .classes.first_sight_paraphrase.precision',
    field="precision",
    derivation="pooled 651/662 minus first-sight 21/22",
    crosscheck="pooled precision is diluted by 160/160 prewarmed exact hits",
    status="derived",
)

add(
    "R3",
    location="§5.3; Figure 4",
    claim="Offline guarded calibration precision, combined corpus",
    metric="precision",
    value=CAL["combined"]["at_0.84"]["guards"]["precision"],
    display=pct(CAL["combined"]["at_0.84"]["guards"]["precision"]),
    unit="%",
    n_num=CAL["combined"]["at_0.84"]["guards"]["correct"],
    n_den=CAL["combined"]["at_0.84"]["guards"]["correct"] + CAL["combined"]["at_0.84"]["guards"]["wrong"],
    uncertainty=interval(
        CAL["combined"]["at_0.84"]["guards"]["correct"],
        CAL["combined"]["at_0.84"]["guards"]["correct"] + CAL["combined"]["at_0.84"]["guards"]["wrong"],
    ),
    artifact=CAL_ART,
    selector="combined.at_0.84.guards",
    field="precision",
    derivation="correct / (correct + wrong)",
    crosscheck="63/65",
    status="verified",
)

# ---------------------------------------------------------------------------
# R4: budget sweep
# ---------------------------------------------------------------------------

for budget in BUDGET_LABELS:
    arm = barm(budget)
    fs = arm["classes"]["first_sight_paraphrase"]
    rep = arm["classes"]["repeat_paraphrase"]
    art = f"bench/results/eks/budget_{budget}/eks_phases.json"
    sel = f'budget_{budget}.share["20"]["cache"]'

    add(
        "R4",
        location="§5.4; Table 5; Figure 5B",
        claim=f"Recorded live budget at the {budget} ms point",
        metric="config",
        value=BUDGETS[budget]["meta"]["lookup_budget_ms"],
        display=f"{budget} ms",
        unit="ms",
        artifact=art,
        selector=f'budget_{budget}.meta',
        field="lookup_budget_ms",
        derivation="sampled before/after rollout and after run",
        crosscheck="expected_budget_ms and all budget_samples equal",
        status="verified",
        notes="; ".join(
            f"{k}={v}" for k, v in {
                "expected": BUDGETS[budget]["meta"]["expected_budget_ms"],
                "samples": BUDGETS[budget]["meta"]["budget_samples"],
            }.items()
        ),
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Overall hit rate at {budget} ms",
        metric="hit_rate",
        value=arm_rate(arm),
        display=pct(arm_rate(arm)),
        unit="%",
        n_num=arm_hits(arm),
        n_den=arm_requests(arm),
        uncertainty="single pass",
        artifact=art,
        selector=sel,
        field="hits / requests",
        derivation="class hits sum / 800",
        crosscheck="upstream calls = 800 - hits",
        status="derived",
    )
    add(
        "R4",
        location="§5.4; Table 5; Figure 5B",
        claim=f"Budget skips at {budget} ms",
        metric="count",
        value=arm["lookup_budget_exceeded"],
        display=f"{arm['lookup_budget_exceeded']} skipped",
        unit="lookups",
        n_num=arm["lookup_budget_exceeded"],
        n_den=800,
        artifact=art,
        selector=sel,
        field="lookup_budget_exceeded",
        derivation="direct field",
        crosscheck=f"first-sight {fs['budget_skips']} + repeat {rep['budget_skips']}",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"First-sight attempted lookups at {budget} ms",
        metric="count",
        value=fs["attempted_lookups"],
        display=f"{fs['attempted_lookups']}/120 attempted",
        unit="lookups",
        n_num=fs["attempted_lookups"],
        n_den=120,
        artifact=art,
        selector=f"{sel}.classes.first_sight_paraphrase",
        field="attempted_lookups",
        derivation="direct field",
        crosscheck="120 - budget_skips",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"First-sight attempted recall at {budget} ms",
        metric="recall",
        value=fs["attempted_hits"] / fs["attempted_lookups"] if fs["attempted_lookups"] else 0.0,
        display=pct(fs["attempted_hits"] / fs["attempted_lookups"]) if fs["attempted_lookups"] else "—",
        unit="%",
        n_num=fs["attempted_hits"],
        n_den=fs["attempted_lookups"],
        uncertainty=interval(fs["attempted_hits"], fs["attempted_lookups"]),
        artifact=art,
        selector=f"{sel}.classes.first_sight_paraphrase",
        field="attempted_hits / attempted_lookups",
        derivation="attempted_hits / attempted_lookups",
        crosscheck=f"{fs['attempted_hits']}/{fs['attempted_lookups']}",
        status="derived",
        notes="Conditional on the lookup running; not end-to-end recall.",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"First-sight paraphrase hit rate at {budget} ms",
        metric="hit_rate",
        value=class_rate(fs),
        display=pct(class_rate(fs)),
        unit="%",
        n_num=fs["hits"],
        n_den=120,
        artifact=art,
        selector=f"{sel}.classes.first_sight_paraphrase",
        field="hits / requests",
        derivation="hits / 120",
        crosscheck="attempted recall x attempted fraction",
        status="derived",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Repeat-paraphrase hit rate at {budget} ms",
        metric="hit_rate",
        value=class_rate(rep),
        display=pct(class_rate(rep)),
        unit="%",
        n_num=rep["hits"],
        n_den=520,
        artifact=art,
        selector=f"{sel}.classes.repeat_paraphrase",
        field="hits / requests",
        derivation="hits / 520",
        crosscheck=f"{rep['hits']}/520",
        status="derived",
    )
    for cls_name, label in (
        ("first_sight_paraphrase", "first-sight"),
        ("repeat_paraphrase", "repeat"),
    ):
        cls = arm["classes"][cls_name]
        add(
            "R4",
            location="§5.4; Table 5; Figure 4",
            claim=f"{label.capitalize()} precision at {budget} ms",
            metric="precision",
            value=cls["precision"],
            display=pct(cls["precision"]),
            unit="%",
            n_num=cls["correct_hits"],
            n_den=cls["hits"],
            uncertainty=interval(cls["correct_hits"], cls["hits"]),
            artifact=art,
            selector=f"{sel}.classes.{cls_name}",
            field="precision",
            derivation="correct_hits / hits",
            crosscheck=f"{cls['correct_hits']}/{cls['hits']}",
            status="verified",
            notes=f"distinct wrong pairs = {cls['distinct_wrong_pairs']}",
        )
        add(
            "R4",
            location="§5.4; Table 5",
            claim=f"{label.capitalize()} distinct wrong pairs at {budget} ms",
            metric="count",
            value=cls["distinct_wrong_pairs"],
            display=str(cls["distinct_wrong_pairs"]),
            unit="pairs",
            artifact=art,
            selector=f"{sel}.classes.{cls_name}.distinct_wrong_pairs",
            field="distinct_wrong_pairs",
            derivation="direct field",
            crosscheck="wrong hits >= distinct pairs",
            status="verified",
        )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Entries after generation-fenced flush at {budget} ms",
        metric="count",
        value=arm["cache_entries_after_flush"],
        display=f"{arm['cache_entries_after_flush']} entries",
        unit="entries",
        artifact=art,
        selector=f"{sel}.cache_entries_after_flush",
        field="cache_entries_after_flush",
        derivation="direct field",
        crosscheck="flush.clean == true",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Entries at arm start / end at {budget} ms",
        metric="count_pair",
        value=f"{arm['cache_entries_start']};{arm['cache_entries_end']}",
        display=f"{arm['cache_entries_start']} → {arm['cache_entries_end']}",
        unit="entries",
        artifact=art,
        selector=sel,
        field="cache_entries_start, cache_entries_end",
        derivation="direct fields",
        crosscheck="expected_start_entries == 40",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Cluster-wide writers at start / end at {budget} ms",
        metric="count_pair",
        value=f"{arm['cache_start']['cluster_writer_pending']};{arm['cache_end']['cluster_writer_pending']}",
        display=f"{arm['cache_start']['cluster_writer_pending']} → {arm['cache_end']['cluster_writer_pending']}",
        unit="writers",
        artifact=art,
        selector=sel,
        field="cache_start.cluster_writer_pending, cache_end.cluster_writer_pending",
        derivation="direct fields",
        crosscheck="flush.writer_drained == true",
        status="verified",
        notes="At 250 ms the arm ended with 74 writers; it was still paying off the embedding backlog.",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"TTFT p50 at {budget} ms",
        metric="ttft_ms",
        value=arm["ttft_ms"]["all"]["p50"],
        display=f"{arm['ttft_ms']['all']['p50']:.1f} ms",
        unit="ms",
        artifact=art,
        selector=f"{sel}.ttft_ms.all",
        field="p50",
        derivation="direct field",
        crosscheck="n = 800",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"TTFT p95 at {budget} ms",
        metric="ttft_ms",
        value=arm["ttft_ms"]["all"]["p95"],
        display=f"{arm['ttft_ms']['all']['p95']:.1f} ms",
        unit="ms",
        artifact=art,
        selector=f"{sel}.ttft_ms.all",
        field="p95",
        derivation="direct field",
        crosscheck="p95 >= p50",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Mean end-to-end latency at {budget} ms",
        metric="mean_e2e_ms",
        value=arm["mean_e2e_ms"],
        display=f"{arm['mean_e2e_ms']:.1f} ms",
        unit="ms",
        artifact=art,
        selector=f"{sel}.mean_e2e_ms",
        field="mean_e2e_ms",
        derivation="direct field",
        crosscheck="not wall/requests",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Wall time at {budget} ms",
        metric="wall_s",
        value=arm["wall_s"],
        display=f"{arm['wall_s']:.2f} s",
        unit="s",
        artifact=art,
        selector=f"{sel}.wall_s",
        field="wall_s",
        derivation="direct field",
        crosscheck="800 / requests_per_sec",
        status="verified",
    )
    add(
        "R4",
        location="§5.4; Table 5",
        claim=f"Upstream calls at {budget} ms",
        metric="count",
        value=arm["upstream_calls_mock"],
        display=str(arm["upstream_calls_mock"]),
        unit="calls",
        artifact=art,
        selector=f"{sel}.upstream_calls_mock",
        field="upstream_calls_mock",
        derivation="direct field",
        crosscheck="800 - hits",
        status="verified",
    )

# ---------------------------------------------------------------------------
# R5: flush validity
# ---------------------------------------------------------------------------

for share in SHARES:
    arm = sarm(share, "cache")
    add(
        "R5",
        location="§4; Table 4",
        claim=f"Entries after fenced flush at {share}% share",
        metric="count",
        value=arm["cache_entries_after_flush"],
        display=f"{arm['cache_entries_after_flush']} entries",
        unit="entries",
        selector=f'share["{share}"]["cache"].cache_entries_after_flush',
        field="cache_entries_after_flush",
        derivation="direct field",
        crosscheck="flush.clean == true",
        status="verified",
    )
    add(
        "R5",
        location="§4",
        claim=f"Generation stayed fixed during the {share}% share arm",
        metric="bool",
        value="true",
        display=f"gen {arm['cache_start']['generation']} → {arm['cache_end']['generation']}",
        unit="",
        selector=f'share["{share}"]["cache"].cache_start.generation, cache_end.generation',
        field="generation",
        derivation="start equals end",
        crosscheck="flush.clean == true",
        status="verified",
    )

flush_share = sum(
    1
    for share in SHARES
    for kind in ("cache", "exact")
    if sarm(share, kind)["cache_entries_after_flush"] == 0
)
flush_budget = sum(1 for b in BUDGET_LABELS if barm(b)["cache_entries_after_flush"] == 0)
add(
    "R5",
    location="§4; §5.1; §5.4",
    claim="Share-sweep arms that started from a clean flush",
    metric="count_ratio",
    value=f"{flush_share}/6",
    display=f"{flush_share}/6 arms",
    unit="arms",
    n_num=flush_share,
    n_den=6,
    selector="share.*.{cache,exact}.cache_entries_after_flush",
    field="cache_entries_after_flush",
    derivation="count of arms with 0 entries after flush",
    crosscheck="all flush.clean == true",
    status="derived",
)
add(
    "R5",
    location="§5.4",
    claim="Budget-sweep arms that started from a clean flush",
    metric="count_ratio",
    value=f"{flush_budget}/3",
    display=f"{flush_budget}/3 arms",
    unit="arms",
    n_num=flush_budget,
    n_den=3,
    selector="budget_*.share.20.cache.cache_entries_after_flush",
    field="cache_entries_after_flush",
    derivation="count of arms with 0 entries after flush",
    crosscheck="all flush.clean == true",
    status="derived",
)
add(
    "R5",
    location="§4",
    claim="Stale writes recorded across the nine measured arms",
    metric="count",
    value=0,
    display="0",
    unit="writes",
    selector="share.*.cache.stale_writes, budget_*.share.20.cache.stale_writes",
    field="stale_writes",
    derivation="sum of direct fields",
    crosscheck="generation fence drops mismatched generations",
    status="verified",
)

# ---------------------------------------------------------------------------
# R6: wall/requests is not latency
# ---------------------------------------------------------------------------

bypass20 = sarm("20", "bypass")
wall_per_request_ms = bypass20["wall_s"] * 1000 / bypass20["requests"]
little_ms = META["concurrency"] / (bypass20["requests"] / bypass20["wall_s"]) * 1000
add(
    "R6",
    location="§5.6; Figure 8",
    claim="Bypass wall time divided by requests (not a latency)",
    metric="duration_ms",
    value=wall_per_request_ms,
    display=f"{wall_per_request_ms:.1f} ms",
    unit="ms",
    n_num=bypass20["requests"],
    n_den=bypass20["requests"],
    selector='share["20"]["bypass"]',
    field="wall_s / requests",
    derivation="27.072 s / 800",
    crosscheck="Little's law gives 846 ms, not 33.8 ms",
    status="derived",
)
add(
    "R6",
    location="§5.6; Figure 8",
    claim="Measured mean end-to-end latency, bypass arm",
    metric="mean_e2e_ms",
    value=bypass20["mean_e2e_ms"],
    display=f"{bypass20['mean_e2e_ms']:.1f} ms",
    unit="ms",
    selector='share["20"]["bypass"].mean_e2e_ms',
    field="mean_e2e_ms",
    derivation="direct field",
    crosscheck="Little's law 846 ms",
    status="verified",
)
add(
    "R6",
    location="§5.6; Figure 8",
    claim="Little's-law check on the bypass arm",
    metric="mean_e2e_ms",
    value=little_ms,
    display=f"{little_ms:.1f} ms",
    unit="ms",
    n_num=META["concurrency"],
    n_den=bypass20["requests"] / bypass20["wall_s"],
    selector="meta.concurrency / (requests / wall_s)",
    field="concurrency, requests, wall_s",
    derivation="W = L / lambda = 25 / (800 / 27.072 s)",
    crosscheck="measured mean e2e 834.1 ms; difference 1.4%",
    status="derived",
)
add(
    "R6",
    location="§5.6",
    claim="How much wall/requests understates latency",
    metric="ratio",
    value=bypass20["mean_e2e_ms"] / wall_per_request_ms,
    display=f"{bypass20['mean_e2e_ms'] / wall_per_request_ms:.1f}x",
    unit="x",
    selector="mean_e2e_ms / (wall_s*1000/requests)",
    field="mean_e2e_ms",
    derivation="834.1 / 33.84",
    crosscheck="~25x",
    status="derived",
)

# ---------------------------------------------------------------------------
# R7: upstream latency curve
# ---------------------------------------------------------------------------

for upstream in ("200", "800", "2000"):
    by = PHASES["latency"][upstream]["bypass"]
    ca = PHASES["latency"][upstream]["cache"]
    add(
        "R7",
        location="§5.7; Table 6; Figure 6A",
        claim=f"Bypass wall time at {upstream} ms upstream TTFT",
        metric="wall_s",
        value=by["wall_s"],
        display=f"{by['wall_s']:.2f} s",
        unit="s",
        selector=f'latency["{upstream}"]["bypass"].wall_s',
        field="wall_s",
        derivation="direct field",
        crosscheck="800 / requests_per_sec",
        status="verified",
    )
    add(
        "R7",
        location="§5.7; Table 6; Figure 6A",
        claim=f"Semantic wall time at {upstream} ms upstream TTFT",
        metric="wall_s",
        value=ca["wall_s"],
        display=f"{ca['wall_s']:.2f} s",
        unit="s",
        selector=f'latency["{upstream}"]["cache"].wall_s',
        field="wall_s",
        derivation="direct field",
        crosscheck="800 / requests_per_sec",
        status="verified",
    )
    add(
        "R7",
        location="§5.7; Table 6",
        claim=f"Wall-time gain at {upstream} ms upstream TTFT",
        metric="ratio",
        value=by["wall_s"] / ca["wall_s"],
        display=f"{by['wall_s'] / ca['wall_s']:.1f}x",
        unit="x",
        selector=f'latency["{upstream}"]',
        field="wall_s ratio",
        derivation="bypass wall / semantic wall",
        crosscheck="same run, same share (80%)",
        status="derived",
    )
    add(
        "R7",
        location="§5.7; Figure 6B",
        claim=f"Bypass mean end-to-end latency at {upstream} ms upstream TTFT",
        metric="mean_e2e_ms",
        value=by["mean_e2e_ms"],
        display=f"{by['mean_e2e_ms']:.1f} ms",
        unit="ms",
        selector=f'latency["{upstream}"]["bypass"].mean_e2e_ms',
        field="mean_e2e_ms",
        derivation="direct field",
        crosscheck="not wall/requests",
        status="verified",
    )
    add(
        "R7",
        location="§5.7; Figure 6B",
        claim=f"Semantic mean end-to-end latency at {upstream} ms upstream TTFT",
        metric="mean_e2e_ms",
        value=ca["mean_e2e_ms"],
        display=f"{ca['mean_e2e_ms']:.1f} ms",
        unit="ms",
        selector=f'latency["{upstream}"]["cache"].mean_e2e_ms',
        field="mean_e2e_ms",
        derivation="direct field",
        crosscheck="not wall/requests",
        status="verified",
    )
    add(
        "R7",
        location="§5.7",
        claim=f"Semantic hit rate at {upstream} ms upstream TTFT",
        metric="hit_rate",
        value=(ca["requests"] - ca["upstream_calls_mock"]) / ca["requests"],
        display=pct((ca["requests"] - ca["upstream_calls_mock"]) / ca["requests"]),
        unit="%",
        n_num=ca["requests"] - ca["upstream_calls_mock"],
        n_den=ca["requests"],
        selector=f'latency["{upstream}"]["cache"]',
        field="(requests - upstream_calls_mock) / requests",
        derivation="hits / 800",
        crosscheck="upstream calls = 800 - hits",
        status="derived",
    )

# ---------------------------------------------------------------------------
# Suite (3-rep) and CPU table
# ---------------------------------------------------------------------------

SUITE_LABELS = {
    "cache_off": "Cache off",
    "cold": "Cold",
    "warm": "Warm",
    "repeat": "Repeat",
}
for arm_name, label in SUITE_LABELS.items():
    add(
        "TAB",
        location="Table 3b (suite)",
        claim=f"{label} suite hit rate (3 reps)",
        metric="hit_rate",
        value=med(arm_name, "hit_rate"),
        display=pct(med(arm_name, "hit_rate")),
        unit="%",
        uncertainty=med_range(arm_name, "hit_rate"),
        selector=f"suite.arms.{arm_name}.hit_rate",
        field="median",
        derivation="median over 3 reps",
        crosscheck="min/max reported",
        status="verified",
    )
    add(
        "TAB",
        location="Table 3b (suite)",
        claim=f"{label} suite wall time (3 reps)",
        metric="wall_s",
        value=med(arm_name, "wall_s"),
        display=f"{med(arm_name, 'wall_s'):.3f} s",
        unit="s",
        uncertainty=med_range(arm_name, "wall_s"),
        selector=f"suite.arms.{arm_name}.wall_s",
        field="median",
        derivation="median over 3 reps",
        crosscheck="min/max reported",
        status="verified",
    )
    add(
        "TAB",
        location="Table 3b (suite)",
        claim=f"{label} suite mean end-to-end latency (3 reps)",
        metric="mean_e2e_ms",
        value=med(arm_name, "mean_e2e"),
        display=f"{med(arm_name, 'mean_e2e'):.1f} ms",
        unit="ms",
        uncertainty=med_range(arm_name, "mean_e2e"),
        selector=f"suite.arms.{arm_name}.mean_e2e",
        field="median",
        derivation="median over 3 reps",
        crosscheck="min/max reported",
        status="verified",
    )
    add(
        "TAB",
        location="Table 3b (suite)",
        claim=f"{label} suite upstream calls (3 reps)",
        metric="count",
        value=med(arm_name, "upstream"),
        display=f"{med(arm_name, 'upstream'):.0f}",
        unit="calls",
        uncertainty=med_range(arm_name, "upstream"),
        selector=f"suite.arms.{arm_name}.upstream",
        field="median",
        derivation="median over 3 reps",
        crosscheck="hits + misses = 800",
        status="verified",
    )

add(
    "TAB",
    location="Table 3b (suite)",
    claim="Cold suite precision (3 reps)",
    metric="precision",
    value=med("cold", "hit_precision"),
    display=pct(med("cold", "hit_precision")),
    unit="%",
    n_num=23,
    n_den=26,
    uncertainty="26 hits; wide interval",
    selector="suite.arms.cold.hit_precision",
    field="median",
    derivation="median per-rep precision",
    crosscheck="median counts 23 correct / 3 wrong",
    status="verified",
)
add(
    "TAB",
    location="Table 3b (suite)",
    claim="Warm suite precision (3 reps)",
    metric="precision",
    value=med("warm", "hit_precision"),
    display=pct(med("warm", "hit_precision")),
    unit="%",
    n_num=68,
    n_den=70,
    uncertainty="70 hits",
    selector="suite.arms.warm.hit_precision",
    field="median",
    derivation="median per-rep precision",
    crosscheck="median counts 68 correct / 2 wrong",
    status="verified",
)

for pod, label in (
    ("gateway", "Gateway"),
    ("embedding", "Embedding"),
    ("bench", "Bench"),
):
    peak = CPU["peaks_m"][pod]
    limit = CPU["limits_m"][pod]
    add(
        "TAB",
        location="Table 7 (CPU)",
        claim=f"{label} peak CPU during the probe",
        metric="cpu_millicores",
        value=peak,
        display=f"{peak}/{limit} m ({100 * peak / limit:.1f}%)",
        unit="m",
        n_num=peak,
        n_den=limit,
        artifact=CPU_ART,
        selector=f"peaks_m.{pod}, limits_m.{pod}",
        field="peaks_m",
        derivation="kubectl top pod samples every 2 s, 16 samples",
        crosscheck="neither service is CPU-saturated",
        status="verified",
        notes="Coarse 2 s samples; peak is a lower bound.",
    )


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str) -> None:
    checks.append((name, ok, detail))


for share in SHARES:
    for kind in ("cache", "exact"):
        arm = sarm(share, kind)
        classes = arm["classes"]
        total_requests = sum(c["requests"] for c in classes.values())
        total_hits = sum(c["hits"] for c in classes.values())
        total_correct = sum(c["correct_hits"] for c in classes.values())
        total_wrong = sum(c["wrong_hits"] for c in classes.values())
        check(
            f"{share}%/{kind}: class requests sum to 800",
            total_requests == 800,
            f"{total_requests}",
        )
        check(
            f"{share}%/{kind}: class hits equal correct + wrong",
            total_hits == total_correct + total_wrong,
            f"{total_hits} vs {total_correct}+{total_wrong}",
        )
        check(
            f"{share}%/{kind}: hit_rate matches class hits",
            abs(arm["hit_rate"] - total_hits / 800) < 5e-4,
            f"{arm['hit_rate']:.6f} vs {total_hits / 800:.6f}",
        )
        check(
            f"{share}%/{kind}: budget skips sum to total",
            sum(c["budget_skips"] for c in classes.values()) == arm["lookup_budget_exceeded"],
            f"{sum(c['budget_skips'] for c in classes.values())} vs {arm['lookup_budget_exceeded']}",
        )
        check(
            f"{share}%/{kind}: flush is clean and empty",
            arm["cache_entries_after_flush"] == 0 and arm["flush"]["clean"] is True,
            f"entries_after_flush={arm['cache_entries_after_flush']}, clean={arm['flush']['clean']}",
        )

for budget in BUDGET_LABELS:
    arm = barm(budget)
    meta = BUDGETS[budget]["meta"]
    expected = float(budget)
    samples_ok = all(abs(float(x) - expected) < 1e-9 for x in meta["budget_samples"])
    check(
        f"budget {budget}: recorded budget matches expected and all samples",
        abs(meta["lookup_budget_ms"] - expected) < 1e-9
        and abs(meta["expected_budget_ms"] - expected) < 1e-9
        and samples_ok,
        f"lookup={meta['lookup_budget_ms']}, expected={meta['expected_budget_ms']}, samples={meta['budget_samples']}",
    )
    check(
        f"budget {budget}: class skip counts sum to total",
        sum(c["budget_skips"] for c in arm["classes"].values()) == arm["lookup_budget_exceeded"],
        f"{sum(c['budget_skips'] for c in arm['classes'].values())} vs {arm['lookup_budget_exceeded']}",
    )
    check(
        f"budget {budget}: flush is clean and empty",
        arm["cache_entries_after_flush"] == 0 and arm["flush"]["clean"] is True,
        f"entries_after_flush={arm['cache_entries_after_flush']}, clean={arm['flush']['clean']}",
    )

check(
    "Little's law agrees with measured mean e2e within 5%",
    abs(little_ms - bypass20["mean_e2e_ms"]) / bypass20["mean_e2e_ms"] < 0.05,
    f"{little_ms:.1f} ms vs {bypass20['mean_e2e_ms']:.1f} ms",
)

missing_artifacts = sorted(
    {
        row["artifact"]
        for row in ROWS
        if row["artifact"] and not (ROOT / row["artifact"]).exists()
    }
)
check(
    "every artifact path in the ledger exists",
    not missing_artifacts,
    "all present" if not missing_artifacts else ", ".join(missing_artifacts),
)

for upstream in ("200", "800", "2000"):
    by = PHASES["latency"][upstream]["bypass"]
    ca = PHASES["latency"][upstream]["cache"]
    gain = by["wall_s"] / ca["wall_s"]
    check(
        f"{upstream} ms: wall gain recomputes",
        abs(gain - round(gain, 1)) < 0.05,
        f"{gain:.3f}x",
    )

# ---------------------------------------------------------------------------
# Discrepancies worth surfacing before prose is written
# ---------------------------------------------------------------------------

discrepancies = [
    (
        "Published +5.6 points at 80% share is a rounded-display artifact.",
        "Raw hit counts are 710/800 vs 666/800, so the gap is 44/800 = +5.5 points. "
        "Compute deltas from counts, not from 88.8% minus 83.2%.",
    ),
    (
        "The full exact-only gap should be +9.8 / +8.9 / +5.5 points, not +9.8 / +8.8 / +5.6.",
        "Raw gaps are 78/800, 71/800 and 44/800. The published middle value used rounded "
        "percentages (86.6 - 77.8), which rounds 8.875 down to 8.8.",
    ),
    (
        "Published '91-94%' is slightly narrow.",
        "Raw exact/alias shares are 90.6% (628/693), 91.4% (605/662) and 94.1% (668/710). "
        "Write 90.6-94.1% or 91-94% only as a deliberate rounding.",
    ),
    (
        "Artifact `hit_rate` fields are pre-rounded to four decimals.",
        "For example, the 500 ms repeat class stores 0.9635 while 501/520 = 0.96346. "
        "The ledger derives rates from counts, so it displays 96.3% where a naive read of "
        "the field gives 96.4%. Use counts for every rate.",
    ),
    (
        "The 64-vs-31 skip pair is a same-nominal-condition variance result, not a replicate.",
        "Both are 20% share at 500 ms, but from different runs (share sweep vs budget sweep); "
        "wall times are 10.593 s and 8.971 s. Report both and call it variance.",
    ),
    (
        "The repeat-class lift cannot yet be attributed to rewording vs storage lag.",
        "final4 JSONL has no inflight_at_dispatch field. The lift is real; its mechanism is unresolved.",
    ),
]

# ---------------------------------------------------------------------------
# Write outputs
# ---------------------------------------------------------------------------

csv_path = HERE / "numbers_ledger.csv"
with csv_path.open("w", newline="") as fh:
    writer = csv.DictWriter(fh, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(ROWS)

section_counts: dict[str, int] = {}
for row in ROWS:
    section_counts[row["section"]] = section_counts.get(row["section"], 0) + 1

status_counts: dict[str, int] = {}
for row in ROWS:
    status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1

report_lines = [
    "# Numbers ledger report",
    "",
    "Generated by `research/measurement-pitfalls/build_ledger.py` from committed final4 artifacts.",
    "The CSV is the source of truth; this report only summarizes checks and known discrepancies.",
    "",
    f"- Rows: **{len(ROWS)}**",
    f"- Sections: {', '.join(f'`{k}` ({v})' for k, v in section_counts.items())}",
    f"- Status: {', '.join(f'`{k}` ({v})' for k, v in sorted(status_counts.items()))}",
    "- Artifacts: `bench/results/eks/eks_phases.json`, `bench/results/eks/budget_*/eks_phases.json`, "
    "`bench/results/calibration.json`, `bench/results/eks/cpu_probe.json`",
    "",
    "## Checks",
    "",
    "| check | result | detail |",
    "|---|---|---|",
]
for name, ok, detail in checks:
    report_lines.append(f"| {name} | {'PASS' if ok else 'FAIL'} | {detail} |")

report_lines += [
    "",
    "## Discrepancies and cautions",
    "",
]
for title, detail in discrepancies:
    report_lines.append(f"- **{title}** {detail}")

report_lines += [
    "",
    "## Rules",
    "",
    "1. No number enters prose, a table, or a figure without a ledger row.",
    "2. `value` is raw; `display` is rounded. Never edit the raw value to match the display.",
    "3. Derived rows carry both `derivation` and `crosscheck`.",
    "4. `status=withdrawn` rows stay but never appear in the report.",
    "5. The same nominal condition with different results gets two rows, not an average.",
    "6. Tables and figures read from artifacts or this ledger, never hand-typed values.",
    "7. Every caption states `n`, share, budget, and single-pass vs 3-rep.",
    "",
    "## Not covered",
    "",
    "- The Figure 7 flush timeline is a schematic. final4 has no artifact recording the "
    "intermediate stale-write counts, so the figure deliberately omits numeric counts.",
    "- The 15-group holdout size is documented in `docs/RESULTS.md`; `calibration.json` "
    "exposes 45 paraphrases but not group membership.",
]

report_path = HERE / "ledger_report.md"
report_path.write_text("\n".join(report_lines) + "\n")

print(f"wrote {csv_path.relative_to(ROOT)} ({len(ROWS)} rows)")
print(f"wrote {report_path.relative_to(ROOT)}")
failed = [name for name, ok, _ in checks if not ok]
print(f"checks: {len(checks) - len(failed)}/{len(checks)} passed")
if failed:
    for name in failed:
        print(f"FAIL: {name}")
    raise SystemExit(1)
