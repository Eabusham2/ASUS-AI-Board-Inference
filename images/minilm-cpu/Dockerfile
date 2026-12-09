# Reuse the *exact* note reader, not the native runtime or any existing NPU vectors.
FROM bonsai-minilm-synap-arm64:v4.1-swap-aware AS notes
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TOKENIZERS_PARALLELISM=false OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 HF_HUB_OFFLINE=1
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libstdc++6 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --only-binary=:all: 'numpy==1.26.4' 'onnxruntime==1.20.1' 'tokenizers==0.21.4'
ARG MODEL_REV=1110a243fdf4706b3f48f1d95db1a4f5529b4d41
RUN mkdir -p /opt/minilm && cd /opt/minilm && python -c "import urllib.request as u; base='https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/${MODEL_REV}/'; [(u.urlretrieve(base+src,dst)) for src,dst in [('onnx/model_qint8_arm64.onnx','minilm.onnx'),('tokenizer.json','tokenizer.json'),('README.md','MODEL_CARD.md')]]" \
 && cp /usr/share/common-licenses/Apache-2.0 LICENSE \
 && echo '4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474  minilm.onnx' | sha256sum -c - \
 && echo 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037  tokenizer.json' | sha256sum -c -
COPY --from=notes /app/npu_worker.py /app/notes_reader.py
COPY infer.py worker.py verify_artifacts.py /app/
USER 1001:1001
ENTRYPOINT ["python", "/app/worker.py"]
LABEL org.opencontainers.image.version="1.0-minilm-int8"
