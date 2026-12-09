# ASUS-AI-Board-Infrencd

Bonsai 4B (Ternary Bonsai 2 4B) chat on the ASUS GT-BE19000AI's AI Board (ARM64), with NPU-first MiniLM retrieval and an offline CPU fallback, deployed through Portainer.

**Current version: v7.2.7.** Includes local INT8 CPU MiniLM fallback for note retrieval. Settings includes an automatic MTP speed test, a separate NPU retrieval switch and embedding speed test, and **Kill model now** with an adjustable physical-RAM floor, enabled at 25 MiB by default. MTP and NPU options persist across restarts. The existing growing KV cache (up to 65,536 tokens), locked model weights and checks that count free RAM plus swap are preserved. See [Releases](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/releases).

## What's in this repo

| Path | What it is |
| --- | --- |
| [`compose.yaml`](compose.yaml) | The Portainer stack: Bonsai 4B, SyNAP worker and CPU fallback |
| [`board/aiboard-swap.yml`](board/aiboard-swap.yml) | The board's swap stack: 2 GB zram + 3 GB swap file on flash |
| [`images/`](images/) | Docker build contexts, built in the order in [`images/build-order.txt`](images/build-order.txt) |
| [`scripts/build-images.sh`](scripts/build-images.sh) | Builds every image on an ARM64 Docker host and exports the three final images |
| [`.github/workflows/release.yml`](.github/workflows/release.yml) | CI: runs the patch tests, builds the images, publishes a release |

Not in the repo: the model weights, chat and PIN state, and the `BONSAI_API_KEY` secret.

## Configuration

| Setting | Value |
| --- | --- |
| Bonsai image | `bonsai2-prism-guarded-arm64:v7.2.7-cpu-retrieval` |
| CPU retrieval image | `bonsai-minilm-cpu-arm64:v1.0-int8` (224m memory limit) |
| NPU image | `bonsai-minilm-synap-arm64:v4.1-swap-aware` |
| Context | Up to 65,536 tokens (enforced maximum); the KV cache grows with use (`BONSAI_LAZY_KV`) |
| Memory needed to start Bonsai | 2,100 MiB of free RAM + free swap (`BONSAI_MIN_START_MB`) |
| Physical RAM emergency stop | Enabled below 25 MiB of host `MemAvailable`; adjustable in Settings; swap excluded |
| Existing memory guards | Under 350 MiB usable, or 95% used, of RAM + swap; container guard also remains |
| Swap counting | on (`BONSAI_COUNT_SWAP`, `NPU_COUNT_SWAP`) |
| zram credit | 50% of zram's free space (`BONSAI_ZRAM_CREDIT`, `NPU_ZRAM_CREDIT`) |
| Model weights | Locked in RAM with `--load-mode mmap+mlock` (`BONSAI_MLOCK`, needs `ulimits: memlock: -1`) |
| Bonsai container memory | 2400m RAM + up to 2400m swap for the KV cache (`memswap_limit: 4800m`) |
| NPU container memory | 400m |
| Bonsai threads | 3 |
| Bonsai / NPU idle unload | 120 s / 10 s |
| NPU | Enabled by default, with a separate saved on/off switch; optional retrieval (`BONSAI_REQUIRE_NPU: 'false'`) |
| NPU wait | 8 s per chat, then skipped for 300 s after a failure (`BONSAI_NPU_TIMEOUT`, `BONSAI_NPU_RETRY_SECONDS`) |
| MTP | On; maximum 2 draft tokens, minimum 0, confidence 0, greedy sampling; adjustable in Settings |

## Local CPU retrieval fallback

Chat first tries hardware SyNAP. If it errors, times out or is in its retry window, the private `embeddings-cpu` service searches the **original** note files and recent non-streaming conversation records in `asus_bonsai_npu_notes`, mounted read-only. Its embeddings are never mixed with SyNAP vectors. A changing or deleted text invalidates its cached vector. Nothing is uploaded: generation, both retrieval paths and all notes stay on the board. Manual notes and supported history saves still use the original worker; if that whole service is offline, old notes remain searchable but new writes need the service back.

