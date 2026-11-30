# Gateway image: FastAPI + the riq_pipeline package (LangGraph, Presidio, spaCy) + riq_notify.
# The same image runs the pipeline-worker (`python -m app.worker`, see docker-compose.yml).
# Build context = repo root, because it needs services/pipeline-worker and config/.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# Same layout as the repo: riq_pipeline finds /srv/config/*.yaml, and the gateway's
# path dependency (../pipeline-worker) resolves.
WORKDIR /srv/services/gateway-api

COPY services/pipeline-worker/pyproject.toml services/pipeline-worker/uv.lock /srv/services/pipeline-worker/
COPY services/pipeline-worker/riq_pipeline /srv/services/pipeline-worker/riq_pipeline
COPY services/pipeline-worker/sql /srv/services/pipeline-worker/sql
COPY services/notification-service/pyproject.toml services/notification-service/uv.lock /srv/services/notification-service/
COPY services/notification-service/riq_notify /srv/services/notification-service/riq_notify
COPY services/gateway-api/pyproject.toml services/gateway-api/uv.lock services/gateway-api/.python-version ./
RUN uv sync --frozen --no-dev

COPY config /srv/config
COPY services/gateway-api/sql ./sql
COPY services/gateway-api/app ./app

RUN useradd --system --uid 10001 appuser
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=4s --start-period=30s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"

CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000"]
