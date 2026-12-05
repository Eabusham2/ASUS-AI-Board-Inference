# Bonsai v7.2.3: model weights locked in RAM (--load-mode mmap+mlock), model RAM/swap reporting,
# optional NPU with a short timeout. Builds on the existing local v7.2.2 image.
# No GGUF, chats, NPU models or volumes are touched.
FROM bonsai2-prism-guarded-arm64:v7.2.2-swap-aware
USER root
COPY apply_model_in_ram_v723.py /tmp/apply_model_in_ram_v723.py
RUN /usr/bin/python3 /tmp/apply_model_in_ram_v723.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/pin_store.py \
 && /usr/bin/python3 -c "from pathlib import Path; s=Path('/app/supervisor.py').read_text(); assert 'mmap+mlock' in s and \"STATE['mlock_args']\" in s and 'timeout=NPU_TIMEOUT' in s; print('Model-in-RAM patch verified')" \
 && rm /tmp/apply_model_in_ram_v723.py
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.3-model-in-ram"
