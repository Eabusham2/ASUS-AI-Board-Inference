# ASUS-AI-Board-Infrencd

Bonsai 4B inference on the ASUS AI Board (ARM64), with a MiniLM retrieval service using the SyNAP NPU.

**Latest configuration-only checkpoint (not a complete image release):** [v7.2.1](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases/tag/v7.2.1).

The original November 14, 2026 Docker build contexts are restored verbatim under `images/`, with their complete build dependency chain. The ARM64 release workflow builds both images. Existing Bonsai model weights and persistent state remain external.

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

1. Download the [latest binary release](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases) once the build succeeds, or open [compose.yaml](compose.yaml) directly from main. The old v7.2.1 tag is configuration-only. Load both image archives first if the matching images are not already installed.
2. In Portainer, open the existing Bonsai stack and save a copy of its current YAML and environment settings privately. Back up persistent data before making changes.
3. Replace the stack editor contents with the downloaded Compose YAML. Keep the existing stack name and `BONSAI_API_KEY`. Keep the existing `BONSAI_REMOTE_PORT` override if one was set.
4. Update/redeploy the stack. Do not enable image re-pulling: these are local image tags. Do not remove or recreate volumes.
5. Check both container statuses and logs in Portainer. Open the LAN web interface and verify a chat request and retrieval with the existing data.

A fresh installation requires building or loading both images and supplying the existing Bonsai model files.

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

The exact build contexts were recovered from the supplied original archives. The CPU runtime is built from the self-contained v7 base; v7.1 and v7.2.1 are the original incremental patches. NPU v4 has its own original vendor SDK-based Dockerfile. No older duplicate CPU implementations are needed.

| Build context | Source archive |
| --- | --- |
| `images/cpu-v7/` | `bonsai4b_v7_fullchat_https_bundle.zip` |
| `images/cpu-v7.1/` | `bonsai4b_v7_pin4_hotfix_bundle.zip` |
| `images/cpu-v7.2.1/` | `bonsai_v721_build_fix_bundle.zip` |
| `images/npu-v4/` | `bonsai4b_guarded_v4_npu_bundle.zip` |

The [build order](images/build-order.txt) includes all four original contexts. The CPU image downloads the pinned PrismML ARM64 runtime from its upstream GitHub release. The NPU image uses the original Synaptics ASTRA SDK base and downloads the original model and tokenizer. Builds require those upstream inputs to remain available and the SDK to be compatible with the AI Board. The repository does not commit secret keys, chat state or local Bonsai model weights.

Build on an ARM64 Docker host:

```sh
bash scripts/build-images.sh
```

GitHub: [Actions → Build and release ARM64 images](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/actions/workflows/release.yml). Dispatch on main using a new tag, default `v7.2.1-build.1`. CI builds all four contexts in dependency order, checks both final image architectures, exports Docker-loadable archives and checksums, and publishes only after packaging succeeds. The v7.2.1 configuration-only tag is retained as history.

The original v7.2.1 patch tests are kept in `images/cpu-v7.2.1/tests/`. Both passed locally, and the patch applied successfully to the actual v7.1 source with Python and JavaScript syntax checks passing.

Release assets: `bonsai4b-arm64.tar.gz`, `minilm-synap-arm64.tar.gz`, `compose.yaml`, `README.md`, `SHA256SUMS`.

On the board (or on a computer with access to the board's Docker engine), verify the checksums and load the images before redeploying:

```sh
sha256sum -c SHA256SUMS
docker load -i bonsai4b-arm64.tar.gz
docker load -i minilm-synap-arm64.tar.gz
```

Keep all existing volumes and environment settings. A successful hosted image build is not a physical SyNAP or inference runtime test. Actual hardware validation remains separate. No deployment or router change occurs in CI.
