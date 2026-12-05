# PrismML's documented arm64 CPU release; no SyNAP NPU offload is claimed.
FROM --platform=linux/arm64 ubuntu:24.04
ARG PRISM_TAG=prism-b12128-d7b2896
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl tar libgomp1 libstdc++6 libgcc-s1 libcurl4t64 openssl python3 libpython3-stdlib \
    && rm -rf /var/lib/apt/lists/*
RUN set -eux; \
    url="https://github.com/PrismML-Eng/llama.cpp/releases/download/${PRISM_TAG}/llama-${PRISM_TAG}-bin-ubuntu-arm64.tar.gz"; \
    mkdir -p /opt/prism; \
    curl -fsSL --retry 3 --retry-delay 3 "$url" -o /tmp/prism.tar.gz; \
    tar -xzf /tmp/prism.tar.gz -C /opt/prism; \
    rm /tmp/prism.tar.gz; \
    test -n "$(find /opt/prism -type f -name llama-server -print -quit)"; \
    find /opt/prism -type f -name llama-server -exec chmod 755 {} \;
COPY supervisor.py /app/supervisor.py
COPY authchat.py /app/authchat.py
COPY pin_store.py /app/pin_store.py
COPY static /app/static
RUN mkdir -p /state && chown 10001:10001 /state
# Fail the BUILD (not the live service) if Python stdlib is incomplete.
RUN /usr/bin/python3 -c "import http.client, http.server, http.cookies, urllib.request, urllib.error, urllib.parse, ssl, json, subprocess, threading, hashlib, hmac, secrets, uuid; print('PYTHON STDLIB OK')" \
    && /usr/bin/python3 -c "import ast; ast.parse(open('/app/supervisor.py', encoding='utf-8').read()); print('SUPERVISOR SYNTAX OK')"
USER 10001:10001
EXPOSE 8080 8443
LABEL org.opencontainers.image.version="7.0.0-fullchat-https" \
      org.opencontainers.image.description="Bonsai 4B full chat, PIN, streaming metrics, direct high-port HTTPS"
RUN grep -q '7.0.0-fullchat-https' /app/authchat.py \
    && grep -q 'id="settings-screen"' /app/static/index.html \
    && grep -q 'id="chat-screen"' /app/static/index.html \
    && /usr/bin/python3 -c "import sys; sys.path.insert(0,'/app'); import authchat; assert authchat.APP_VERSION == '7.0.0-fullchat-https'; print('BONSAI V7 HTTPS CHAT VERIFIED')"
ENTRYPOINT ["/usr/bin/python3", "/app/authchat.py"]
