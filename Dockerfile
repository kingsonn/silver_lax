# syntax=docker/dockerfile:1
FROM node:20-slim AS frontend

WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install -r requirements.txt

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"
RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app app
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY db ./db
COPY --from=frontend /web/dist ./frontend/dist
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Frame catalog pipeline image (extract try-on cutouts + measurements for every SKU):
#   docker compose run --rm frames
FROM runtime AS frames
USER root
COPY requirements-frames.txt .
RUN pip install -r requirements-frames.txt \
    && mkdir -p /app/.cache /app/frontend/public/frames \
    && chown -R app:app /app/.cache /app/frontend/public/frames
USER app
CMD ["python", "db/build_frame_catalog.py", "--workers", "4"]
