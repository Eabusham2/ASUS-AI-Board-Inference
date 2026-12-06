# Bonsai v7.2.4: the KV cache grows as it is used (up to 65,536 tokens) instead of
# claiming all of its RAM up front. Builds on the existing local v7.2.3 image.
# No GGUF, chats, NPU models or volumes are touched.

# Small build stage: compiles lazy_kv_clear.c for this board (needs internet once).
FROM --platform=linux/arm64 ubuntu:24.04 AS lazykv
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY lazy_kv_clear.c /src/lazy_kv_clear.c
RUN gcc -O2 -Wall -Wextra -Werror -shared -fPIC -o /src/liblazykv.so /src/lazy_kv_clear.c -ldl

FROM bonsai2-prism-guarded-arm64:v7.2.3-model-in-ram
USER root
COPY --from=lazykv /src/liblazykv.so /opt/lazykv/liblazykv.so
COPY apply_lazy_kv_v724.py /tmp/apply_lazy_kv_v724.py
RUN chmod 0755 /opt/lazykv /opt/lazykv/liblazykv.so \
 && /usr/bin/python3 /tmp/apply_lazy_kv_v724.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/pin_store.py \
 && LD_PRELOAD=/opt/lazykv/liblazykv.so /usr/bin/true \
 && /usr/bin/python3 -c "from pathlib import Path; s=Path('/app/supervisor.py').read_text(); assert 'BONSAI_LAZY_KV' in s and \"env['LD_PRELOAD']\" in s; print('Lazy KV patch verified')" \
 && rm /tmp/apply_lazy_kv_v724.py
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.4-lazy-kv"
