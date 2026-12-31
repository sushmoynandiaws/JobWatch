# Multi-stage production Dockerfile for JobWatch BD (Render Free 512 MB + Neon/Supabase Postgres)

FROM node:24-bookworm-slim AS web-build
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM node:24-bookworm-slim AS ocr-build
WORKDIR /src/ocr
COPY ocr/package.json ocr/package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev \
  && mkdir -p node_modules/.tessdata \
  && cp node_modules/@tesseract.js-data/ben/4.0.0_best_int/ben.traineddata.gz node_modules/.tessdata/ \
  && cp node_modules/@tesseract.js-data/eng/4.0.0_best_int/eng.traineddata.gz node_modules/.tessdata/
COPY ocr/read.cjs ./

FROM python:3.13-slim-bookworm AS runtime
WORKDIR /app

# Minimal runtime libs for Node binary, PDFium, and HTTPS TLS certificates
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
  && rm -rf /var/lib/apt/lists/*

# Pinned uv matching uv.lock revision and Node 24 binary for local Bangla+English OCR
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
COPY --from=ocr-build /usr/local/bin/node /usr/local/bin/node

# Install locked Python runtime dependencies (no dev tools)
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Copy application code, compiled React frontend, and offline OCR runtime
COPY app/ ./app/
COPY --from=web-build /src/web/dist ./web/dist
COPY --from=ocr-build /src/ocr ./ocr

# Run as unprivileged user with writable data directory (used for OCR digest cache & local fallback)
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
  && mkdir -p /app/data \
  && chown -R appuser:appuser /app/data /app/ocr/node_modules/.tessdata

USER appuser

# Safe Render Free 512 MB defaults (override in Render Environment Variables as needed)
ENV PYTHONUNBUFFERED=1 \
    PORT=10000 \
    JOB_SEMANTIC=0 \
    JOB_AI_PROVIDER=off \
    SYNC_MINUTES=30

EXPOSE 10000

# Keep single Uvicorn process so in-process schedulers and Telegram polling do not duplicate work
CMD ["sh", "-c", "exec uv run --locked --no-dev --no-sync uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --proxy-headers --forwarded-allow-ips='*'"]