The fallback uses the publisher's [ARM64 INT8 MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/onnx), ONNX Runtime CPU, up to 128 tokens per text and a 384-dimensional mean-pooled normalized vector. Its weights are 23,026,053 bytes; runtime memory is higher. One single-threaded inference child runs at a time and exits after each lookup. It declines under **96 MiB physical MemAvailable** (configurable via `CPU_EMBED_MIN_PHYSICAL_MB`, never below 25); no NPU or contiguous DMA memory is used. Time per CPU lookup is capped at 12 s by default (`CPU_EMBED_SECONDS`, range 2–30). It caches at most 128 text embeddings in RAM, indexing up to 16 new texts per lookup. Until the dashboard's indexed/total counts match, rankings cover only the indexed subset. An empty corpus skips model loading. The native worker's 8 s timeout and 300 s retry remain separate.

The dashboard distinguishes **CPU fallback** from real NPU success; `/status` exposes `retrieval_last` and separate counters. **NPU speed test** never falls back. Turning off the existing retrieval switch disables both backends and automatic note storage. Set `BONSAI_CPU_EMBED_FALLBACK=false` to keep v7.2.6 behavior or `BONSAI_REQUIRE_NPU=true` to require hardware when retrieval is enabled. The sidecar exposes no host ports or devices, requires the existing internal token, and cannot write the notes volume.

## MTP controls

Open **Settings → Multi-token prediction (MTP)**. These options apply to all chats on this router and are independent of the Thinking switch.

| Control | Default | Allowed values / effect |
| --- | --- | --- |
| Enable MTP | On | Off passes `--spec-type none`, so no MTP draft engine is initialized |
| Maximum draft tokens | 2 | Whole number 1–64; maximum tokens proposed at each drafting step |
| Minimum draft tokens | 0 | Whole number 0–maximum; skip drafts shorter than this threshold |
| Minimum draft confidence | 0 | Number 0–1; stop drafting when the most likely draft token falls below this probability; 0 disables the cutoff |
| Draft sampling | Greedy | Greedy chooses the most likely draft tokens; probabilistic samples drafts using generation temperature and verifies by rejection sampling |

Click **Save MTP settings** to persist changes. An idle model is unloaded, and your next chat loads it with the new settings. Saving different settings during a reply or model startup is refused; the reply continues. Switching MTP off keeps your draft settings for later. Increasing the count is not a guarantee of higher speed: the model still has to verify the draft tokens. The 64-token limit is an app bound, not an upstream runtime limit.

Settings are stored in `/state/mtp-settings.json` inside the existing `asus_bonsai_chat_auth` volume. No new volume is required. The chat header, Dashboard, `/status` and `/api/model` report the configured MTP state.

For initial defaults in Portainer, set `BONSAI_MTP_ENABLED`, `BONSAI_MTP_DRAFT_MAX`, `BONSAI_MTP_DRAFT_MIN`, `BONSAI_MTP_PROBABILITY_MIN` and `BONSAI_MTP_SAMPLING`. Saved settings take precedence. To apply changed environment defaults to an existing installation, redeploy, then choose **Reset to defaults → Save MTP settings**. Invalid environment or saved values produce a visible settings error and fall back to valid defaults without preventing the app from starting.

The authenticated `GET /api/mtp` and `POST /api/mtp` routes expose the same settings. POST accepts a partial JSON object with `enabled`, `draft_max`, `draft_min`, `probability_min` and/or `sampling`, with the existing PIN session and CSRF protections. Invalid input returns 400, busy changes return 409, and a failed persistent write leaves current settings and the running model unchanged.

These controls use the existing pinned PrismML runtime's [CLI options](https://github.com/PrismML-Eng/llama.cpp/blob/d7b28968306207fd176e7ff10796ccb6be607865/common/arg.cpp) and [MTP implementation](https://github.com/PrismML-Eng/llama.cpp/blob/d7b28968306207fd176e7ff10796ccb6be607865/common/speculative.cpp). Generation remains on the ARM CPU; the NPU is preferred for retrieval.

## Automatic MTP speed test

Open **Settings → Automatic speed test → Start test & apply fastest**. Save or discard manual MTP edits first. The router runs the test in the background, so reopening the page reconnects to its progress. The panel shows the current candidate, completed tokens, measured decode speed, elapsed time, initial results and repeated confirmation results.

