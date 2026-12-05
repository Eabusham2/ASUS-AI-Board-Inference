# Bonsai v7.2.2: memory guards count swap (zram + swap file) as well as free RAM.
# Builds on the existing local v7.2.1 image. No GGUF, chats, NPU models or volumes are touched.
FROM bonsai2-prism-guarded-arm64:v7.2.1-prism-toggle-http
USER root
COPY apply_swap_v722.py /tmp/apply_swap_v722.py
RUN /usr/bin/python3 /tmp/apply_swap_v722.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/pin_store.py \
 && /usr/bin/python3 -c "from pathlib import Path; s=Path('/app/supervisor.py').read_text(); assert 'BONSAI_COUNT_SWAP' in s and \"mem['usable_mib'] < START_MIN\" in s; print('Swap-aware guard verified')" \
 && rm /tmp/apply_swap_v722.py
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.2-swap-aware-guard"
