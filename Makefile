.PHONY: help install lock test lint stack stack-down bench sweep demo smoke paper-cache-safety paper-fuzz paper-mutation paper-zipf paper-faults paper-kind paper-models paper-verify paper-gptcache paper-lmsys paper-judge clean redis mocks gateway embedder embed-bench multi calibrate real-bench k8s-apply aws-up aws-deploy aws-down

help:
	@echo "make install     - uv sync --extra embeddings --extra dev --extra paper (locked)"
	@echo "make lock        - refresh uv.lock after editing pyproject.toml"
	@echo "make test        - pytest"
	@echo "make lint        - ruff check"
	@echo "make redis       - start redis on 6390 (if not running)"
	@echo "make mocks       - start chaos mocks on 9101/9102"
	@echo "make gateway     - start gateway on 8080 (bench config)"
	@echo "make stack       - redis + mocks + gateway"
	@echo "make stack-down  - stop all local processes"
	@echo "make bench       - 3-rep cache off/on experiment"
	@echo "make sweep       - threshold sweep"
	@echo "make demo        - 90-second curl walkthrough"
	@echo "make smoke       - assert the end-to-end contract against a running stack"
	@echo "make paper-cache-safety - PAWS/QQP false-hit rates per embedder and threshold"
	@echo "make paper-fuzz  - schemathesis fuzzing of the API (in-process fakes)"
	@echo "make paper-mutation - mutmut on the cache and router"
	@echo "make paper-zipf  - k6 Zipf traffic vs skew (mock calibrated to gemma3:4b)"
	@echo "make paper-faults - toxiproxy fault injection vs the failure contract"
	@echo "make paper-kind  - 3-node kind cluster: replicas 1/2/4, coalescing, pod kill"
	@echo "make paper-models - real_bench x 5 reps for qwen2.5:3b and llama3.2:3b"
	@echo "make embedder    - embedding service on 8100"
	@echo "make embed-bench - independent embedding latency/throughput"
	@echo "make multi       - 2-instance coordination test"
	@echo "make calibrate   - AUROC / reliability / recommended threshold"
	@echo "make k8s-apply   - kubectl apply -k deploy/k8s"
	@echo "make real-bench  - benchmark against local Ollama (OLLAMA_MODEL=gemma3:4b)"

install:
	uv sync --frozen --extra embeddings --extra dev --extra paper

lock:
	uv lock

test:
	PYTHONPATH=src:. pytest -q

lint:
	ruff check src tests bench

redis:
	@mkdir -p .local/redis
	@if lsof -ti tcp:6390 >/dev/null; then echo "redis already on 6390"; \
	else \
	  redis-server --port 6390 --daemonize no --dir .local/redis \
	    --logfile .local/redis/redis.log --save '' --appendonly no & \
	  echo $$! > .local/redis.pid; sleep 1; echo "redis started"; \
	fi

mocks:
	@mkdir -p .local
	@PYTHONPATH=.:src .venv/bin/python -m bench.mock_upstream --port 9101 --name local \
	  --ttft-ms 110 --tokens-per-sec 70 --max-concurrency 64 > .local/mock-local.log 2>&1 & echo $$! > .local/mock-local.pid
	@PYTHONPATH=.:src .venv/bin/python -m bench.mock_upstream --port 9102 --name hosted \
	  --ttft-ms 180 --tokens-per-sec 90 --max-concurrency 64 > .local/mock-hosted.log 2>&1 & echo $$! > .local/mock-hosted.pid
	@sleep 1; echo "mocks on 9101/9102"

gateway:
	GATEWAY_BACKENDS_FILE=config/bench.json \
	GATEWAY_REDIS_URL=redis://127.0.0.1:6390/0 \
	GATEWAY_EMBEDDING_PROVIDER=fastembed \
	GATEWAY_ADMIN_TOKEN=dev-admin-token \
	GATEWAY_CACHE_THRESHOLD=0.84 \
	GATEWAY_CACHE_MARGIN=0.0 \
	GATEWAY_EMBED_BATCH_MAX=6 \
	GATEWAY_EMBED_BATCH_WINDOW_MS=4 \
	GATEWAY_LOG_LEVEL=WARNING \
	GATEWAY_LOG_FORMAT=json \
	.venv/bin/python -m uvicorn gateway.asgi:app --app-dir src --port 8080 --log-level warning & \
	echo $$! > .local/gateway.pid
	@sleep 4; curl -s -m 3 http://127.0.0.1:8080/readyz; echo

stack: redis mocks gateway

stack-down:
	@-kill $$(cat .local/gateway.pid 2>/dev/null) 2>/dev/null || true
	@-kill $$(cat .local/mock-local.pid 2>/dev/null) 2>/dev/null || true
	@-kill $$(cat .local/mock-hosted.pid 2>/dev/null) 2>/dev/null || true
	@-kill $$(cat .local/redis.pid 2>/dev/null) 2>/dev/null || true
	@-lsof -ti tcp:8080,9101,9102 | xargs kill 2>/dev/null || true
	@echo "stack down"

bench:
	PYTHONPATH=src:. .venv/bin/python -m bench.run_experiment --out bench/results --reps 3

sweep:
	PYTHONPATH=src:. .venv/bin/python -m bench.threshold_sweep

demo:
	bash scripts/demo.sh

smoke:
	bash scripts/smoke.sh

paper-cache-safety:
	bash scripts/paper_cache_safety.sh

paper-fuzz:
	bash scripts/paper_fuzz.sh

paper-mutation:
	bash scripts/paper_mutation.sh

paper-zipf:
	bash scripts/paper_zipf.sh

paper-faults:
	bash scripts/paper_faults.sh

paper-kind:
	bash scripts/paper_kind.sh

paper-models:
	bash scripts/paper_models.sh

paper-verify:
	bash scripts/paper_verify.sh

paper-gptcache:
	bash scripts/paper_gptcache.sh

paper-lmsys:
	bash scripts/paper_lmsys.sh

paper-judge:
	bash scripts/paper_judge.sh

clean:
	rm -rf .pytest_cache .ruff_cache **/__pycache__

embedder:
	@mkdir -p .local
	@.venv/bin/python services/embedding/main.py --port 8100 > .local/embedding.log 2>&1 & echo $$! > .local/embedding.pid
	@sleep 3; curl -s -m 3 http://127.0.0.1:8100/readyz; echo

embed-bench:
	PYTHONPATH=src:. .venv/bin/python bench/embed_bench.py --url http://127.0.0.1:8100

multi:
	PYTHONPATH=src:. .venv/bin/python bench/multi_instance.py --instances 2

calibrate:
	PYTHONPATH=src:. .venv/bin/python bench/evaluate_cache.py

real-bench:
	bash scripts/real_bench.sh

k8s-apply:
	kubectl apply -k deploy/k8s

aws-up:
	bash scripts/eks_up.sh

aws-deploy:
	bash scripts/deploy_eks.sh

aws-down:
	FORCE=$(FORCE) bash scripts/eks_down.sh
