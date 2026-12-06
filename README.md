# ASUS-AI-Board-Infrencd

Bonsai 4B (Ternary Bonsai 2 4B) chat on the ASUS GT-BE19000AI's AI Board (ARM64), with MiniLM retrieval on the SyNAP NPU, deployed through Portainer.

**Current version: v7.2.4.** The KV cache grows as a chat uses it, up to 65,536 tokens, instead of claiming all of its RAM up front. The model weights are locked in RAM so they never get swapped out, and Bonsai's memory checks count swap (the board's zram and swap file) as well as free RAM. See [Releases](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases).

## What's in this repo

| Path | What it is |
| --- | --- |
| [`compose.yaml`](compose.yaml) | The Portainer stack: Bonsai 4B + NPU worker |
| [`board/aiboard-swap.yml`](board/aiboard-swap.yml) | The board's swap stack: 2 GB zram + 3 GB swap file on flash |
| [`images/`](images/) | Docker build contexts, built in the order in [`images/build-order.txt`](images/build-order.txt) |
| [`scripts/build-images.sh`](scripts/build-images.sh) | Builds every image on an ARM64 Docker host and exports the two final images |
| [`.github/workflows/release.yml`](.github/workflows/release.yml) | CI: runs the patch tests, builds the images, publishes a release |

Not in the repo: the model weights, chat and PIN state, and the `BONSAI_API_KEY` secret.

## Configuration

| Setting | Value |
| --- | --- |
| Bonsai image | `bonsai2-prism-guarded-arm64:v7.2.4-lazy-kv` |
| NPU image | `bonsai-minilm-synap-arm64:v4.1-swap-aware` |
| Context | Up to 65,536 tokens (enforced maximum); the KV cache grows with use (`BONSAI_LAZY_KV`) |
| Memory needed to start Bonsai | 2,100 MiB of free RAM + free swap (`BONSAI_MIN_START_MB`) |
| Emergency stop | under 350 MiB free, or 95% used, of RAM + swap |
| Swap counting | on (`BONSAI_COUNT_SWAP`, `NPU_COUNT_SWAP`) |
| zram credit | 50% of zram's free space (`BONSAI_ZRAM_CREDIT`, `NPU_ZRAM_CREDIT`) |
| Model weights | Locked in RAM with `--load-mode mmap+mlock` (`BONSAI_MLOCK`, needs `ulimits: memlock: -1`) |
| Bonsai container memory | 2400m RAM + up to 2400m swap for the KV cache (`memswap_limit: 4800m`) |
| NPU container memory | 400m |
| Bonsai threads | 3 |
| Bonsai / NPU idle unload | 120 s / 10 s |
| NPU | Optional: used for retrieval when it works, chat never depends on it (`BONSAI_REQUIRE_NPU: 'false'`) |
| NPU wait | 8 s per chat, then skipped for 300 s after a failure (`BONSAI_NPU_TIMEOUT`, `BONSAI_NPU_RETRY_SECONDS`) |

## Keeping the model in RAM

The model needs 1.27 GB for its weights plus a KV cache that grows with the conversation, to about 1.1 GiB at the full 65,536 tokens. The board has about 1.4 GB of RAM free for Bonsai.

