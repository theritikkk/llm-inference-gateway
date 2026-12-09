"""Structured logging: extras survive, odd values are stringified, one handler."""

from __future__ import annotations

import json
import logging
import sys

from gateway.logging_setup import JsonFormatter, TextFormatter, setup_logging


def _record(**extra) -> logging.LogRecord:
    rec = logging.LogRecord("gateway.test", logging.WARNING, __file__, 1, "hi %s", ("there",), None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


def test_json_formatter_keeps_extras_and_stringifies_the_rest():
    out = json.loads(JsonFormatter().format(_record(tenant="acme", obj={1, 2})))
    assert out["level"] == "warning"
    assert out["logger"] == "gateway.test"
    assert out["msg"] == "hi there"
    assert out["tenant"] == "acme"
    assert isinstance(out["obj"], str)


def test_json_formatter_includes_exceptions():
    try:
        raise ValueError("boom")
    except ValueError:
        rec = _record()
        rec.exc_info = sys.exc_info()
    assert "ValueError: boom" in json.loads(JsonFormatter().format(rec))["exc"]


def test_text_formatter_appends_extras():
    line = TextFormatter().format(_record(tenant="acme"))
    assert "WARNING gateway.test: hi there tenant=acme" in line


def test_setup_logging_installs_exactly_one_handler():
    root = logging.getLogger()
    saved = (root.level, list(root.handlers))
    try:
        setup_logging("debug", "text")
        setup_logging("info", "json")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        assert root.level == logging.INFO
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        root.handlers[:] = saved[1]
        root.setLevel(saved[0])
