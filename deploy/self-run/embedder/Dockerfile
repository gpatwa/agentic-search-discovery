# The self-run embedder: scripts/local_model/server.py (Arctic Embed 2.0 medium, pinned to one Hugging Face commit) in
# a CPU-only container. Built by deploy/self-run/compose.hybrid.yaml with scripts/local_model as the build context.
# The weights are not in the image: the first start downloads them (about 1.2 GB) into the embedder_models volume, and
# later starts run with Hugging Face offline mode on (see entrypoint.sh).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/models \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false

# CPU-only PyTorch from the PyTorch index first, so the pinned sentence-transformers stack does not pull CUDA wheels;
# then the rest of the pinned requirements from PyPI.
COPY requirements.txt /tmp/requirements.txt
RUN TORCH="$(grep -E '^torch==' /tmp/requirements.txt)" \
    && pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "$TORCH" \
    && pip install --no-cache-dir -r /tmp/requirements.txt

RUN groupadd -r embedder && useradd -r -g embedder -u 1000 -d /models embedder \
    && mkdir -p /models /app && chown embedder:embedder /models

COPY server.py /app/server.py
COPY --chmod=755 entrypoint.sh /app/entrypoint.sh

USER embedder
WORKDIR /app
EXPOSE 11435
HEALTHCHECK --interval=10s --timeout=5s --start-period=30m --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:11435/health')" || exit 1
ENTRYPOINT ["/app/entrypoint.sh"]
