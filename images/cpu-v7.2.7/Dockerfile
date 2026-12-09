FROM bonsai2-prism-guarded-arm64:v7.2.6-speed-controls
USER root
COPY apply_fallback.py retrieval.py /tmp/fallback-v727/
RUN /usr/bin/python3 /tmp/fallback-v727/apply_fallback.py /app \
 && /usr/bin/python3 -m py_compile /app/retrieval.py /app/supervisor.py /app/authchat.py \
 && rm -r /tmp/fallback-v727
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.7-cpu-retrieval"