The test compares the saved configuration with MTP off and a bounded selection of draft counts, then explores useful confidence, minimum-count and sampling variations when time permits. Every candidate is loaded with its real CLI arguments: this pinned runtime disables request-level speculative overrides, so changing a JSON option alone would not test a different configuration. A discarded warm-up follows each reload. Short screening samples narrow the candidates; longer samples on two different prompts confirm the finalists against the saved configuration. The test reduces the number of candidates when the board is slow, instead of selecting a winner from a tiny confirmation sample.

The total budget is **10 minutes**, including model loading. The score is the server's measured decode tokens per second, excluding model loading, prompt processing and discarded warm-up. Confirmation scores combine generated token counts and decode time rather than averaging incompatible rates. The tuner retains the previous settings when the improvement is too small or inconsistent, or when there is insufficient time for reliable confirmation. The result is the **fastest tested** configuration for this board and generation profile; it is not an exhaustive search or a promise for every future prompt.

The test uses the current generation sampler and Thinking options with fixed synthetic prompts and seeds. It changes only MTP settings. Test prompts and outputs are not added to chat history or NPU memory. Chat, manual MTP changes, model controls and the separate NPU test are reserved while it runs. **Cancel test**, an emergency stop, a model failure or an incomplete test keeps the previously saved MTP options. The temporary model can be left unloaded; the next chat starts it with the saved settings.

Authenticated routes: `GET /api/mtp/benchmark`, `POST /api/mtp/benchmark/start` with `{"profile":{...}}`, and `POST /api/mtp/benchmark/cancel` with `{}`. They use the existing PIN and CSRF protections. The profile accepts generation sampler values and Thinking; it does not accept custom test prompts, model paths or process IDs.

## Emergency model stop

Open **Settings → Emergency model stop**. **Kill model now** sends SIGKILL immediately to the process group created for Bonsai and waits at most two seconds for exit. It remains available during replies, model loading and either speed test, including when the automatic RAM switch is off. If exit cannot be confirmed, the app retains ownership of the process and reports the error rather than starting a second model over it.

Automatic protection defaults to **on below 25 MiB of available physical RAM**. This uses the host's `MemAvailable` value: memory available to applications, including reclaimable cache. It does not add swap or zram credit. Set a whole-number floor from 1 to 65,536 MiB in Settings. The watchdog checks it on its regular two-second cycle, and model startup checks it before and after preflight. Killing during retrieval or preflight also cancels the pending launch, so it cannot start a replacement model after the kill.

These settings are saved in `/state/emergency-settings.json`. The existing RAM-plus-swap and container guards still apply independently. Authenticated routes are `GET /api/emergency`, `POST /api/emergency` with `enabled` and/or `min_available_mib`, and `POST /api/emergency/kill` with `{}`. An emergency stop also cancels both kinds of speed test.

## NPU switch and separate speed test

Open **Settings → NPU retrieval** to enable or disable NPU use independently of MTP. Off skips both retrieval and automatic memory writes; CPU chat continues. The setting persists in `/state/npu-settings.json`, with `BONSAI_NPU_ENABLED` supplying the initial default (on). It controls Bonsai's use of the NPU worker; it does not stop the worker container or change the router's hardware power state. The worker retains its existing idle-unload behavior.

The separate **NPU embedding speed test** performs a warm-up and eight varied synthetic embedding requests, with a **60-second total limit**. It verifies that the service reports real SyNAP execution and returns a valid vector, then reports request latency, NPU prediction time and embeddings per second. Warm-up is excluded from the aggregate speed results. Embedding is the NPU part used for retrieval; these numbers are not Bonsai text-generation tokens per second.

You can explicitly run the test while the NPU switch is off without enabling NPU use for chats. The test does not read or write the knowledge index. It is mutually exclusive with chat and the MTP tuner, supports cancellation, and reports failures or unavailable hardware instead of substituting CPU results. It leaves the on/off setting as you selected it.

Authenticated routes are `GET`/`POST /api/npu`, `GET`/`POST /api/npu/benchmark`, and `POST /api/npu/benchmark/cancel`. The NPU configuration accepts `{"enabled":true}` or `{"enabled":false}`; test start and cancellation accept `{}`.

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

Usable memory = free RAM (`MemAvailable`) + free swap. zram stores its pages compressed in RAM, so only half of its free space counts. A swap file or partition counts in full. The existing checks below use this figure; the separate Settings emergency floor uses physical RAM only:

