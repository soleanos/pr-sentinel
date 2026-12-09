FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE ./
COPY pr_sentinel/ ./pr_sentinel/

RUN pip install --no-cache-dir ".[all]" \
    && useradd --create-home --shell /bin/bash appuser

USER appuser

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1

EXPOSE 8000

CMD ["pr-sentinel", "webhook"]
