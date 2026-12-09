"""bench.paper.meta: provenance that every paper run records."""

from __future__ import annotations

import json

from bench.paper import meta


def test_collect_records_provenance(tmp_path):
    m = meta.collect(phase="unit", seed=42, config={"k": 1}, ollama=[])
    assert m["phase"] == "unit" and m["seed"] == 42
    assert m["git"]["commit"] and len(m["git"]["commit"]) == 40
    assert m["uv_lock_sha256"] and len(m["uv_lock_sha256"]) == 64
    assert m["hardware"]["cpu_count"]
    assert m["config"] == {"k": 1}
    assert m["redis_version"] is None  # no URL given
    path = meta.write(tmp_path / "out", m)
    assert json.loads(path.read_text())["seed"] == 42


def test_unreachable_services_are_recorded_as_missing():
    assert meta.redis_version("redis://127.0.0.1:1/0") is None
    assert meta.ollama_models(["x:1b"], base_url="http://127.0.0.1:1") == {"x:1b": None}