- **Bonsai start guard and chat pre-check:** loads only if usable memory is at least `BONSAI_MIN_START_MB`.
- **Bonsai emergency stop:** unloads the model if usable memory drops under 350 MiB or 95% of RAM + swap is in use.
- **Bonsai container check:** compares the container's RAM + swap use with its RAM + swap limit. If the kernel doesn't cap swap per container, this check is skipped and the emergency stop still applies.
- **NPU worker:** the load check (`NPU_MIN_AVAILABLE_MB`) and its emergency unload use the same figure. Without this, the NPU would turn itself off whenever Bonsai was using swap.

Example from the board: 869 MiB free RAM + 1,021 MiB (half of the free zram) + 3,072 MiB swap file = 4,962 MiB usable, which passes the 2,100 MiB start guard.

Model data that ends up in swap is slower to use, especially on the flash swap file. Set `BONSAI_COUNT_SWAP` and `NPU_COUNT_SWAP` to `'false'` to go back to the original RAM-only checks.

## NPU access

The board's `/dev/synap` is `crw------- root root`: only root can open it, so the NPU worker (uid 1001) failed with `E:SyNAP: init(): Failed to initialize synap device`. In `compose.yaml` the NPU container now starts as root with only `CHOWN`, `SETGID` and `SETUID`, gives group 1001 access to the container's own copy of the device node, then drops to uid 1001 with no capabilities before the worker starts. The host's `/dev/synap` is not changed.

The NPU is optional (`BONSAI_REQUIRE_NPU: 'false'`). When it works, chat uses it for retrieval. When it fails or times out, Bonsai tries local CPU MiniLM unless the fallback is disabled. If neither backend is available, optional mode still answers without local notes. Set it to `'true'` only if replies must never go out without NPU retrieval.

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

## Update the board to v7.2.7

Before you start, save a copy of the current stack YAML and environment variables in Portainer.

### Option A: build on the board (recommended)

This patches the images already on the board. The v7.2.7 gateway layer builds locally on v7.2.6; the separate fallback image downloads CPU wheels plus the verified model once during build; building the older v7.2.4 layer requires internet once for its compiler stage.

1. On a computer, make the build archives from this repo:
   ```sh
   tar -C images/cpu-v7.2.2 -cf bonsai-cpu-v7.2.2.tar Dockerfile apply_swap_v722.py
   tar -C images/cpu-v7.2.3 -cf bonsai-cpu-v7.2.3.tar Dockerfile apply_model_in_ram_v723.py
   tar -C images/cpu-v7.2.4 -cf bonsai-cpu-v7.2.4.tar Dockerfile apply_lazy_kv_v724.py lazy_kv_clear.c
   tar -C images/cpu-v7.2.5 -cf bonsai-cpu-v7.2.5.tar Dockerfile apply_mtp_v725.py mtp_settings.py mtp_ui.js mtp_ui.html
   tar -C images/cpu-v7.2.6 -cf bonsai-cpu-v7.2.6.tar Dockerfile apply_controls_v726.py mtp_benchmark.py benchmark_ui.js benchmark_ui.html benchmark_ui.css emergency.py emergency_patch.py emergency_ui.js emergency_ui.html npu_settings.py npu_patch.py npu_ui.js npu_ui.html
   tar -C images/cpu-v7.2.7 -cf bonsai-cpu-v7.2.7.tar Dockerfile apply_fallback.py retrieval.py
   tar -C images/minilm-cpu -cf minilm-cpu.tar Dockerfile infer.py worker.py
   tar -C images/npu-v4.1 -cf bonsai-npu-v4.1.tar Dockerfile apply_swap_npu_v41.py
   ```
