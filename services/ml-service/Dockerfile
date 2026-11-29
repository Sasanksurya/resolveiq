# ml-service image: /classify, /embed, /rerank. Build context = repo root.
#
# CPU-only torch: the lock file pins CUDA builds of torch for local GPU training,
# which the container never uses (~5 GB). We install the same torch version from
# PyTorch's CPU index and every other locked dependency unchanged.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ARG TORCH_VERSION=2.15.0
ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/cache/hf \
    MLFLOW_DISABLE_AGENT_HINT=1

# Same layout as the repo, so ml_service/labels.py finds /srv/config/category_map.yaml.
WORKDIR /srv/services/ml-service

COPY services/ml-service/pyproject.toml services/ml-service/uv.lock services/ml-service/.python-version ./
RUN uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/req.txt \
 && grep -v -E '^(torch|triton|nvidia-|cuda-)' /tmp/req.txt > /tmp/req-cpu.txt \
 && uv venv /opt/venv \
 && uv pip install --python /opt/venv "torch==${TORCH_VERSION}" --index-url https://download.pytorch.org/whl/cpu \
 && uv pip install --python /opt/venv -r /tmp/req-cpu.txt \
 && rm /tmp/req*.txt

COPY config /srv/config
COPY services/ml-service/ml_service ./ml_service

# The registered model is mounted read-only at ./artifacts (see docker-compose.yml).
RUN useradd --system --uid 10001 appuser && mkdir -p /cache/hf && chown appuser /cache/hf
USER appuser

EXPOSE 8000
# Loading MiniLM and the cross-encoder at startup takes ~40 s (longer on first run: download).
HEALTHCHECK --interval=10s --timeout=5s --start-period=180s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "ml_service.api:app", "--host", "0.0.0.0", "--port", "8000"]
