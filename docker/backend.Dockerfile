FROM python:3.13.3-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY constraints.txt requirements.txt requirements-provider.txt ./
RUN pip install --upgrade pip && \
    pip install -c constraints.txt -r requirements.txt -r requirements-provider.txt


FROM python:3.13.3-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_ENV=production \
    BACKEND_HOST=0.0.0.0 \
    BACKEND_PORT=8787

WORKDIR /app

RUN groupadd --system --gid 10001 paymentops && \
    useradd --system --uid 10001 --gid paymentops --create-home --home-dir /home/paymentops paymentops

COPY --from=builder /opt/venv /opt/venv
COPY alembic.ini ./
COPY backend/app ./backend/app
COPY backend/migrations ./backend/migrations
COPY scripts/migrate_sqlite_to_postgres.py ./scripts/migrate_sqlite_to_postgres.py

RUN chown -R paymentops:paymentops /app

USER paymentops

EXPOSE 8787
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health/live', timeout=3)"

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8787", "--proxy-headers", "--forwarded-allow-ips=*"]
