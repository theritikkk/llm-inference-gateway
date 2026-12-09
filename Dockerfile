# Gateway image. Dependencies come from pyproject.toml + uv.lock, so the image
# and the dev environment can never drift apart.
FROM python:3.12-slim

RUN pip install --no-cache-dir "uv>=0.11,<0.12"
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/src:/app
WORKDIR /app

# Install locked dependencies first so code edits do not bust this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra embeddings --no-install-project

COPY src ./src
COPY config ./config
COPY bench/__init__.py bench/mock_upstream.py ./bench/

RUN useradd --system --uid 10001 --home-dir /app gateway \
    && mkdir -p /app/.cache && chown -R gateway /app/.cache
ENV HOME=/app FASTEMBED_CACHE_PATH=/app/.cache/fastembed
USER 10001

EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
CMD ["uvicorn", "gateway.asgi:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8080"]
