FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.115" "uvicorn[standard]>=0.32" "httpx>=0.27" \
    "prometheus-client>=0.21" "pydantic>=2.9" "orjson>=3.10" "numpy>=1.26" \
    "fastembed>=0.4"

COPY services/embedding/main.py ./main.py

EXPOSE 8100
CMD ["python", "main.py", "--host", "0.0.0.0", "--port", "8100"]
