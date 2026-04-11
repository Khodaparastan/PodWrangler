# ── Stage 1: build / install dependencies ────────────────────────────────────
FROM python:3.13-slim AS builder

WORKDIR /app

# Install Poetry (used only to export requirements)
RUN pip install --no-cache-dir poetry==1.8.5

COPY pyproject.toml poetry.lock* ./

# Export runtime deps to a plain requirements file (no dev extras)
RUN poetry export --without dev --without-hashes -f requirements.txt -o requirements.txt

# ── Stage 2: runtime image ────────────────────────────────────────────────────
FROM python:3.13-slim AS runtime

LABEL org.opencontainers.image.title="PodWrangler API" \
      org.opencontainers.image.description="Async pod management REST API" \
      org.opencontainers.image.version="0.1.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PODWRANGLER_API_HOST=0.0.0.0 \
    PODWRANGLER_API_PORT=8000

WORKDIR /app

# Install runtime Python deps from the exported requirements
COPY --from=builder /app/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source (src layout)
COPY src/ ./src/
ENV PYTHONPATH=/app/src

# Create a non-root user
RUN addgroup --system podwrangler && \
    adduser  --system --ingroup podwrangler --no-create-home podwrangler && \
    mkdir -p /data && chown podwrangler:podwrangler /data

USER podwrangler

# SQLite database lives in /data (mount a volume here for persistence)
ENV PODWRANGLER_DATABASE_URL=sqlite+aiosqlite:////data/pods.db

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["python", "-m", "uvicorn", "api.app:create_app", "--factory", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1"]
