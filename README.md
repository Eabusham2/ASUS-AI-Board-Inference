# ASUS-AI-Board-Infrencd

Bonsai 4B v7.2.1 deployment checkpoint for the ASUS AI Board (ARM64), with MiniLM SyNAP NPU support.

`compose.yaml` preserves the supplied latest Portainer configuration, including `BONSAI_MIN_START_MB: '1200'`, 65,536-token context, and all existing persistent volume names. Use the existing `BONSAI_API_KEY` in Portainer; do not commit the secret. `BONSAI_REMOTE_PORT` is optional.

Requires the existing local images `bonsai2-prism-guarded-arm64:v7.2.1-prism-toggle-http` and `bonsai-minilm-synap-arm64:v4`, `/dev/synap`, the existing external model volume, and the configured LAN address. This checkpoint contains deployment configuration, not the image binaries, model weights, or runtime source.

Redeploy using the existing Portainer stack and persistent volumes. Do not delete the volumes. The remote HTTP listener is unencrypted; do not expose it directly to the WAN. Prefer private VPN access.
