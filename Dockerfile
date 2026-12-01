FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN pip install --no-cache-dir \
    "fastapi>=0.115" "uvicorn[standard]>=0.32" "httpx>=0.27" "redis>=5.2" \
    "prometheus-client>=0.21" "pydantic>=2.9" "orjson>=3.10" "numpy>=1.26" \
    "fastembed>=0.4"
COPY src ./src
COPY config ./config
COPY bench/mock_upstream.py ./bench/mock_upstream.py
COPY bench/__init__.py ./bench/__init__.py
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "gateway.asgi:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8080"]
