# Incremental update; keep v7.2.4's runtime, memory guard and lazy KV cache.
FROM bonsai2-prism-guarded-arm64:v7.2.4-lazy-kv
USER root
COPY apply_mtp_v725.py mtp_settings.py mtp_ui.js mtp_ui.html /tmp/mtp-v725/
RUN /usr/bin/python3 /tmp/mtp-v725/apply_mtp_v725.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/mtp_settings.py \
 && cd /app && /usr/bin/python3 -c "import subprocess, supervisor as s; r=subprocess.run([s.get_server_binary(), '--help'], env=s.prism_env(), capture_output=True, text=True, check=True); flags=['--spec-type', '--spec-draft-n-max', '--spec-draft-n-min', '--spec-draft-p-min', '--spec-draft-sampling']; assert all(f in r.stdout+r.stderr for f in flags), 'Pinned runtime lacks required MTP flags'" \
 && rm -r /tmp/mtp-v725
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.5-mtp-settings"
