# ml-service image: /classify, /embed, /rerank. Build context = repo root.
#
# CPU-only torch: the lock file pins CUDA builds of torch for local GPU training,
# which the container never uses (~5 GB). We install the same torch version from
# PyTorch's CPU index and every other locked dependency unchanged.
#
# BAKE_MODELS=1 (Kubernetes, via scripts/k8s_build.sh) copies the registered classifier and
# the Hugging Face cache (MiniLM + cross-encoder) from deploy/build/ into the image, so a pod
# starts without a volume or a download. BAKE_MODELS=0 (compose) mounts them instead.

# ---- build ----
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ARG TORCH_VERSION=2.15.0
ENV UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1 UV_LINK_MODE=copy
WORKDIR /srv/services/ml-service
COPY services/ml-service/pyproject.toml services/ml-service/uv.lock services/ml-service/.python-version ./
RUN uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/req.txt \
 && grep -v -E '^(torch|triton|nvidia-|cuda-)' /tmp/req.txt > /tmp/req-cpu.txt \
 && uv venv /opt/venv \
 && uv pip install --python /opt/venv "torch==${TORCH_VERSION}" --index-url https://download.pytorch.org/whl/cpu \
 && uv pip install --python /opt/venv -r /tmp/req-cpu.txt
# Empty placeholders keep the COPY below valid when nothing is baked.
RUN mkdir -p /models/classifier /models/hf
COPY deploy/build/ /tmp/bake/
ARG BAKE_MODELS=0
RUN if [ "$BAKE_MODELS" = "1" ]; then cp -a /tmp/bake/model/. /models/classifier/ && cp -a /tmp/bake/hf/. /models/hf/; fi

# ---- runtime ----
FROM python:3.12-slim
ENV PATH="/opt/venv/bin:$PATH" VIRTUAL_ENV=/opt/venv PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/cache/hf MLFLOW_DISABLE_AGENT_HINT=1
RUN useradd --system --uid 10001 --no-create-home appuser
COPY --from=build /opt/venv /opt/venv
COPY --from=build --chown=10001 /models/hf /cache/hf
COPY --from=build /models/classifier /models/classifier
WORKDIR /srv/services/ml-service
# Same layout as the repo, so ml_service/labels.py finds /srv/config/category_map.yaml.
COPY config /srv/config
COPY services/ml-service/ml_service ./ml_service
USER 10001
EXPOSE 8000
# Loading MiniLM and the cross-encoder at startup takes ~40 s (longer on first run: download).
HEALTHCHECK --interval=10s --timeout=5s --start-period=180s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "ml_service.api:app", "--host", "0.0.0.0", "--port", "8000"]
