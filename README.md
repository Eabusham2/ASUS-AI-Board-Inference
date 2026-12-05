# ASUS-AI-Board-Infrencd

Bonsai 4B inference on the ASUS AI Board (ARM64), with a MiniLM retrieval service using the SyNAP NPU.

**Latest deployment checkpoint:** [v7.2.1](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases/tag/v7.2.1).

This repository preserves the existing Portainer stack. It contains the deployment configuration, not the Docker image binaries, runtime source or model weights. Those must already be installed on the board.

## Configuration

| Setting | Value |
| --- | --- |
| Bonsai image | `bonsai2-prism-guarded-arm64:v7.2.1-prism-toggle-http` |
| NPU image | `bonsai-minilm-synap-arm64:v4` |
| Context | 65,536 tokens |
| Minimum available memory to start Bonsai | 2,100 MB |
| Emergency available-memory threshold | 350 MB |
| Emergency memory-used threshold | 95% |
| Bonsai / NPU container memory limits | 2400m / 400m |
| Bonsai threads | 3 |
| Bonsai / NPU idle timers | 120 s / 10 s |
| NPU required | Yes |

The supplied v7.2.1 checkpoint identifies v7.1 source compatibility fixes, PrismML sampling and the Thinking tick. The existing configuration is otherwise retained.

**Keep `BONSAI_MIN_START_MB` at `'2100'` with the 65,536-token context.** Lowering it to `'1200'` makes Bonsai exit at startup with `Unsafe model memory thresholds` and restart in a loop: Portainer shows it as running, but it has no IP address and port 18080 never opens.

## Prerequisites

- ASUS AI Board running ARM64 Docker and Portainer, with `/dev/synap` available.
- Both local Docker images listed above.
- Existing model, chat/auth and NPU data volumes (listed below).
- The existing `BONSAI_API_KEY` stack environment variable. Keep the actual secret out of GitHub.
- The configured host LAN IP must be present on the Docker host.

Optional read-only checks on the Docker host:

```sh
docker image inspect bonsai2-prism-guarded-arm64:v7.2.1-prism-toggle-http
docker image inspect bonsai-minilm-synap-arm64:v4
docker volume inspect asus_bonsai_models_local asus_bonsai_npu_notes asus_bonsai_chat_auth
ls -l /dev/synap
```

## Update the existing Portainer stack

1. Download [the release](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases/tag/v7.2.1) source ZIP and extract `compose.yaml`, or open [compose.yaml](compose.yaml) directly in this repository.
2. In Portainer, open the existing Bonsai stack and save a copy of its current YAML and environment settings privately. Back up persistent data before making changes.
3. Replace the stack editor contents with the downloaded Compose YAML. Keep the existing stack name and `BONSAI_API_KEY`. Keep the existing `BONSAI_REMOTE_PORT` override if one was set.
4. Update/redeploy the stack. Do not enable image re-pulling: these are local image tags. Do not remove or recreate volumes.
5. Check both container statuses and logs in Portainer. Open the LAN web interface and verify a chat request and retrieval with the existing data.

A fresh installation cannot be completed from this repository alone without the two images and model files.

## Access

| Listener | URL |
| --- | --- |
| Primary LAN interface | http://192.168.50.133:18080 |
| Secondary HTTP interface (default port) | http://192.168.50.133:58437 |

The secondary port can be overridden with `BONSAI_REMOTE_PORT`. These are configured addresses, not externally verified live endpoints.

**Security:** Both listeners use unencrypted HTTP. Keep them on a trusted private network, do not forward either port to the internet, and use a private VPN or an appropriately secured HTTPS proxy for remote access. The API key and session cookies may be intercepted over untrusted plaintext connections. The release does not change router settings.

## Persistent storage

| Docker volume | Mount | Purpose |
| --- | --- | --- |
| `asus_bonsai_models_local` | `/models` (read-only) | Existing model files |
| `asus_bonsai_npu_notes` | `/data` | NPU retrieval state |
| `asus_bonsai_chat_auth` | `/state` | Chat and authentication state |

All original volume names are retained. Never use `docker compose down -v` or delete these volumes as part of an update.

## Recovery

If redeployment fails, inspect the container logs and confirm the local image tags, existing volumes, device mapping, host IP and stack environment variables. Restore the saved previous YAML and environment settings if necessary; do not delete data to resolve a startup issue.

The 2,100 MB setting is a startup guard, not a guarantee that a full-context request fits in memory. Actual memory use and runtime functionality must be verified on the board.
