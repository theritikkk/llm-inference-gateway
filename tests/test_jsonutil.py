"""jsonutil: the optional orjson path and the standard-library path agree."""

import importlib
import json

import pytest

from gateway import jsonutil

SAMPLES = [
    {"a": 1, "b": [1, 2.5, None, True], "c": "héllo ✓", "d": {"x": "y"}},
    {"source": "a1b2c3", "similarity": 0.9312},
    {"choices": [{"index": 0, "delta": {"content": " latency"}, "finish_reason": None}]},
    [],
    "plain",
]


@pytest.mark.parametrize("obj", SAMPLES)
def test_roundtrip_and_compact(obj):
    blob = jsonutil.dumps(obj)
    assert isinstance(blob, bytes)
    assert jsonutil.loads(blob) == obj
    assert jsonutil.loads(blob.decode()) == obj
    assert b": " not in blob and b", " not in blob


def test_stable_dumps_ignore_the_installed_library():
    tools = [{"b": 1e16, "a": "ü"}]
    assert jsonutil.dumps_stable(tools, sort_keys=True) == b'[{"a":"\xc3\xbc","b":1e+16}]'


@pytest.mark.parametrize("obj", SAMPLES)
def test_orjson_and_stdlib_write_the_same_bytes(obj):
    orjson = pytest.importorskip("orjson")
    assert orjson.dumps(obj) == jsonutil.dumps_stable(obj)


def test_env_forces_the_standard_library(monkeypatch):
    monkeypatch.setenv("GATEWAY_JSON", "stdlib")
    mod = importlib.reload(jsonutil)
    try:
        assert mod.BACKEND == "stdlib"
        assert json.loads(mod.dumps({"k": "v"})) == {"k": "v"}
    finally:
        monkeypatch.delenv("GATEWAY_JSON")
        importlib.reload(jsonutil)
