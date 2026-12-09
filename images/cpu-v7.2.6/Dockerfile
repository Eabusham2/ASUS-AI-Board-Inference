# Incremental controls; retain the verified PrismML runtime and memory fixes.
FROM bonsai2-prism-guarded-arm64:v7.2.5-mtp-settings
USER root
COPY apply_controls_v726.py mtp_benchmark.py benchmark_ui.js benchmark_ui.html benchmark_ui.css \
     emergency.py emergency_patch.py emergency_ui.js emergency_ui.html \
     npu_settings.py npu_patch.py npu_ui.js npu_ui.html /tmp/controls-v726/
RUN /usr/bin/python3 /tmp/controls-v726/apply_controls_v726.py /app \
 && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/mtp_benchmark.py /app/emergency.py /app/npu_settings.py \
 && rm -r /tmp/controls-v726
USER 10001:10001
LABEL org.opencontainers.image.version="7.2.6-speed-controls"
