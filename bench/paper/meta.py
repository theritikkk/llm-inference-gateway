"""Provenance for every paper run: enough to rerun it and to explain a number.

Each harness writes `meta.json` next to its raw JSONL with the git commit (and
whether the tree was dirty), the uv.lock hash, the seed, hardware, OS, Python,
Redis server version and the digests of any Ollama models involved.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def _run(*cmd: str) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, cwd=ROOT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git_info() -> dict[str, Any]:
    status = _run("git", "status", "--porcelain", "--untracked-files=no")
    return {
        "commit": _run("git", "rev-parse", "HEAD"),
        "branch": _run("git", "rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status) if status is not None else None,
    }


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def hardware() -> dict[str, Any]:
    info: dict[str, Any] = {
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "os": platform.platform(),
        "python": platform.python_version(),
    }
    if platform.system() == "Darwin":
        info["cpu"] = _run("sysctl", "-n", "machdep.cpu.brand_string")
        mem = _run("sysctl", "-n", "hw.memsize")
        info["memory_bytes"] = int(mem) if mem and mem.isdigit() else None
    return info


def redis_version(url: str | None) -> str | None:
    if not url:
        return None
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
        return str(client.info("server").get("redis_version"))
    except Exception:
        return None


def ollama_models(models: list[str], base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
    """Digest and details of each model from Ollama's /api/tags."""
    if not models:
        return {}
    try:
        import httpx

        tags = httpx.get(f"{base_url}/api/tags", timeout=3).json().get("models", [])
    except Exception:
        return {m: None for m in models}
    by_name = {t["name"]: t for t in tags}
    return {
        m: (
            {"digest": by_name[m].get("digest"), "details": by_name[m].get("details")}
            if m in by_name
            else None
        )
        for m in models
    }


def collect(
    *,
    phase: str,
    seed: int,
    config: dict[str, Any] | None = None,
    redis_url: str | None = None,
    ollama: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "phase": phase,
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "seed": seed,
        "git": git_info(),
        "uv_lock_sha256": file_sha256(ROOT / "uv.lock"),
        "hardware": hardware(),
        "redis_version": redis_version(redis_url),
        "ollama_models": ollama_models(ollama or []),
        "config": config or {},
    }


def write(out_dir: Path, meta: dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "meta.json"
    path.write_text(json.dumps(meta, indent=2, default=str) + "\n")
    return path
