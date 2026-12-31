# Verified with docker buildx imagetools inspect; multi-platform official image.
FROM python:3.11.17-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS base

# Opt-in target for inspecting exactly what .dockerignore sends to the builder.
FROM base AS context-audit
WORKDIR /context
COPY . .
CMD ["python", "-c", "from pathlib import Path; print(*sorted(str(p) for p in Path('.').rglob('*') if p.is_file()), sep=chr(10))"]

FROM base AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    RUNTIME_DB_PATH=/data/runtime/runtime.sqlite \
    ANALYSIS_EXECUTION_MODE=disabled \
    DEMO_MODE=false \
    SYNTHETIC_DEMO_MODE=false
WORKDIR /app
COPY requirements.lock pyproject.toml README.md ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.lock
COPY app/ ./app/
RUN python -m pip install --no-cache-dir --no-deps --no-build-isolation . \
    && python -m pip check \
    && python -c "import sqlite3; c = sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE probe USING fts5(text)'); c.close()" \
    && groupadd --gid 10001 backend \
    && useradd --uid 10001 --gid backend --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin backend \
    && mkdir -p /data/runtime /data/catalog \
    && chown 10001:10001 /data/runtime \
    && chmod 0700 /data/runtime
USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3); assert r.status == 200"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
