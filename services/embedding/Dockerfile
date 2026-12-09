# Standalone embedding service. Build from the repo root:
#   docker build -f services/embedding/Dockerfile .
FROM python:3.12-slim

RUN pip install --no-cache-dir "uv>=0.11,<0.12"
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra embeddings --no-install-project

COPY services/embedding/main.py ./main.py

RUN useradd --system --uid 10001 --home-dir /app embed \
    && mkdir -p /app/.cache && chown -R embed /app/.cache
ENV HOME=/app FASTEMBED_CACHE_PATH=/app/.cache/fastembed
USER 10001

EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/readyz', timeout=2)"]
CMD ["python", "main.py", "--host", "0.0.0.0", "--port", "8100"]
