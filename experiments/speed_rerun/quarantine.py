"""Move every repeat whose run had any failed request out of the results, so
paper_models.sh runs it again. Kept in results/damaged/<stamp>/ for the record.
A stop that kills Ollama before the benchmark leaves a real_model.json whose
last requests failed in milliseconds; that file must not count as finished.
  python experiments/speed_rerun/quarantine.py <results dir> <reason>
"""

import json
import shutil
import sys
import time
from pathlib import Path

root, reason = Path(sys.argv[1]), sys.argv[2]
dest = root / "damaged" / time.strftime("%Y%m%d-%H%M%S")
for f in sorted(root.glob("models*/*/rep*/real_model.json")):
    if f.parts[-5] == "damaged" or "old_macos" in str(f):
        continue
    # A request the model itself ruined (stream_truncated: qwen2.5:0.5b falls into
    # "rejection rejection ..." on one prompt and Ollama ends the stream) is part
    # of the result, as in the original runs (since the loop fix it is reported
    # as stream_repeat_limit, with Ollama's reason). Anything else (transport errors,
    # no backend) means the stack broke under the benchmark.
    errors = 0
    for line in (f.parent / "real_model_requests.jsonl").read_text().splitlines():
        err = json.loads(line).get("error")
        if err and "stream_truncated" not in err and "stream_repeat_limit" not in err:
            errors += 1
    if errors:
        rep = f.parent
        target = dest / rep.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(rep), str(target))
        (target / "QUARANTINED.txt").write_text(f"{errors} failed requests; {reason}\n")
        print(f"moved {rep.relative_to(root)} ({errors} errors) -> {target.relative_to(root)}")
