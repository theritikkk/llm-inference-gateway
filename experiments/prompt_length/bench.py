"""Experiment 2: prompt length vs time to first token (TTFT) and time per
output token (TPOT) on Ollama, called directly and through the gateway.

One request at a time. Three arms, in a random order within each round:

  direct    POST Ollama /api/chat (stream), the gateway's own upstream call
  gw_bypass POST gateway /v1/chat/completions, x-gateway-cache-bypass: 1
  gw_cache  the same with the cache on (always a miss: every prompt is new)

Every prompt starts with a random tag, so Ollama cannot reuse the KV cache of
an earlier prompt; Ollama's prompt_eval_count (prompt_tokens through the
gateway) is recorded for every request, so a cut or reused prompt would show.
Prompts are random common English words plus a fixed instruction.

  python experiments/prompt_length/bench.py --model llama3.2:3b --out DIR main
  python experiments/prompt_length/bench.py --model llama3.2:3b --out DIR outputs
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import subprocess
import sys
import time
from pathlib import Path

import httpx

WORDS = (
    "time person year way day thing man world life hand part child eye woman place work "
    "week case point government company number group problem fact be have do say get make "
    "go know take see come think look want give use find tell ask work seem feel try leave "
    "call good new first last long great little own other old right big high different "
    "small large next early young important few public bad same able to of in for on with "
    "at by from up about into over after beneath under around river stone garden window "
    "morning evening winter summer letter market station bridge mountain island forest "
    "kitchen table paper story music colour orange silver quiet gentle bright careful "
    "simple sudden narrow distant ancient modern open closed early late slowly quickly "
    "often never always again almost already perhaps together inside outside between"
).split()
INSTRUCTION = (
    "\n\nIgnore the words above. Write a long story about a lighthouse keeper who "
    "finds a message in a bottle. Keep writing until you are stopped."
)
NUM_CTX = 20480
SEED = 7
API_KEY = "sk-exp-promptlen"


def make_prompt(n_words: int, rng: random.Random) -> tuple[str, str]:
    tag = f"{rng.getrandbits(64):016x}"
    body = " ".join(rng.choice(WORDS) for _ in range(n_words))
    return tag, f"[{tag}] {body}{INSTRUCTION}"


def direct(client: httpx.Client, base: str, model: str, prompt: str, n_out: int) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "options": {"num_ctx": NUM_CTX, "temperature": 0.0, "num_predict": n_out, "seed": SEED},
        "keep_alive": "60m",
    }
    rec: dict = {"status": 0, "chunk_t": []}
    t0 = time.perf_counter()
    with client.stream("POST", f"{base}/api/chat", json=body) as r:
        rec["status"] = r.status_code
        for line in r.iter_lines():
            if not line.strip():
                continue
            obj = json.loads(line)
            now = time.perf_counter()
            if (obj.get("message") or {}).get("content"):
                rec["chunk_t"].append(now - t0)
            if obj.get("done"):
                rec["prompt_tokens"] = obj.get("prompt_eval_count")
                rec["completion_tokens"] = obj.get("eval_count")
                for k in ("load_duration", "prompt_eval_duration", "eval_duration"):
                    rec[k + "_s"] = (obj.get(k) or 0) / 1e9
                rec["done_reason"] = obj.get("done_reason")
    rec["e2e_s"] = time.perf_counter() - t0
    return rec


def gateway(client: httpx.Client, base: str, prompt: str, n_out: int, bypass: bool) -> dict:
    body = {
        "model": "local",
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": n_out,
        "temperature": 0.0,
        "seed": SEED,
    }
    headers = {"authorization": f"Bearer {API_KEY}"}
    if bypass:
        headers["x-gateway-cache-bypass"] = "1"
    rec: dict = {"status": 0, "chunk_t": []}
    t0 = time.perf_counter()
    with client.stream("POST", f"{base}/v1/chat/completions", json=body, headers=headers) as r:
        rec["status"] = r.status_code
        rec["cache"] = r.headers.get("x-gateway-cache")
        rec["cache_reason"] = r.headers.get("x-gateway-cache-reason")
        for line in r.iter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            obj = json.loads(line[6:])
            now = time.perf_counter()
            for ch in obj.get("choices") or []:
                if (ch.get("delta") or {}).get("content"):
                    rec["chunk_t"].append(now - t0)
                if ch.get("finish_reason"):
                    rec["done_reason"] = ch["finish_reason"]
            if obj.get("usage"):
                rec["prompt_tokens"] = obj["usage"].get("prompt_tokens")
                rec["completion_tokens"] = obj["usage"].get("completion_tokens")
    rec["e2e_s"] = time.perf_counter() - t0
    return rec


def finish(rec: dict) -> dict:
    ts = rec.pop("chunk_t")
    rec["content_chunks"] = len(ts)
    rec["ttft_s"] = ts[0] if ts else None
    # Client-side time per output token: first to last content chunk, over
    # the tokens after the first. Same method for every arm.
    n = rec.get("completion_tokens") or len(ts)
    rec["tpot_s"] = (ts[-1] - ts[0]) / (n - 1) if len(ts) > 1 and n > 1 else None
    return rec


def call(arm, client, args, prompt, n_out) -> dict:
    try:
        if arm == "direct":
            rec = direct(client, args.ollama, args.model, prompt, n_out)
        else:
            rec = gateway(client, args.gateway, prompt, n_out, bypass=(arm == "gw_bypass"))
    except Exception as exc:  # recorded, never hidden
        rec = {"status": -1, "chunk_t": [], "error": f"{type(exc).__name__}: {exc}"}
    return finish(rec)


def calibrate(client, args, rng) -> tuple[float, float]:
    """Fit prompt tokens = a + b * words from two direct requests."""
    pts = []
    for n in (200, 4000):
        _, prompt = make_prompt(n, rng)
        rec = call("direct", client, args, prompt, 1)
        pts.append((n, rec["prompt_tokens"]))
    (x1, y1), (x2, y2) = pts
    b = (y2 - y1) / (x2 - x1)
    return y1 - b * x1, b


def meta(args, extra: dict) -> dict:
    def sh(c):
        return subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()

    return {
        "model": args.model,
        "num_ctx": NUM_CTX,
        "seed": SEED,
        "rng_seed": args.seed,
        "commit": sh("git rev-parse HEAD"),
        "dirty": bool(sh("git status --porcelain -- src experiments/prompt_length")),
        "ollama": sh("ollama --version"),
        "model_digest": sh(f"ollama list | awk '$1==\"{args.model}\"{{print $2}}'"),
        "python": platform.python_version(),
        "machine": sh("sysctl -n machdep.cpu.brand_string")
        + f", {sh('sysctl -n hw.ncpu')} cores, "
        + f"{int(sh('sysctl -n hw.memsize')) // 2**30} GB",
        "macos": sh("sw_vers -productVersion"),
        "power": sh("pmset -g batt | head -1"),
        **extra,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["main", "outputs"])
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--gateway", default="http://127.0.0.1:8091")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--seed", type=int, default=20261222)
    ap.add_argument("--lengths", default="128,256,512,1024,2048,4096,8192,16384")
    ap.add_argument("--n-out", type=int, default=128)
    ap.add_argument("--arms", default="direct,gw_bypass,gw_cache", help="main mode only")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    client = httpx.Client(timeout=httpx.Timeout(1800.0, connect=10.0))
    log = open(out / f"{args.mode}.jsonl", "a")

    def run(kind, arm, target, n_words, n_out, rnd):
        tag, prompt = make_prompt(n_words, rng)
        rec = call(arm, client, args, prompt, n_out)
        rec.update(
            kind=kind,
            arm=arm,
            target=target,
            words=n_words,
            n_out=n_out,
            round=rnd,
            tag=tag,
            t_wall=time.time(),
        )
        log.write(json.dumps(rec) + "\n")
        log.flush()
        print(
            f"{kind:8} r{rnd} {arm:9} {target:>6} -> {rec.get('prompt_tokens')} tok "
            f"ttft {rec['ttft_s'] and round(rec['ttft_s'], 3)} "
            f"tpot {rec['tpot_s'] and round(rec['tpot_s'] * 1000, 1)} ms "
            f"out {rec.get('completion_tokens')} {rec.get('error') or ''}",
            flush=True,
        )
        return rec

    # Load the model and fit tokens per word.
    for _ in range(2):
        run("warmup", "direct", 0, 300, 16, 0)
    run("warmup", "gw_bypass", 0, 300, 16, 0)
    run("warmup", "gw_cache", 0, 300, 16, 0)
    a, b = calibrate(client, args, rng)
    words_for = {}
    lengths = [int(x) for x in args.lengths.split(",")]
    for t in lengths:
        words_for[t] = max(1, round((t - a) / b))
    (out / f"{args.mode}_meta.json").write_text(
        json.dumps(
            meta(
                args,
                {
                    "mode": args.mode,
                    "tokens_per_word": b,
                    "token_offset": a,
                    "words_for": words_for,
                    "reps": args.reps,
                    "n_out": args.n_out,
                },
            ),
            indent=1,
        )
    )

    control_words = round((1024 - a) / b)
    if args.mode == "main":
        arms = args.arms.split(",")
        for rnd in range(1, args.reps + 1):
            run("control", "direct", 1024, control_words, args.n_out, rnd)
            cells = [(t, arm) for t in lengths for arm in arms]
            rng.shuffle(cells)
            for t, arm in cells:
                run("main", arm, t, words_for[t], args.n_out, rnd)
        run("control", "direct", 1024, control_words, args.n_out, args.reps + 1)
    else:
        arms = ["direct", "gw_bypass"]
        for rnd in range(1, args.reps + 1):
            run("control", "direct", 1024, control_words, args.n_out, rnd)
            cells = [(t, n, arm) for t in lengths for n in (32, 128, 512, 1024) for arm in arms]
            rng.shuffle(cells)
            for t, n, arm in cells:
                run("outputs", arm, t, words_for[t], n, rnd)
        run("control", "direct", 1024, control_words, args.n_out, args.reps + 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
