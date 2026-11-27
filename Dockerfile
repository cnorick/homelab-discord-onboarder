FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

FROM base AS test
COPY config.yaml.example ./
COPY tests ./tests
RUN pip install --no-cache-dir ".[dev]" && \
    ruff check src tests && \
    pytest -v

FROM base AS runtime
RUN pip install --no-cache-dir . && \
    useradd --create-home --shell /bin/bash botuser && \
    mkdir -p /app/data && \
    chown -R botuser:botuser /app

USER botuser

CMD ["homelab-onboarder"]
