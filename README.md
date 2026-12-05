# ASUS-AI-Board-Infrencd

Bonsai 4B inference on the ASUS AI Board (ARM64), with a MiniLM retrieval service using the SyNAP NPU.

**Latest configuration-only checkpoint (not a complete image release):** [v7.2.1](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases/tag/v7.2.1).

This repository preserves the existing Portainer stack. Original Docker build contexts are currently pending restoration from the November 14, 2026 archives. The ARM64 build/release workflow is committed, but cannot publish until the original source chain is present. Model weights remain external.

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


## Rebuild both images and publish a release

**Source restoration is required first.** Do not substitute a generic llama.cpp runtime or a simulated NPU service for the original implementation.

The original archives are:
- `bonsai_v721_build_fix_bundle.zip` / `bonsai4b_cpu_v7_2_1_prism_http_fix.tar` (final CPU patch).
- `bonsai4b_v7_pin4_hotfix_bundle.zip` (v7.1 PIN4 base patch).
- `bonsai4b_v7_fullchat_https_bundle.zip` (v7 base patch).
- `bonsai4b_v5_pinchat_bundle.zip` and `bonsai4b_v4_python_stdlib_hotfix.zip` (earlier contexts; inspect the actual Dockerfile dependencies).
- `bonsai4b_guarded_v4_npu_bundle.zip` (CPU and NPU v4 contexts).
- Earlier v3/v2/original bundles if required by the recovered Dockerfiles.

Restore the complete extracted Docker build contexts into `images/` and create `images/build-order.txt` in dependency order, with one image tag and relative context directory per line. Example format (not a complete dependency manifest):

```text
bonsai2-prism-guarded-arm64:v7.1-pin4 images/cpu-v7.1
bonsai2-prism-guarded-arm64:v7.2.1-prism-toggle-http images/cpu-v7.2.1
bonsai-minilm-synap-arm64:v4 images/npu-v4
```

Include every earlier local base context used by the recovered Dockerfiles before its dependent image; a fresh GitHub runner does not contain the AI Board's existing images. Any required non-public SDK build inputs must be provided through authorized, reproducible build inputs. Keep model weights, API keys, PIN/chat state and live volumes out of Git.

The original v7.2.1 context uses v7.1 PIN4 as its base. The NPU v4 context is separate. All source, Dockerfiles, static UI files, scripts, dependency pins and required assets must be restored unmodified; only the supplied Compose startup guard change is intended.

Local build on an ARM64-capable Docker host:

```sh
bash scripts/build-images.sh
```

GitHub: [Actions → Build and release ARM64 images](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/actions/workflows/release.yml). Run on main with a new release tag (default `v7.2.1-build.1`) after the source restoration. Native ARM64 builds run in dependency order, check both final architectures, export Docker-loadable image archives and checksums, then publish a release only if the builds and packaging succeed. A missing manifest, Dockerfile or image fails the workflow. The existing configuration-only v7.2.1 tag is retained; it is not a binary release.

Release assets: `bonsai4b-arm64.tar.gz`, `minilm-synap-arm64.tar.gz`, `compose.yaml`, `README.md`, `SHA256SUMS`. To install newly built images on the board, verify checksums and load both archives before updating the existing Portainer stack:

```sh
sha256sum -c SHA256SUMS
docker load -i bonsai4b-arm64.tar.gz
docker load -i minilm-synap-arm64.tar.gz
```

The hosted build cannot verify inference or physical SyNAP hardware. Actual board runtime validation remains separate. No deployment or router change occurs in CI.
