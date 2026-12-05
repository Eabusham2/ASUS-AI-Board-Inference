# Synaptics vendor reference image bundles target-compatible NPU runtime components.
# This SDK tag has to match ASUS's actual AI Board SDK. If incompatible, worker
# reports an error rather than substituting CPU embeddings.
ARG ASTRA_IMAGE=ghcr.io/aduggan-syna/astra_dev:kirkstone_5.15_v1.8.0
FROM --platform=linux/arm64 ${ASTRA_IMAGE}
USER root
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-venv ca-certificates curl && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir \
    'numpy==1.26.4' 'tokenizers==0.21.4' 'synap-python==0.9.0'
RUN mkdir -p /opt/npu && \
    curl -fSL --retry 3 --retry-delay 2 \
     'https://github.com/synaptics-astra-demos/on-device-assistant/releases/download/models-v1/all-MiniLM-L6-v2-quantized.synap' \
      -o /opt/npu/model_quantized.synap && \
    curl -fSL --retry 3 --retry-delay 2 \
      'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/tokenizer.json' \
      -o /opt/npu/tokenizer.json && \
    test -s /opt/npu/model_quantized.synap && test -s /opt/npu/tokenizer.json
COPY npu_worker.py /app/npu_worker.py
RUN mkdir -p /data /app && chown -R 1001:1001 /data /app
USER 1001:1001
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["/opt/venv/bin/python", "/app/npu_worker.py"]
