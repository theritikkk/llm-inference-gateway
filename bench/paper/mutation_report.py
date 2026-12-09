"""Summarize a mutmut run: mutation score and the surviving mutants with diffs.

python -m bench.paper.mutation_report bench/results/paper/mutation
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

LINE = re.compile(r"^\s*([\w.]+__mutmut_\d+):\s*([\w ]+?)\s*$")
# Statuses mutmut 3 reports. Only "killed" and "survived" enter the score;
# timeouts count as killed (the mutant broke the code), the rest are excluded.
KILLED = {"killed", "timeout"}
SURVIVED = {"survived"}


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def score(statuses: dict[str, str]) -> dict[str, object]:
    counts = Counter(statuses.values())
    killed = sum(v for k, v in counts.items() if k in KILLED)
    survived = sum(v for k, v in counts.items() if k in SURVIVED)
    total = killed + survived
    by_module: dict[str, Counter] = {}
    for name, status in statuses.items():
        module = name.split(".x_")[0].split(".xǁ")[0].rsplit("__mutmut_", 1)[0]
        module = ".".join(p for p in module.split(".") if not p.startswith("x"))
        by_module.setdefault(module, Counter())[status] += 1
    return {
        "mutants": len(statuses),
        "counts": dict(counts),
        "killed": killed,
        "survived": survived,
        "mutation_score": round(killed / total, 4) if total else None,
        "by_module": {m: dict(c) for m, c in sorted(by_module.items())},
    }


def main(out_dir: str) -> int:
    out = Path(out_dir)
    statuses = parse((out / "results_all.txt").read_text())
    summary = score(statuses)
    survivors = sorted(n for n, s in statuses.items() if s in SURVIVED)
    summary["survivors"] = survivors
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    with (out / "survivors.diff").open("w") as fh:
        for name in survivors:
            diff = subprocess.run(
                [".venv/bin/mutmut", "show", name], capture_output=True, text=True
            ).stdout
            fh.write(f"### {name}\n{diff}\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "survivors"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