2. In Portainer, go to **Images → Build a new image** and build each one with **Upload**, in this order. Skip any image that's already on the board.
   | Image name | Archive |
   | --- | --- |
   | `bonsai2-prism-guarded-arm64:v7.2.2-swap-aware` | `bonsai-cpu-v7.2.2.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.3-model-in-ram` | `bonsai-cpu-v7.2.3.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.4-lazy-kv` | `bonsai-cpu-v7.2.4.tar` (its build stage installs gcc, so the board needs internet once) |
   | `bonsai2-prism-guarded-arm64:v7.2.5-mtp-settings` | `bonsai-cpu-v7.2.5.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.6-speed-controls` | `bonsai-cpu-v7.2.6.tar` |
   | `bonsai-minilm-synap-arm64:v4.1-swap-aware` | `bonsai-npu-v4.1.tar` |
   | `bonsai2-prism-guarded-arm64:v7.2.7-cpu-retrieval` | `bonsai-cpu-v7.2.7.tar` |
   | `bonsai-minilm-cpu-arm64:v1.0-int8` | `minilm-cpu.tar` |
3. Open **Stacks → (your Bonsai stack) → Editor** and add the read-only `embeddings-cpu` service, its `depends_on` entry, and the new Bonsai image tag using [`compose.yaml`](compose.yaml) as a reference. Preserve the current environment, volumes, ports, memory limits and any newer NPU or swap changes already made on the board. Keep `BONSAI_API_KEY` and `BONSAI_REMOTE_PORT` if set, and click **Update the stack**. Leave image re-pulling off: these are local images.

### Option B: load the release images

Download the assets from the latest release, then:

```sh
sha256sum -c SHA256SUMS
docker load -i bonsai4b-arm64.tar.gz
docker load -i minilm-synap-arm64.tar.gz
docker load -i minilm-cpu-arm64.tar.gz
```

Or import all three archives in Portainer under **Images → Import**. Then do step 3 above.

### Check it worked

The Bonsai container's log should show:

```
BONSAI V7.2.7 STARTED: 7.2.7-cpu-retrieval; browser uses PIN
MTP configuration: MTP up to 2 tokens (greedy)
KV cache: grows with use, up to 65,536 tokens
Model weights locked in RAM (mlock); NPU optional: 8 s timeout, skipped 300 s after a failure
Memory guard counts RAM + swap (zram at 50%): ... MiB usable now (... MiB RAM, ... MiB swap); start needs 2100 MiB
```

Then open http://192.168.50.133:18080, start the model and send a chat message. Loading takes longer than before because the weights are read fully into RAM, and afterwards the log shows a `MODEL MEMORY:` line.

### Roll back

To undo this update, set the Bonsai image back to `v7.2.5-mtp-settings` and update the stack. Keep the installed NPU image and all volumes. v7.2.5 reads the saved MTP settings but ignores the added emergency and NPU settings. No volume changes are involved.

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
| `asus_bonsai_chat_auth` | `/state` | Chats, PIN, sessions, MTP settings, emergency settings and NPU settings |

Never use `docker compose down -v` or delete these volumes as part of an update.

## Recovery

If a redeploy fails, read the stack's container logs first (see [Settings the app enforces](#settings-the-app-enforces)), then check the image tags, volumes, `/dev/synap` mapping, host IP and stack environment variables. Restore the saved YAML and environment variables if needed. Don't delete data to fix a startup problem.

The start guard is a minimum, not a guarantee that a full 65,536-token conversation fits. Check actual memory use on the board.

## Build from source and releases

The CPU image is built from the self-contained v7 base. v7.1 through v7.2.7 are incremental patches on top of it. The NPU image uses the Synaptics ASTRA SDK base, and v4.1 is a patch on top of v4.

| Build context | Source |
| --- | --- |
| `images/cpu-v7/` | Original `bonsai4b_v7_fullchat_https_bundle.zip` |
| `images/cpu-v7.1/` | Original `bonsai4b_v7_pin4_hotfix_bundle.zip` |
| `images/cpu-v7.2.1/` | Original `bonsai_v721_build_fix_bundle.zip` |
| `images/cpu-v7.2.2/` | Added in this repo: swap-aware memory guard |
| `images/cpu-v7.2.3/` | Added in this repo: model weights locked in RAM, model memory reporting, NPU timeout |
| `images/cpu-v7.2.4/` | Added in this repo: KV cache grows with use (`lazy_kv_clear.c`) |
| `images/cpu-v7.2.5/` | Added in this repo: persistent MTP controls, validated settings API and dynamic status |
| `images/minilm-cpu/` | Private, offline INT8 CPU note search, using the original note reader |
| `images/cpu-v7.2.7/` | NPU-first chat, separate CPU fallback and honest backend reporting |
| `images/cpu-v7.2.6/` | Added in this repo: measured MTP tuner, NPU switch and speed test, immediate emergency stop |
| `images/npu-v4/` | Original `bonsai4b_guarded_v4_npu_bundle.zip` |
| `images/npu-v4.1/` | Added in this repo: swap-aware NPU memory checks |