- **Weights:** locked in RAM with `--load-mode mmap+mlock` (this PrismML llama-server build has no `--mlock` flag; the supervisor picks the option the binary's `--help` lists). They can never be swapped out or dropped and re-read from flash.
- **KV cache (v7.2.4):** llama.cpp zero-fills the whole 64K cache when it starts and on every clear, which used to claim the full ~1.1 GiB before the first token and push it into swap (about 0.3 tokens/s). llama-server now runs with `LD_PRELOAD` of [`lazy_kv_clear.c`](images/cpu-v7.2.4/lazy_kv_clear.c), which does that zero-fill with `madvise(MADV_DONTNEED)` instead: the contents are the same zeros, but RAM is only used for the cells a chat actually fills. Short chats stay in RAM, and only very long ones grow into swap. Set `BONSAI_LAZY_KV` to `'false'` to go back to reserving the whole cache.

Tested with PrismML's own llama-server at 65,536 context: working memory right after loading went from 481 MiB to 76 MiB, grew to 119 MiB over a 6,000-token chat, and replies were identical. CI runs the same test on ARM64 for every release.

The `/status` page reports `model_memory`: RAM, locked weights and swap used by the model. The log shows a line like this after loading, and again whenever the model's swap use changes:

```
MODEL MEMORY: 1662 MiB in RAM (1216 MiB locked weights), 800 MiB in swap
```

If it says `mlock FAILED`, the memlock ulimit is missing from the stack.

## How the memory checks count swap

Usable memory = free RAM (`MemAvailable`) + free swap. zram stores its pages compressed in RAM, so only half of its free space counts. A swap file or partition counts in full. Every memory check uses this figure:

- **Bonsai start guard and chat pre-check:** loads only if usable memory is at least `BONSAI_MIN_START_MB`.
- **Bonsai emergency stop:** unloads the model if usable memory drops under 350 MiB or 95% of RAM + swap is in use.
- **Bonsai container check:** compares the container's RAM + swap use with its RAM + swap limit. If the kernel doesn't cap swap per container, this check is skipped and the emergency stop still applies.
- **NPU worker:** the load check (`NPU_MIN_AVAILABLE_MB`) and its emergency unload use the same figure. Without this, the NPU would turn itself off whenever Bonsai was using swap.

Example from the board: 869 MiB free RAM + 1,021 MiB (half of the free zram) + 3,072 MiB swap file = 4,962 MiB usable, which passes the 2,100 MiB start guard.

Model data that ends up in swap is slower to use, especially on the flash swap file. Set `BONSAI_COUNT_SWAP` and `NPU_COUNT_SWAP` to `'false'` to go back to the original RAM-only checks.

## NPU access

The board's `/dev/synap` is `crw------- root root`: only root can open it, so the NPU worker (uid 1001) failed with `E:SyNAP: init(): Failed to initialize synap device`. In `compose.yaml` the NPU container now starts as root with only `CHOWN`, `SETGID` and `SETUID`, gives group 1001 access to the container's own copy of the device node, then drops to uid 1001 with no capabilities before the worker starts. The host's `/dev/synap` is not changed.

The NPU is optional (`BONSAI_REQUIRE_NPU: 'false'`). When it works, chat uses it for retrieval. When it doesn't, Bonsai logs `NPU unavailable; explicit optional mode allows CPU only` and answers anyway. Set it to `'true'` only if replies must never go out without NPU retrieval.

## Settings the app enforces

At startup Bonsai exits, then restarts in a loop, if any of these is true. Portainer still shows the container as running, but it has no IP address and port 18080 never opens.

| Condition | Log message |
| --- | --- |
| `BONSAI_API_KEY` shorter than 24 characters | `Internal BONSAI_API_KEY must have 24+ characters` |
| `BONSAI_CONTEXT` not 65536 | `The preserved Bonsai context target must remain 65536` |
| `BONSAI_MIN_START_MB` under 1700, `BONSAI_EMERGENCY_AVAIL_MB` under 250, or `BONSAI_EMERGENCY_USED_PCT` outside 90–99 | `Unsafe model memory thresholds` |
| Model file missing or the wrong size | `Verified imported GGUF not found` |

The NPU worker exits if `NPU_SHARED_TOKEN` (the same `BONSAI_API_KEY`) is shorter than 24 characters.

## Prerequisites

- ASUS AI Board running ARM64 Docker and Portainer, with `/dev/synap` available.
- The swap stack from [`board/aiboard-swap.yml`](board/aiboard-swap.yml), deployed in Portainer as `aiboard-swap`. Without swap, the memory checks behave like v7.2.1 (RAM only).
- The images, either built on the board from the existing v7.2.1 and v4 images or loaded from a release (see below).
- The model file in the `asus_bonsai_models_local` volume: `Ternary-Bonsai-2-4B-PQ2_0-MTP-Q8_0.gguf`, 1,274,642,176 bytes, SHA-256 `0acf517de1dc3d85c403a60df6b8b07a4878ac174f368d4390be98406a4d6c0d`.
- A `BONSAI_API_KEY` stack environment variable of 24+ characters, set in Portainer. Never commit it.
- The host LAN IP in `compose.yaml` (`192.168.50.133`) present on the Docker host.

**First login:** on a new, empty `asus_bonsai_chat_auth` volume the PIN is `1140`, and you must change it at first sign-in. An existing install keeps its own PIN.

## Update the board to v7.2.4

Before you start, save a copy of the current stack YAML and environment variables in Portainer.

### Option A: build on the board (recommended)

This patches the exact images already on the board and downloads nothing.

1. On a computer, make the build archives from this repo:
   ```sh
   tar -C images/cpu-v7.2.2 -cf bonsai-cpu-v7.2.2.tar Dockerfile apply_swap_v722.py
   tar -C images/cpu-v7.2.3 -cf bonsai-cpu-v7.2.3.tar Dockerfile apply_model_in_ram_v723.py
   tar -C images/cpu-v7.2.4 -cf bonsai-cpu-v7.2.4.tar Dockerfile apply_lazy_kv_v724.py lazy_kv_clear.c
   tar -C images/npu-v4.1 -cf bonsai-npu-v4.1.tar Dockerfile apply_swap_npu_v41.py
   ```
2. In Portainer, go to **Images → Build a new image** and build each one with **Upload**, in this order. Skip any image that's already on the board.
   | Image name | Archive |
   | --- | --- |
   | `bonsai2-prism-guarded-arm64:v7.2.2-swap-aware` | `bonsai-cpu-v7.2.2.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.3-model-in-ram` | `bonsai-cpu-v7.2.3.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.4-lazy-kv` | `bonsai-cpu-v7.2.4.tar` (its build stage installs gcc, so the board needs internet once) |
   | `bonsai-minilm-synap-arm64:v4.1-swap-aware` | `bonsai-npu-v4.1.tar` |
3. Open **Stacks → (your Bonsai stack) → Editor**, replace the contents with [`compose.yaml`](compose.yaml), keep `BONSAI_API_KEY` (and `BONSAI_REMOTE_PORT` if you set one), and click **Update the stack**. Leave image re-pulling off: these are local images.

### Option B: load the release images

Download the assets from the latest release, then:

```sh
sha256sum -c SHA256SUMS
docker load -i bonsai4b-arm64.tar.gz
docker load -i minilm-synap-arm64.tar.gz
```

Or import both archives in Portainer under **Images → Import**. Then do step 3 above.

### Check it worked

The Bonsai container's log should show:

```
BONSAI V7.2.4 STARTED: 7.2.4-lazy-kv; browser uses PIN
KV cache: grows with use, up to 65,536 tokens
Model weights locked in RAM (mlock); NPU optional: 8 s timeout, skipped 300 s after a failure
Memory guard counts RAM + swap (zram at 50%): ... MiB usable now (... MiB RAM, ... MiB swap); start needs 2100 MiB
```

Then open http://192.168.50.133:18080, start the model and send a chat message. Loading takes longer than before because the weights are read fully into RAM, and afterwards the log shows a `MODEL MEMORY:` line.

### Roll back

Set the Bonsai image back to `v7.2.3-model-in-ram`, `v7.2.2-swap-aware` or `v7.2.1-prism-toggle-http` and the NPU image back to `v4`, and update the stack. No volume changes are involved.

## Access

| Listener | URL |
| --- | --- |
| Primary LAN interface | http://192.168.50.133:18080 |
| Secondary HTTP interface (default port) | http://192.168.50.133:58437 |

The secondary port can be overridden with `BONSAI_REMOTE_PORT`.

**Security:** Both listeners use unencrypted HTTP. Keep them on a trusted private network, do not forward either port to the internet, and use a private VPN or an appropriately secured HTTPS proxy for remote access. The PIN, session cookies and chats can be intercepted over untrusted plaintext connections. Nothing here changes router settings.

## Persistent storage

| Docker volume | Mount | Purpose |
| --- | --- | --- |
| `asus_bonsai_models_local` | `/models` (read-only) | Model file |
| `asus_bonsai_npu_notes` | `/data` | NPU retrieval state |
| `asus_bonsai_chat_auth` | `/state` | Chats, PIN and sessions |

Never use `docker compose down -v` or delete these volumes as part of an update.

## Recovery

If a redeploy fails, read both containers' logs first (see [Settings the app enforces](#settings-the-app-enforces)), then check the image tags, volumes, `/dev/synap` mapping, host IP and stack environment variables. Restore the saved YAML and environment variables if needed. Don't delete data to fix a startup problem.

The start guard is a minimum, not a guarantee that a full 65,536-token conversation fits. Check actual memory use on the board.

## Build from source and releases

The CPU image is built from the self-contained v7 base. v7.1, v7.2.1, v7.2.2, v7.2.3 and v7.2.4 are incremental patches on top of it. The NPU image uses the Synaptics ASTRA SDK base, and v4.1 is a patch on top of v4.

| Build context | Source |
| --- | --- |
| `images/cpu-v7/` | Original `bonsai4b_v7_fullchat_https_bundle.zip` |
| `images/cpu-v7.1/` | Original `bonsai4b_v7_pin4_hotfix_bundle.zip` |
| `images/cpu-v7.2.1/` | Original `bonsai_v721_build_fix_bundle.zip` |
| `images/cpu-v7.2.2/` | Added in this repo: swap-aware memory guard |
| `images/cpu-v7.2.3/` | Added in this repo: model weights locked in RAM, model memory reporting, NPU timeout |
| `images/cpu-v7.2.4/` | Added in this repo: KV cache grows with use (`lazy_kv_clear.c`) |
| `images/npu-v4/` | Original `bonsai4b_guarded_v4_npu_bundle.zip` |
| `images/npu-v4.1/` | Added in this repo: swap-aware NPU memory checks |

The v7 image downloads the pinned PrismML ARM64 runtime (`prism-b12128-d7b2896`) from GitHub. The NPU image downloads the original MiniLM model and tokenizer. Builds need those upstream files to stay available.

Build everything on an ARM64 Docker host:

```sh
bash scripts/build-images.sh
```

On GitHub: [Actions → Build and release ARM64 images](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/actions/workflows/release.yml) → **Run workflow** on main with a new tag (default `v7.2.4`; use a new tag for each release). CI runs the patch tests, runs the real lazy KV test on ARM64, builds all eight contexts in order, checks both final images are `linux/arm64`, exports them with checksums and publishes the release.

Release assets: `bonsai4b-arm64.tar.gz`, `minilm-synap-arm64.tar.gz`, `compose.yaml`, `README.md`, `SHA256SUMS`.

Earlier tags: `v7.2.1` (configuration only), `v7.2.1-build.1` (v7.2.1 images) and `v7.2.2` (swap-aware images). Don't use the `v7.2.3` release: its Bonsai image passes `--mlock`, which this llama-server rejects, so the model won't start. `v7.2.3-fix.1` replaces it.

A successful CI build doesn't test the SyNAP NPU or inference on real hardware. Verify those on the board.

## Tests

```sh
python3 images/cpu-v7.2.1/tests/run_patch_test.py
python3 images/cpu-v7.2.1/tests/run_patch_variant_other.py
python3 images/cpu-v7.2.2/tests/run_swap_patch_test.py
python3 images/cpu-v7.2.3/tests/run_model_in_ram_test.py
python3 images/cpu-v7.2.4/tests/run_lazy_kv_patch_test.py
# needs llama-server, a small GGUF and liblazykv.so built from lazy_kv_clear.c:
python3 images/cpu-v7.2.4/tests/run_lazy_kv_test.py <llama.cpp bin dir> <model.gguf> <liblazykv.so>
python3 images/npu-v4.1/tests/run_swap_npu_test.py
```

The v7.2.2 test rebuilds the app from the original v7 → v7.1 → v7.2.1 sources, applies the swap patch and checks the start guard, watchdog, container check and startup log against the board's real memory numbers. The v7.2.3 test adds that patch and checks the weight-locking option, the model memory reporting and the NPU timeout and skip. The v4.1 test does the same for the NPU worker.
