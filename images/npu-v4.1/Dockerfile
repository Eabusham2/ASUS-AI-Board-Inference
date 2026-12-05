# MiniLM SyNAP NPU v4.1: memory checks count swap (zram + swap file) as well as free RAM.
# Builds on the existing local v4 image. No NPU model, tokenizer or /data state is touched.
FROM bonsai-minilm-synap-arm64:v4
USER root
COPY apply_swap_npu_v41.py /tmp/apply_swap_npu_v41.py
RUN /opt/venv/bin/python /tmp/apply_swap_npu_v41.py /app/npu_worker.py \
 && /opt/venv/bin/python -c "import ast; from pathlib import Path; s=Path('/app/npu_worker.py').read_text(); ast.parse(s); assert 'NPU_COUNT_SWAP' in s; print('NPU swap-aware checks verified')" \
 && rm /tmp/apply_swap_npu_v41.py
USER 1001:1001
LABEL org.opencontainers.image.version="4.1-swap-aware"
