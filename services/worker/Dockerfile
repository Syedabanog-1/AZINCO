# syntax=docker/dockerfile:1
# AZINCO worker image. Build context = repository root.
#   runtime - ingestion worker (Step 1.8b; the model is [MOCK])
#   dev     - runtime + tests/lint (used by the `worker-test` compose service)

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10
WORKDIR /app
RUN groupadd --system --gid 10001 azinco \
 && useradd --system --uid 10001 --gid azinco --no-create-home --shell /usr/sbin/nologin azinco
COPY services/worker/pyproject.toml services/worker/README.md ./
COPY services/worker/azinco_worker ./azinco_worker

FROM base AS runtime
# OCR for the ingestion worker (ADR-0010: English pages; Urdu waits for DEC-09).
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*
RUN --mount=type=cache,target=/root/.cache/pip pip install .
USER azinco
CMD ["python", "-m", "azinco_worker.ingestion.service"]

FROM base AS dev
# OCR trial (DEC-09): Tesseract + English and Urdu data in the test image only, not in runtime.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-urd \
 && rm -rf /var/lib/apt/lists/*
RUN --mount=type=cache,target=/root/.cache/pip pip install ".[dev]"
COPY services/worker/tests ./tests
# Golden sets + accepted baselines (synthetic only); the regression test runs against them.
COPY goldens ./goldens
ENV AZINCO_GOLDENS_DIR=/app/goldens
USER azinco
ENV MYPY_CACHE_DIR=/tmp/.mypy_cache
CMD ["sh", "-c", "pytest -p no:cacheprovider tests && mypy && ruff check --no-cache . && echo WORKER-TESTS-OK"]
