"""Host-side concurrency sweep with CFS throttle counters.

The load generator must run inside the cluster (the benchmark's whole point is
to avoid adding a WAN between client and gateway), but the cgroup counters
live on the pods. This script therefore orchestrates one point at a time:

1. snapshot `/sys/fs/cgroup/cpu.stat` for gateway, embedding and bench pods;
2. run the share phase inside the bench pod with a fresh cache namespace;
3. snapshot again and store the per-pod deltas with the latency summary.

Usage (from the repo root, with kubectl pointed at llm-gw-test):

    python bench/concurrency_sweep.py --concurrencies 5 10 25 50

The output is `bench/results/eks/concurrency.json`; `bench/eks_report.py`
turns it into the Arm 5 tables.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "bench" / "results" / "eks"
NS = "llm-gateway"
BASE = "http://gateway-lb.llm-gateway.svc"
MOCK = "http://mock-admin.llm-gateway.svc:9101"

CGROUP_READ = (
    "import pathlib;"
    "p=pathlib.Path('/sys/fs/cgroup/cpu.stat');"
    "p=p if p.exists() else pathlib.Path('/sys/fs/cgroup/cpu/cpu.stat');"
    "print(p.read_text())"
)


def kubectl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["kubectl", "-n", NS, *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=900,
    )


def pods_for(app: str) -> list[str]:
    out = kubectl(
        "get",
        "pods",
        "-l",
        f"app={app}",
        "-o",
        "jsonpath={range .items[*]}{.metadata.name}{'\\n'}{end}",
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


def read_cgroup(pod: str) -> dict:
    out = kubectl("exec", pod, "--", "python", "-c", CGROUP_READ)
    stats: dict[str, int] = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            stats[parts[0]] = int(parts[1])
        except ValueError:
            continue
    # cgroup v1 reports throttled_time in nanoseconds.
    if "throttled_time" in stats and "throttled_usec" not in stats:
        stats["throttled_usec"] = stats["throttled_time"] // 1000
    return stats


def snapshot(apps: list[str]) -> dict:
    out: dict[str, dict] = {}
    for app in apps:
        out[app] = {}
        for pod in pods_for(app):
            try:
                out[app][pod] = read_cgroup(pod)
            except subprocess.CalledProcessError as exc:
                out[app][pod] = {"error": (exc.stderr or "").strip()[:200]}
    return out


def delta(before: dict, after: dict) -> dict:
    """Per-app aggregate and per-pod deltas for one run."""
    result: dict[str, dict] = {}
    for app, pods in after.items():
        aggregate = {
            "pods": {},
            "periods": 0,
            "throttled": 0,
            "throttled_usec": 0,
            "usage_usec": 0,
            "reset": False,
        }
        for pod, end in pods.items():
            start = (before.get(app) or {}).get(pod) or {}
            if "error" in end or "error" in start:
                aggregate["pods"][pod] = {"error": end.get("error") or start.get("error")}
                continue
            keys = ("nr_periods", "nr_throttled", "throttled_usec", "usage_usec")
            values = {key: int(end.get(key, 0)) - int(start.get(key, 0)) for key in keys}
            if any(v < 0 for v in values.values()):
                aggregate["reset"] = True
                aggregate["pods"][pod] = {"reset": True}
                continue
            aggregate["pods"][pod] = values
            for key in keys:
                aggregate[key] += values[key]
        periods = aggregate["periods"]
        aggregate["throttled_pct"] = aggregate["throttled"] / periods if periods > 0 else None
        aggregate["throttled_ms"] = aggregate["throttled_usec"] / 1000
        aggregate["cpu_s"] = aggregate["usage_usec"] / 1_000_000
        result[app] = aggregate
    return result


def sync_code(pod: str) -> None:
    for rel in ("bench/load.py", "bench/eks_load.py", "bench/corpus.py"):
        kubectl("cp", str(ROOT / rel), f"{pod}:/app/{rel}")


def run_point(
    *,
    bench_pod: str,
    concurrency: int,
    arm: str,
    total: int,
    share: float,
    budget_ms: float,
    run_id: str,
    api_key: str,
    admin_token: str,
    keep_going: bool,
) -> dict:
    tag = f"conc-{concurrency}-{arm}-{run_id}"
    remote = f"/app/bench/results/conc_{concurrency}_{arm}_{run_id}"
    local = OUT / "concurrency" / f"{concurrency}_{arm}"
    apps = ["gateway", "embedding", "bench"]

    before = snapshot(apps)
    started = time.monotonic()
    try:
        kubectl(
            "exec",
            bench_pod,
            "--",
            "env",
            "PYTHONPATH=/app",
            "python",
            "-m",
            "bench.eks_load",
            "--phase",
            "share",
            "--shares",
            str(share),
            "--arms",
            arm,
            "--base-url",
            BASE,
            "--mock-admin",
            MOCK,
            "--concurrency",
            str(concurrency),
            "--prewarm",
            str(concurrency),
            "--total",
            str(total),
            "--api-key",
            api_key,
            "--admin-token",
            admin_token,
            "--expect-budget-ms",
            str(budget_ms),
            "--budget-probes",
            "8",
            "--system-tag",
            tag,
            "--out",
            remote,
        )
    except subprocess.CalledProcessError as exc:
        elapsed = time.monotonic() - started
        error = {
            "concurrency": concurrency,
            "arm": arm,
            "tag": tag,
            "elapsed_s": round(elapsed, 3),
            "error": (exc.stderr or exc.stdout or "").strip()[-1000:],
        }
        if not keep_going:
            raise
        return error
    elapsed = time.monotonic() - started
    after = snapshot(apps)

    local.mkdir(parents=True, exist_ok=True)
    kubectl("cp", f"{bench_pod}:{remote}/.", str(local) + "/")
    phases = json.loads((local / "eks_phases.json").read_text())
    summary = (phases.get("share", {}).get("20", {}) or {}).get(arm)
    if summary is None:
        raise RuntimeError(f"{local}: no share 20 {arm} summary")
    return {
        "concurrency": concurrency,
        "arm": arm,
        "tag": tag,
        "elapsed_s": round(elapsed, 3),
        "summary": summary,
        "throttle": delta(before, after),
        "artifacts": str(local.relative_to(ROOT)),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrencies", type=int, nargs="+", default=[5, 10, 25, 50])
    parser.add_argument("--arms", choices=["both", "bypass", "cache"], default="both")
    parser.add_argument("--total", type=int, default=800)
    parser.add_argument("--share", type=float, default=0.2)
    parser.add_argument("--budget-ms", type=float, default=500.0)
    parser.add_argument("--run-id", default=datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    parser.add_argument("--api-key", default="")
    parser.add_argument("--admin-token", default="")
    parser.add_argument("--keep-going", action="store_true")
    args = parser.parse_args()

    api_key = args.api_key or (ROOT / ".local" / "api.key").read_text().strip()
    admin_token = args.admin_token or (ROOT / ".local" / "admin.token").read_text().strip()
    bench_pods = pods_for("bench")
    if not bench_pods:
        print("no bench pod; run make aws-deploy first", file=sys.stderr)
        return 1
    bench_pod = bench_pods[0]
    print(f"bench pod: {bench_pod}")
    sync_code(bench_pod)

    arms = ["bypass", "cache"] if args.arms == "both" else [args.arms]
    points: list[dict] = []
    for concurrency in args.concurrencies:
        for arm in arms:
            print(f"\n== {concurrency} concurrent / {arm} ==", flush=True)
            point = run_point(
                bench_pod=bench_pod,
                concurrency=concurrency,
                arm=arm,
                total=args.total,
                share=args.share,
                budget_ms=args.budget_ms,
                run_id=args.run_id,
                api_key=api_key,
                admin_token=admin_token,
                keep_going=args.keep_going,
            )
            points.append(point)
            summary = point.get("summary") or {}
            throttle = point.get("throttle") or {}
            gw = (throttle.get("gateway") or {}).get("throttled_pct")
            emb = (throttle.get("embedding") or {}).get("throttled_pct")
            print(
                f"   hit={summary.get('hit_rate')} "
                f"p95={((summary.get('ttft_ms') or {}).get('all') or {}).get('p95')} "
                f"wall={summary.get('wall_s')} "
                f"throttle gw={gw} emb={emb}",
                flush=True,
            )

    payload = {
        "meta": {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "cluster": "llm-gw-test / ap-south-1",
            "namespace": NS,
            "run_id": args.run_id,
            "budget_ms": args.budget_ms,
            "share": args.share,
            "total": args.total,
            "concurrencies": args.concurrencies,
            "arms": arms,
            "method": (
                "one point per kubectl exec; /sys/fs/cgroup/cpu.stat read "
                "before and after each point; delta summed over replicas"
            ),
        },
        "points": points,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "concurrency.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nwrote {OUT / 'concurrency.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
