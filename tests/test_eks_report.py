import json

from bench import eks_report


def clean_summary() -> dict:
    return {
        "flush": {
            "entries_after_flush": 0,
            "aliases_after_flush": 0,
            "writer_drained": True,
            "writer_pending": 0,
            "cluster_writer_pending": 0,
            "clean": True,
        },
        "cache_entries_start": 40,
        "cache_aliases_start": 0,
        "expected_start_entries": 40,
        "cache_start": {"cluster_writer_pending": 0},
    }


def test_budget_artifact_errors_accepts_clean_point(tmp_path):
    directory = tmp_path / "budget_500"
    directory.mkdir()
    for name in ("budget_after_rollout_ms.txt", "budget_after_run_ms.txt"):
        (directory / name).write_text("500\n")
    errors = eks_report.budget_artifact_errors(
        directory,
        500.0,
        clean_summary(),
        {"budget_samples": [500.0, 500.0]},
    )
    assert errors == []


def test_budget_artifact_errors_rejects_dirty_flush(tmp_path):
    directory = tmp_path / "budget_500"
    directory.mkdir()
    for name in ("budget_after_rollout_ms.txt", "budget_after_run_ms.txt"):
        (directory / name).write_text("500\n")
    summary = clean_summary()
    summary["flush"]["entries_after_flush"] = 1
    summary["flush"]["clean"] = False
    errors = eks_report.budget_artifact_errors(
        directory,
        500.0,
        summary,
        {"budget_samples": [500.0]},
    )
    assert any("entries_after_flush" in error for error in errors)
    assert any("clean" in error for error in errors)


def test_budget_points_rejects_directory_label_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(eks_report, "OUT", tmp_path)
    directory = tmp_path / "budget_250"
    directory.mkdir()
    (directory / "eks_phases.json").write_text(
        json.dumps(
            {
                "meta": {
                    "lookup_budget_ms": 500.0,
                    "budget_samples": [500.0],
                    "timestamp": "2026-01-01T00:00:00+00:00",
                },
                "share": {"20": {"cache": {}}},
            }
        )
    )
    (directory / "share20_cache.jsonl").write_text("")

    rows, errors, _notes = eks_report.budget_points()

    assert rows == []
    assert any("directory says 250" in error for error in errors)
