# ASUS-AI-Board-Inference

Bonsai 4B (Ternary Bonsai 2 4B) chat on the ASUS GT-BE19000AI's AI Board (ARM64), with NPU-first MiniLM retrieval and an offline CPU fallback, deployed through Portainer.

**Runtime version: v7.2.8.** Adds seven independent native NPU path switches, individual/all-path hardware tests, live execution counters and CPU fallback whenever an operation is unsupported, inaccurate or slower. NPU tests have no overall time limit. GitHub builds run **no model inference or text generation**. The v7.2.7 local CPU retrieval fallback, automatic MTP tuner, immediate emergency kill, 25 MiB physical-RAM floor, growing 65,536-token KV cache and locked model weights are preserved. See [Releases](https://github.com/Eabusham2/ASUS-AI-Board-Inference/releases).

**Latest published release: [v7.2.9](https://github.com/Eabusham2/ASUS-AI-Board-Inference/releases/tag/v7.2.9).** It also fixes publishing when `main` advances during an ARM64 build. It pins the release tag before building, checks that the tag still identifies the tested commit, and publishes using GitHub's existing-tag flow. The runtime image tag remains `v7.2.8-native-npu`.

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
| Bonsai image | `bonsai2-prism-guarded-arm64:v7.2.8-native-npu` |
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
| Bonsai / NPU idle unload | 10 min / 10 s |
| NPU retrieval | Enabled by default, with a separate saved on/off switch; optional retrieval (`BONSAI_REQUIRE_NPU: 'false'`); independent of the native path switches |
| NPU wait | 8 s per chat, then skipped for 300 s after a failure (`BONSAI_NPU_TIMEOUT`, `BONSAI_NPU_RETRY_SECONDS`) |
| MTP | On; maximum 2 draft tokens, minimum 0, confidence 0, greedy sampling; adjustable in Settings |
| Native NPU paths | Seven independent saved switches, initially off; enable and test in Settings |
| NPU test duration | No overall limit; explicit cancellation and emergency stop remain available |

## Local CPU retrieval fallback

Chat first tries hardware SyNAP. If it errors, times out or is in its retry window, the private `embeddings-cpu` service searches the **original** note files and recent non-streaming conversation records in `asus_bonsai_npu_notes`, mounted read-only. Its embeddings are never mixed with SyNAP vectors. A changing or deleted text invalidates its cached vector. Nothing is uploaded: generation, both retrieval paths and all notes stay on the board. Manual notes and supported history saves still use the original worker; if that whole service is offline, old notes remain searchable but new writes need the service back.

The fallback uses the publisher's [ARM64 INT8 MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/onnx), ONNX Runtime CPU, up to 128 tokens per text and a 384-dimensional mean-pooled normalized vector. Its weights are 23,026,053 bytes; runtime memory is higher. One single-threaded inference child runs at a time and exits after each lookup. It declines under **96 MiB physical MemAvailable** (configurable via `CPU_EMBED_MIN_PHYSICAL_MB`, never below 25); no NPU or contiguous DMA memory is used. Time per CPU lookup is capped at 12 s by default (`CPU_EMBED_SECONDS`, range 2–30). It caches at most 128 text embeddings in RAM, indexing up to 16 new texts per lookup. Until the dashboard's indexed/total counts match, rankings cover only the indexed subset. An empty corpus skips model loading. The native worker's 8 s timeout and 300 s retry remain separate.

The dashboard distinguishes **CPU fallback** from real NPU success; `/status` exposes `retrieval_last` and separate counters. **NPU speed test** never falls back. Turning off the existing retrieval switch disables both backends and automatic note storage. Set `BONSAI_CPU_EMBED_FALLBACK=false` to keep v7.2.6 behavior or `BONSAI_REQUIRE_NPU=true` to require hardware when retrieval is enabled. The sidecar exposes no host ports or devices, requires the existing internal token, and cannot write the notes volume.

## MTP controls

Open **Settings → Multi-token prediction (MTP)**. These options apply to all chats on this router and are independent of the Thinking switch.

| Control | Default | Allowed values / effect |
| --- | --- | --- |
| Enable MTP | Off | Off passes `--spec-type none`, so no MTP draft engine is initialized |
| Maximum draft tokens | 2 | Whole number 1–64; maximum tokens proposed at each drafting step |
| Minimum draft tokens | 2 | Whole number 0–maximum; skip drafts shorter than this threshold |
| Minimum draft confidence | 0 | Number 0–1; stop drafting when the most likely draft token falls below this probability; 0 disables the cutoff |
| Draft sampling | Probabilistic | Greedy chooses the most likely draft tokens; probabilistic samples drafts using generation temperature and verifies by rejection sampling |

Click **Save MTP settings** to persist changes. An idle model is unloaded, and your next chat loads it with the new settings. Saving different settings during a reply or model startup is refused; the reply continues. Switching MTP off keeps your draft settings for later. Increasing the count is not a guarantee of higher speed: the model still has to verify the draft tokens. The 64-token limit is an app bound, not an upstream runtime limit.

Settings are stored in `/state/mtp-settings.json` inside the existing `asus_bonsai_chat_auth` volume. No new volume is required. The chat header, Dashboard, `/status` and `/api/model` report the configured MTP state.

For initial defaults in Portainer, set `BONSAI_MTP_ENABLED`, `BONSAI_MTP_DRAFT_MAX`, `BONSAI_MTP_DRAFT_MIN`, `BONSAI_MTP_PROBABILITY_MIN` and `BONSAI_MTP_SAMPLING`. Saved settings take precedence. To apply changed environment defaults to an existing installation, redeploy, then choose **Reset to defaults → Save MTP settings**. Invalid environment or saved values produce a visible settings error and fall back to valid defaults without preventing the app from starting.

The authenticated `GET /api/mtp` and `POST /api/mtp` routes expose the same settings. POST accepts a partial JSON object with `enabled`, `draft_max`, `draft_min`, `probability_min` and/or `sampling`, with the existing PIN session and CSRF protections. Invalid input returns 400, busy changes return 409, and a failed persistent write leaves current settings and the running model unchanged.

These controls use the existing pinned PrismML runtime's [CLI options](https://github.com/PrismML-Eng/llama.cpp/blob/d7b28968306207fd176e7ff10796ccb6be607865/common/arg.cpp) and [MTP implementation](https://github.com/PrismML-Eng/llama.cpp/blob/d7b28968306207fd176e7ff10796ccb6be607865/common/speculative.cpp). The model runs on the ARM CPU with the optional measured native NPU paths described below. Retrieval has its own independent NPU switch.

## Automatic MTP speed test

Open **Settings → Automatic speed test → Start test & apply fastest**. Save or discard manual MTP edits first. The router runs the test in the background, so reopening the page reconnects to its progress. The panel shows the current candidate, completed tokens, measured decode speed, elapsed time, initial results and repeated confirmation results.

The test compares the saved configuration with MTP off and a bounded selection of draft counts, then explores useful confidence, minimum-count and sampling variations when time permits. Every candidate is loaded with its real CLI arguments: this pinned runtime disables request-level speculative overrides, so changing a JSON option alone would not test a different configuration. A discarded warm-up follows each reload. Short screening samples narrow the candidates; longer samples on two different prompts confirm the finalists against the saved configuration. The test reduces the number of candidates when the board is slow, instead of selecting a winner from a tiny confirmation sample.

The total budget is **10 minutes**, including model loading. The score is the server's measured decode tokens per second, excluding model loading, prompt processing and discarded warm-up. Confirmation scores combine generated token counts and decode time rather than averaging incompatible rates. The tuner retains the previous settings when the improvement is too small or inconsistent, or when there is insufficient time for reliable confirmation. The result is the **fastest tested** configuration for this board and generation profile; it is not an exhaustive search or a promise for every future prompt.

The test uses the current generation sampler and Thinking options with fixed synthetic prompts and seeds. It changes only MTP settings. Test prompts and outputs are not added to chat history or NPU memory. Chat, manual MTP changes, model controls and the separate NPU test are reserved while it runs. **Cancel test**, an emergency stop, a model failure or an incomplete test keeps the previously saved MTP options. The temporary model can be left unloaded; the next chat starts it with the saved settings.

Authenticated routes: `GET /api/mtp/benchmark`, `POST /api/mtp/benchmark/start` with `{"profile":{...}}`, and `POST /api/mtp/benchmark/cancel` with `{}`. They use the existing PIN and CSRF protections. The profile accepts generation sampler values and Thinking; it does not accept custom test prompts, model paths or process IDs.

## Emergency model stop

Open **Settings → Emergency model stop**. **Kill model now** sends SIGKILL immediately to the process group created for Bonsai and waits at most two seconds for exit. It remains available during replies, model loading, MTP tuning, embedding tests and native path tests, including when the automatic RAM switch is off. If exit cannot be confirmed, the app retains ownership of the process and reports the error rather than starting a second model over it.

Automatic protection defaults to **on below 25 MiB of available physical RAM**. This uses the host's `MemAvailable` value: memory available to applications, including reclaimable cache. It does not add swap or zram credit. Set a whole-number floor from 1 to 65,536 MiB in Settings. The watchdog checks it on its regular two-second cycle, and model startup checks it before and after preflight. Killing during retrieval or preflight also cancels the pending launch, so it cannot start a replacement model after the kill.

These settings are saved in `/state/emergency-settings.json`. The existing RAM-plus-swap and container guards still apply independently. Authenticated routes are `GET /api/emergency`, `POST /api/emergency` with `enabled` and/or `min_available_mib`, and `POST /api/emergency/kill` with `{}`. An emergency stop also cancels MTP, embedding and native path tests. Native tests run in an owned child process group, which is killed directly; no other router service or NPU container is stopped.

## NPU switch and separate speed test

Open **Settings → NPU retrieval** to enable or disable retrieval independently of MTP and the native generation path switches. Off skips retrieval through both the NPU and CPU fallback, along with automatic memory writes. Generation follows its own MTP and native path settings. The retrieval setting persists in `/state/npu-settings.json`, with `BONSAI_NPU_ENABLED` supplying the initial default (on). It controls Bonsai's use of the retrieval worker; it does not stop the worker container or change the router's hardware power state. The worker retains its existing idle-unload behavior.

The separate **NPU embedding speed test** performs a warm-up and eight varied synthetic embedding requests, with **no overall time limit**. It verifies that the service reports real SyNAP execution and returns a valid vector, then reports request latency, NPU prediction time and embeddings per second. Warm-up is excluded from the aggregate speed results. A stalled individual network operation still times out after 30 seconds. Embedding is the NPU part used for retrieval; these numbers are not Bonsai text-generation tokens per second.

You can explicitly run the test while the NPU switch is off without enabling NPU use for chats. The test does not read or write the knowledge index. It is mutually exclusive with chat and the MTP tuner, supports cancellation, and reports failures or unavailable hardware instead of substituting CPU results. It leaves the on/off setting as you selected it.

Authenticated routes are `GET`/`POST /api/npu`, `GET`/`POST /api/npu/benchmark`, and `POST /api/npu/benchmark/cancel`. The NPU configuration accepts `{"enabled":true}` or `{"enabled":false}`; test start and cancellation accept `{}`.

## Native NPU generation paths

Open **Settings → NPU generation paths**. Each path has a separate saved checkbox and **Test** button. **Test all paths** runs eight test groups: the seven paths plus the fused unpack + scale graph used when both switches are enabled. The combined graph has its own progress and result entry, while the saved settings remain seven independent switches. Tests leave those settings unchanged. These are hooks in a source-built version of the pinned PrismML runtime, using the SyNAP-enabled TIM-VX backend; they do not delegate model arithmetic to the retrieval embedding endpoint.

| Switch | Eligible NPU work | Work that stays on the CPU |
| --- | --- | --- |
| Prefill matrix operations | Tiled PQ2 prompt matrix products | Transformer scheduling, unsupported/repacked layouts and exact input preparation |
| PQ2 weight unpacking | Extracting packed two-bit codes in PQ2 row decoding, including eligible embedding lookups | Fused SIMD matrix-dot unpacking, unsupported decoder layouts and any disabled scale stage |
| Scale-factor broadcast | Applying block scales during eligible PQ2 row decoding | Fused SIMD matrix-dot scaling, any disabled unpack stage and unsupported shapes |
| Vector sign flips | Marked Hadamard sign-vector multiplications | Unrelated multiplication nodes |
| Nonlinear activations | Eligible SiLU, sigmoid, softplus and SwiGLU operations | Other activations and unsupported tensor layouts |
| Q4 KV-cache row updates | Applying exact packed row updates in small cache tiles | Quantization, allocation, index management and unsupported cache layouts |
| Token selection | Argmax and softmax operations used by sampling | Top-p ordering, cumulative selection and random draws |

On a fresh install, **Prefill matrix operations** starts on; the other native generation paths start off. Saved switches are preserved. Enabling a path permits an attempt; it does not claim that the board supports the operation or that it will be faster. On a new eligible shape, live routing runs the NPU candidate and the **original optimized CPU kernel**, compares their outputs and measures the complete work, including NPU input/output transfers and staging. Three correct comparisons with at least a 3% speed improvement are required before later matching calls may use the NPU output. A wrong result, unsupported shape, device failure or slower candidate retains the CPU path. Decisions are local to that model process and are recalibrated after reload.

Sampling calibration also limits the total probability error across the vocabulary. Q4 cache updates must preserve the exact packed bytes before they can be applied. The [native build and validation guide](images/cpu-v7.2.8/native/BUILD.md) describes these checks and the tested operation scopes.

The panel shows NPU device calls separately from NPU outputs actually used by the model. Calibration can call the NPU while retaining the CPU output. It also shows CPU fallbacks, failures, calibration samples and the latest routing reason. Counters from a previous model process are identified as stale. The native graph cache is bounded and requires physical memory headroom before creating a graph; it cannot guarantee contiguous driver memory will be available. Failures are visible and leave the original CPU route available.

**On-board tester:** each selected path uses synthetic tensors, a discarded warm-up and twelve timed repetitions per covered operation. The progress bar advances from completed repetitions and the panel reports elapsed time, actual NPU execution, numerical checks, reference CPU time and NPU time including transfers. Initial graph compilation is shown separately. The tester uses a scalar CPU reference, so its speedup column is explicitly a **reference-test speedup**; it does not establish a Bonsai generation improvement. Live routing makes the separate comparison against the real model kernel.

These tests have **no overall time limit**. **Cancel test** and **Kill model now** stop the owned native test process. Starting a path test unloads the idle model to free RAM and reserves chat and other speed tests until it finishes. Hardware errors or CPU-only builds cannot pass an NPU test. No language model or conversation is loaded by the path tester, and it does not read or write notes. Actual NPU compatibility and performance must be tested on the board; GitHub never executes these graphs.

Save settings to `/state/npu-paths.json` in the existing app-state volume. Changing them unloads an idle model; the next chat uses the new preferences. Test results persist in `/state/npu-path-tests.json`, and the live model writes counters to `/state/npu-live.json`. The existing PIN and CSRF protections apply to:

- `GET /api/npu/paths`: saved settings, capabilities, telemetry and the latest test state.
- `POST /api/npu/paths`: partial Boolean settings, for example `{"prefill":true,"activation":true}`.
- `GET /api/npu/paths/test`: progress and results.
- `POST /api/npu/paths/test`: `{"paths":["prefill","unpack","scale","sign","activation","kv","sampling"]}` or a selected subset.
- `POST /api/npu/paths/test/cancel`: `{}`.

SDK revisions, graph selection, native build details and the distinction between CPU references and hardware execution are documented in [`native/BUILD.md`](images/cpu-v7.2.8/native/BUILD.md).

## Keeping the model in RAM

The model needs 1.27 GB for its weights plus a KV cache that grows with the conversation, to about 1.1 GiB at the full 65,536 tokens. The board has about 1.4 GB of RAM free for Bonsai.

- **Weights:** locked in RAM with `--load-mode mmap+mlock` (this PrismML llama-server build has no `--mlock` flag; the supervisor picks the option the binary's `--help` lists). They can never be swapped out or dropped and re-read from flash.
- **KV cache (v7.2.4):** llama.cpp zero-fills the whole 64K cache when it starts and on every clear, which used to claim the full ~1.1 GiB before the first token and push it into swap (about 0.3 tokens/s). llama-server now runs with `LD_PRELOAD` of [`lazy_kv_clear.c`](images/cpu-v7.2.4/lazy_kv_clear.c), which does that zero-fill with `madvise(MADV_DONTNEED)` instead: the contents are the same zeros, but RAM is only used for the cells a chat actually fills. Short chats stay in RAM, and only very long ones grow into swap. Set `BONSAI_LAZY_KV` to `'false'` to go back to reserving the whole cache.

Earlier tests with PrismML's own llama-server at 65,536 context measured working memory right after loading changing from 481 MiB to 76 MiB, then growing to 119 MiB over a 6,000-token chat, with identical replies. Starting with v7.2.8, these real inference checks are manual board tests and are excluded from GitHub CI.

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

The Bonsai container now also maps `/dev/synap` for native tensor paths. Its image entrypoint grants access to uid/gid 10001 and permanently drops to that existing app identity before starting the server. Add the device mapping, `user: '0:0'` and the three startup capabilities from the updated Compose service when upgrading an existing stack. Both containers continue to use their own memory limits; the native path tester does not stop the retrieval worker or other router containers.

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

## Install or update from the v7.2.9 release

The release contains the `v7.2.8-native-npu` runtime image shown in Compose. Before you start, save a copy of the current stack YAML and environment variables in Portainer.

### Option A: build on an ARM64 Docker host

The new v7.2.8 layer compiles the pinned SyNAP-enabled TIM-VX bridge and PrismML runtime. This needs internet, compiler memory and disk space. Loading the release archives below avoids compiling on the router. The v7.2.7 layer and CPU retrieval fallback remain part of the image chain.

The Portainer upload sequence below assumes the original `v7.2.1` Bonsai and `v4` NPU images are already installed. For a clean build host, use [Build from source and releases](#build-from-source-and-releases) to build the complete image chain.

1. On a computer, make the build archives from this repo:
   ```sh
   tar -C images/cpu-v7.2.2 -cf bonsai-cpu-v7.2.2.tar Dockerfile apply_swap_v722.py
   tar -C images/cpu-v7.2.3 -cf bonsai-cpu-v7.2.3.tar Dockerfile apply_model_in_ram_v723.py
   tar -C images/cpu-v7.2.4 -cf bonsai-cpu-v7.2.4.tar Dockerfile apply_lazy_kv_v724.py lazy_kv_clear.c
   tar -C images/cpu-v7.2.5 -cf bonsai-cpu-v7.2.5.tar Dockerfile apply_mtp_v725.py mtp_settings.py mtp_ui.js mtp_ui.html
   tar -C images/cpu-v7.2.6 -cf bonsai-cpu-v7.2.6.tar Dockerfile apply_controls_v726.py mtp_benchmark.py benchmark_ui.js benchmark_ui.html benchmark_ui.css emergency.py emergency_patch.py emergency_ui.js emergency_ui.html npu_settings.py npu_patch.py npu_ui.js npu_ui.html
   tar -C images/cpu-v7.2.7 -cf bonsai-cpu-v7.2.7.tar Dockerfile apply_fallback.py retrieval.py
   tar -C images/cpu-v7.2.8 -cf bonsai-cpu-v7.2.8.tar Dockerfile apply_paths_v728.py embedding_patch.py npu_paths.py npu_entrypoint.py collect_sdk_deps.py paths_ui.js paths_ui.html paths_ui.css native
   tar -C images/minilm-cpu -cf minilm-cpu.tar Dockerfile infer.py worker.py verify_artifacts.py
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
   | `bonsai2-prism-guarded-arm64:v7.2.8-native-npu` | `bonsai-cpu-v7.2.8.tar` |
3. Open **Stacks → (your Bonsai stack) → Editor**. Use [`compose.yaml`](compose.yaml) to update the Bonsai image tag and add its `/dev/synap` mapping, startup user and three startup capabilities. Preserve the read-only `embeddings-cpu` service and its dependency entry from v7.2.7; add them if upgrading from an older version. Preserve the current environment, volumes, ports, memory limits and any newer NPU or swap changes already made on the board. Keep `BONSAI_API_KEY` and `BONSAI_REMOTE_PORT` if set, then click **Update the stack**. Leave image re-pulling off: these are local images.

### Option B: load the release images

Download all seven assets from the same [v7.2.9 release](https://github.com/Eabusham2/ASUS-AI-Board-Inference/releases/tag/v7.2.9) into one directory, including `BUILD_COMMIT`, `README.md` and `SHA256SUMS`. Use that release's README file when checking its checksums; the documentation on `main` can be updated after publication. Then run:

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
BONSAI V7.2.8 STARTED: 7.2.8-native-npu; browser uses PIN
MTP configuration: MTP off
KV cache: grows with use, up to 65,536 tokens
Model weights locked in RAM (mlock); NPU optional: 8 s timeout, skipped 300 s after a failure
Memory guard counts RAM + swap (zram at 50%): ... MiB usable now (... MiB RAM, ... MiB swap); start needs 2100 MiB
```

Then open http://192.168.50.133:18080. In Settings, confirm that the seven native path switches are present and initially off. Run an individual path test or **Test all paths** on the board, inspect the hardware and numerical results, then enable the paths you want to try and save. Start the model and send a chat message to gather live CPU-kernel calibration and execution counters. The model log shows a `MODEL MEMORY:` line after its weights are loaded and locked in RAM.

### Roll back

To undo this update, restore the previous stack YAML and the Bonsai image `v7.2.7-cpu-retrieval` (or the image that was running before this update). The v7.2.7 image uses uid 10001 directly, so remove the new Bonsai `user: '0:0'` override when restoring it. Keep the installed retrieval images and all volumes. Older versions ignore the new native-path files; no volume deletion is involved.

## Access

| Listener | URL |
| --- | --- |
| Primary LAN interface | http://192.168.50.133:18080 |
| Secondary HTTP interface (default port) | http://192.168.50.133:58437 |

The secondary port can be overridden with `BONSAI_REMOTE_PORT`.

**Security:** Both listeners use unencrypted HTTP. Keep them on a trusted private network, do not forward either port to the internet, and use a private VPN or an appropriately secured HTTPS proxy for remote access. The PIN, session cookies and chats can be intercepted over untrusted plaintext connections. Nothing here changes router settings. For an authenticated reverse proxy, set `BONSAI_REMOTE_PROXY_IP` to its exact private IPv4 peer address and have it overwrite `X-Bonsai-Remote-Client` with the actual connection source. Do not use this setting with a proxy that passes through client-supplied headers. The remote PIN failure counters are then per IP and independent of local lockouts.

## Persistent storage

| Docker volume | Mount | Purpose |
| --- | --- | --- |
| `asus_bonsai_models_local` | `/models` (read-only) | Model file |
| `asus_bonsai_npu_notes` | `/data` | NPU retrieval state |
| `asus_bonsai_chat_auth` | `/state` | Chats, PIN, sessions, MTP/emergency/NPU settings, native path results and telemetry |

Never use `docker compose down -v` or delete these volumes as part of an update.

## Recovery

If a redeploy fails, read the stack's container logs first (see [Settings the app enforces](#settings-the-app-enforces)), then check the image tags, volumes, `/dev/synap` mapping, host IP and stack environment variables. Restore the saved YAML and environment variables if needed. Don't delete data to fix a startup problem.

The start guard is a minimum, not a guarantee that a full 65,536-token conversation fits. Check actual memory use on the board.

## Build from source and releases

The Bonsai image is built from the self-contained v7 base. v7.1 through v7.2.8 are incremental patches on top of it. v7.2.8 replaces the model executable with the same pinned PrismML revision rebuilt with native NPU hooks. The retrieval NPU image uses the Synaptics ASTRA SDK base, and v4.1 is a patch on top of v4.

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
| `images/cpu-v7.2.8/` | Native SyNAP operation hooks, independent switches, on-board path tests and unlimited NPU test duration |
| `images/npu-v4/` | Original `bonsai4b_guarded_v4_npu_bundle.zip` |
| `images/npu-v4.1/` | Added in this repo: swap-aware NPU memory checks |

The v7 base downloads the pinned PrismML ARM64 runtime (`prism-b12128-d7b2896`) from GitHub. v7.2.8 builds that source revision with the native hooks and pinned Astra 1.8 SDK sources. The retrieval images download their MiniLM artifacts. Builds need these upstream sources and files to remain available; downloading an artifact does not run it.

Build everything on an ARM64 Docker host:

```sh
bash scripts/build-images.sh
```

On GitHub: [Actions → Build and release ARM64 images](https://github.com/Eabusham2/ASUS-AI-Board-Inference/actions/workflows/release.yml) → **Run workflow** on `main`. Replace the form's default with an unused release tag: `v7.2.9` is already published. Preparation selects the current default-branch commit, then creates or verifies its exact release tag before the long build. The build and publication jobs use that pinned commit even if the branch later advances; an existing tag pointing elsewhere is rejected without moving it. CI runs source patch, authenticated API, mocked benchmark, cancellation and UI tests; compiles ARM64 binaries; inspects shared-library dependencies; reads static `--help`/`--list` metadata; verifies retrieval artifact hashes and package imports; checks all three final images are `linux/arm64`; and exports them with checksums before publishing.

For a publication failure before draft creation, **Re-run failed jobs** retains the successful build and its pinned commit. A fresh manual run after `main` advances needs a new tag if the earlier tag identifies the old source. An existing draft or published release is not overwritten by the workflow; inspect it before attempting a retry. A tag-triggered run also refuses to recreate a tag that was deleted while the run waited.

Publication verifies the tag again and uses `gh release create --verify-tag` with the existing tag. The preparation and publication jobs have `contents: write`; compilation has read-only repository access. This follows [GitHub's documented existing-tag release flow](https://cli.github.com/manual/gh_release_create) and avoids asking the release API to create a tag at an older, unreferenced commit after workflow files have changed on `main`.

**No generation or model inference runs on GitHub.** The build does not load a GGUF, construct an ONNX inference session, compile a hardware NPU graph or execute a tensor test. A dedicated CI gate checks workflow and Docker build commands for prohibited inference entrypoints. Real generation, retrieval and NPU performance tests are manual operations on the board.

Release assets: `bonsai4b-arm64.tar.gz`, `minilm-synap-arm64.tar.gz`, `minilm-cpu-arm64.tar.gz`, `compose.yaml`, `README.md`, `BUILD_COMMIT`, `SHA256SUMS`. Download `BUILD_COMMIT` along with the other assets before checking `SHA256SUMS`; it identifies the exact source commit used for the images.

The standalone `scripts/build-images.sh` command exports the three images, Compose, README and their checksums. The GitHub release workflow adds `BUILD_COMMIT` to those exports and includes it in `SHA256SUMS`.

Earlier tags: `v7.2.1` (configuration only), `v7.2.1-build.1` (v7.2.1 images) and `v7.2.2` (swap-aware images). Don't use the `v7.2.3` release: its Bonsai image passes `--mlock`, which this llama-server rejects, so the model won't start. `v7.2.3-fix.1` replaces it.

A successful CI build doesn't test the SyNAP NPU or inference on real hardware. Verify those on the board.

## Tests

These source, mock and UI checks do not load a model or execute an NPU graph:

```sh
python3 scripts/tests/run_ci_no_inference_test.py
python3 scripts/tests/run_release_test.py
python3 images/minilm-cpu/tests/run_artifact_test.py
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
python3 images/cpu-v7.2.7/tests/run_fallback_test.py
python3 images/cpu-v7.2.8/tests/run_paths_test.py
python3 images/cpu-v7.2.8/tests/run_unlimited_embedding_test.py
python3 images/cpu-v7.2.8/tests/run_npu_entrypoint_test.py
python3 images/cpu-v7.2.8/native/tests/run_native_test.py
node images/cpu-v7.2.8/tests/run_paths_ui_test.js
python3 images/npu-v4.1/tests/run_swap_npu_test.py
```

The old real inference regression scripts remain available for **manual board testing only**, using a local llama-server, disposable GGUF and the lazy KV library. They are not invoked by GitHub Actions or Docker builds:

```sh
python3 images/cpu-v7.2.4/tests/run_lazy_kv_test.py <llama.cpp bin dir> <model.gguf> <liblazykv.so>
python3 images/cpu-v7.2.6/tests/run_runtime_benchmark_test.py <llama.cpp bin dir> <model.gguf>
```

The v7.2.2 test rebuilds the app from the original v7 → v7.1 → v7.2.1 sources, applies the swap patch and checks the start guard, watchdog, container check and startup log against the board's real memory numbers. The v7.2.3 test adds that patch and checks the weight-locking option, the model memory reporting and the NPU timeout and skip. The v4.1 test does the same for the NPU worker.

The v7.2.5 test rebuilds the complete source chain and exercises MTP launch arguments, disabled-mode preflight, persistence, environment defaults, invalid input, failed writes, busy changes, PIN/CSRF protection and request reservation during retrieval/startup. It mocks the physical model and NPU calls; the Docker build separately checks the real ARM64 runtime's supported MTP flags.

The v7.2.6 tests exercise completed-versus-incomplete speed samples, repeated winner selection, cancellation and unchanged saved settings, the physical RAM floor, fast owned-process kill, NPU execution verification, authenticated API access, and emergency stops during model preflight, retrieval and graceful unload. Hardware calls are simulated in these tests; measured performance still comes from running the new Settings tests on the board.

The v7.2.8 checks cover saved native paths, failed-write rollback, overlapping work, emergency cancellation before and after child launch, owned-process termination, finite JSON/progress validation, stale results, tests lasting beyond 60 seconds, privileged startup dropping to the app identity, UI conflicts and honest CPU-reference labels. Disposable child fixtures emit JSON; they perform no model or NPU work. The complete source patch and ARM64 link checks validate integration, while actual numerical compatibility and performance remain on-board tests.

The release regression tests use disposable local Git repositories and fake assets to check source pinning, annotated tags, concurrent tag creation, permission failures, artifact commit mismatches and a tag changing during upload. They verify that the publication step uses an existing tag and that only preparation and publication receive repository write permission.
