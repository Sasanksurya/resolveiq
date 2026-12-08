# Gateway image: FastAPI + riq_pipeline (LangGraph, Presidio, spaCy) + riq_notify.
# One image, three roles (same code, different command):
#   gateway-api           uvicorn app.server:app          (HTTP, /health)
#   pipeline-worker       python -m app.worker            (heartbeat file)
#   notification-service  python -m app.notifier_service  (heartbeat file)
# Build context = repo root (needs services/pipeline-worker, notification-service and config/).

# ---- build: resolve the locked dependencies into /opt/venv ----
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /srv/services/gateway-api
COPY services/pipeline-worker/pyproject.toml services/pipeline-worker/uv.lock /srv/services/pipeline-worker/
COPY services/pipeline-worker/riq_pipeline /srv/services/pipeline-worker/riq_pipeline
COPY services/pipeline-worker/sql /srv/services/pipeline-worker/sql
COPY services/notification-service/pyproject.toml services/notification-service/uv.lock /srv/services/notification-service/
COPY services/notification-service/riq_notify /srv/services/notification-service/riq_notify
COPY services/gateway-api/pyproject.toml services/gateway-api/uv.lock services/gateway-api/.python-version ./
# riq_pipeline and riq_notify stay editable installs (they find /srv/config by path),
# so the runtime stage copies their source folders next to the venv.
RUN uv sync --frozen --no-dev --no-install-project

# ---- runtime: no uv, no build files, non-root ----
FROM python:3.12-slim
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 --no-create-home appuser
COPY --from=build /opt/venv /opt/venv
# Same layout as the repo: riq_pipeline finds /srv/config/*.yaml; migrate finds the SQL files.
COPY config /srv/config
# Last evaluation run, shown on the console's Quality page
COPY eval/baseline.json eval/thresholds.yaml /srv/eval/
COPY --from=build /srv/services/pipeline-worker /srv/services/pipeline-worker
COPY --from=build /srv/services/notification-service /srv/services/notification-service
WORKDIR /srv/services/gateway-api
COPY services/gateway-api/sql ./sql
COPY services/gateway-api/app ./app
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=4s --start-period=30s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000"]
