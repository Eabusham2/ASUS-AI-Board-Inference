# Lightweight patch built on your existing, locally built v7 image.
FROM bonsai2-prism-guarded-arm64:v7-fullchat-https
USER root
COPY pin_store.py /app/pin_store.py
COPY authchat.py /app/authchat.py
COPY static/index.html /app/static/index.html
RUN /usr/bin/python3 -c "import ast; from pathlib import Path; [ast.parse(Path('/app/'+p).read_text()) for p in ('pin_store.py','authchat.py')]; print('PIN4 HOTFIX PYTHON OK')" \
 && grep -Fq 'minlength="4"' /app/static/index.html
USER 10001:10001
LABEL org.opencontainers.image.version="7.1.0-pin4"