The v7 image downloads the pinned PrismML ARM64 runtime (`prism-b12128-d7b2896`) from GitHub. The NPU image downloads the original MiniLM model and tokenizer. Builds need those upstream files to stay available.

Build everything on an ARM64 Docker host:

```sh
bash scripts/build-images.sh
```

On GitHub: [Actions → Build and release ARM64 images](https://github.com/Eabusham2/ASUS-AI-Board-Infrencd/actions/workflows/release.yml) → **Run workflow** on main with a new tag (default `v7.2.7`; use a new tag for each release). CI runs the patch, authenticated API, benchmark and cancellation tests, runs the real lazy KV and native benchmark-transport tests on ARM64, builds all twelve contexts in order, verifies the pinned runtime advertises MTP controls, checks all three final images are `linux/arm64`, runs real offline CPU note retrieval in the shipped fallback image under its memory limit, exports them with checksums and publishes the release.

Release assets: `bonsai4b-arm64.tar.gz`, `minilm-synap-arm64.tar.gz`, `minilm-cpu-arm64.tar.gz`, `compose.yaml`, `README.md`, `SHA256SUMS`.

Earlier tags: `v7.2.1` (configuration only), `v7.2.1-build.1` (v7.2.1 images) and `v7.2.2` (swap-aware images). Don't use the `v7.2.3` release: its Bonsai image passes `--mlock`, which this llama-server rejects, so the model won't start. `v7.2.3-fix.1` replaces it.

A successful CI build doesn't test the SyNAP NPU or inference on real hardware. Verify those on the board.

## Tests

```sh
python3 images/cpu-v7.2.1/tests/run_patch_test.py
python3 images/cpu-v7.2.1/tests/run_patch_variant_other.py
python3 images/cpu-v7.2.2/tests/run_swap_patch_test.py
python3 images/cpu-v7.2.3/tests/run_model_in_ram_test.py
python3 images/cpu-v7.2.4/tests/run_lazy_kv_patch_test.py
python3 images/cpu-v7.2.5/tests/run_mtp_patch_test.py
python3 images/cpu-v7.2.6/tests/run_benchmark_test.py
python3 images/cpu-v7.2.6/tests/run_emergency_test.py
python3 images/cpu-v7.2.6/tests/run_npu_controls_test.py
python3 images/cpu-v7.2.6/tests/run_controls_patch_test.py
# needs llama-server, a small GGUF and liblazykv.so built from lazy_kv_clear.c:
python3 images/cpu-v7.2.4/tests/run_lazy_kv_test.py <llama.cpp bin dir> <model.gguf> <liblazykv.so>
python3 images/cpu-v7.2.6/tests/run_runtime_benchmark_test.py <llama.cpp bin dir> <model.gguf>
python3 images/cpu-v7.2.7/tests/run_fallback_test.py
python3 images/npu-v4.1/tests/run_swap_npu_test.py
```

The v7.2.2 test rebuilds the app from the original v7 → v7.1 → v7.2.1 sources, applies the swap patch and checks the start guard, watchdog, container check and startup log against the board's real memory numbers. The v7.2.3 test adds that patch and checks the weight-locking option, the model memory reporting and the NPU timeout and skip. The v4.1 test does the same for the NPU worker.

The v7.2.5 test rebuilds the complete source chain and exercises MTP launch arguments, disabled-mode preflight, persistence, environment defaults, invalid input, failed writes, busy changes, PIN/CSRF protection and request reservation during retrieval/startup. It mocks the physical model and NPU calls; the Docker build separately checks the real ARM64 runtime's supported MTP flags.

The v7.2.6 tests exercise completed-versus-incomplete speed samples, repeated winner selection, cancellation and unchanged saved settings, the physical RAM floor, fast owned-process kill, NPU execution verification, authenticated API access, and emergency stops during model preflight, retrieval and graceful unload. Hardware calls are simulated in these tests; measured performance still comes from running the new Settings tests on the board.
