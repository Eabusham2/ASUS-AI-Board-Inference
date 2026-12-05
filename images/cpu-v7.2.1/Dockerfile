# Bonsai v7.2.1 hotfix: builds on the user's existing local v7.1 image.
# No GGUF, chats, NPU models or persistent volumes are touched.
FROM bonsai2-prism-guarded-arm64:v7.1-pin4
USER root
COPY apply_prism_v721.py /tmp/apply_prism_v721.py
RUN /usr/bin/python3 /tmp/apply_prism_v721.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/pin_store.py \
 && /usr/bin/python3 -c "from pathlib import Path; a=Path('/app/static/app.js').read_text(); assert 'BONSAI_PRISM_V72' in a; assert 'setThinkingLock(false)' in a; assert '...__prismRequestSettings' in a; print('Thinking/output patch verified')" \
 && /usr/bin/python3 -c "from pathlib import Path; a=Path('/app/authchat.py').read_text(); assert 'REMOTE_HTTP_ENABLE' in a and '7.2.1-prism-thinking-http-hotfix' in a; print('HTTP version patch verified')"
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.1-prism-thinking-http-hotfix"
