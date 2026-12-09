# Native SyNAP generation paths

These targets provide the native bridge used by the patched PrismML runtime and
the on-device NPU tester:

- `libbonsai_npu_bridge.so` from `bridge.cpp`, with public API `bonsai_npu_bridge.h`.
- `bonsai-npu-path-test` from `path_test.cpp`.

Building and linking these targets does not load a model or execute inference.
GitHub workflows may read the tester's static `--list` metadata, which reports
`hardware_checked: false` and does not initialize a device or graph. Hardware
test invocations with `--path`, `Graph::Compile()`, `Graph::Run()`,
`Network::predict()`, and language-model generation belong on the router.
Successful compilation and static metadata do not establish hardware
compatibility, numerical correctness on the NPU, or a speed improvement.

## Pinned build inputs

The SDK components match the Astra release used by the existing worker image,
`ghcr.io/aduggan-syna/astra_dev:kirkstone_5.15_v1.8.0`. The live hooks also require
the separately pinned PrismML runtime:

| Component | Repository | Revision |
| --- | --- | --- |
| SyNAP-enabled TIM-VX | `synaptics-synap/TIM-VX` | `b0dc5d7436e7c4c09ac83fa1c3e16ef101884a3b` |
| SL1680 prebuilts and shader resources | `synaptics-astra/synap-release` | `7b5c2b4c6449c25f703f796c11e2efe71cc3376b` |
| Matching framework headers | `synaptics-astra/synap-framework` | `cf7986dbfa328d8d40c5bcc3a62dbe98bc32cc3b` |
| PrismML runtime patched for the live hooks | `PrismML-Eng/llama.cpp` | `d7b28968306207fd176e7ff10796ccb6be607865` |

The SDK revisions and options come from the official
[Astra version manifest](https://github.com/synaptics-astra/meta-synaptics/blob/5cc32c89b07c58c5d00ea6f39877f9b80cd07c46/conf/syna-versions.conf)
and [TIM-VX recipe](https://github.com/synaptics-astra/meta-synaptics/blob/5cc32c89b07c58c5d00ea6f39877f9b80cd07c46/recipes-synap/tim-vx/tim-vx_syna-1.1.88-1_git.bb).
The image itself contains `libsynapnb.so` and the shader resources but does not
explicitly install TIM-VX or the required development headers; see its
[Dockerfile](https://github.com/aduggan-syna/astra_dev/blob/c55ebd6ce37a4bf7d6711f23547824e195cb3c38/Dockerfile).

## ARM64 SDK and bridge build recipe

The production image is defined in [the parent Dockerfile](../Dockerfile), with
`images/cpu-v7.2.8` as its build context. The following standalone example builds
the SDK and bridge using the repository root as its context. The Prism patch and
application integration are described below. Retain the dependency repositories'
license files when packaging their binaries.

```dockerfile
FROM --platform=linux/arm64 ghcr.io/aduggan-syna/astra_dev:kirkstone_5.15_v1.8.0 AS npu-native-build
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake ninja-build git ca-certificates zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    fetch_revision() { \
      git init "$3"; \
      git -C "$3" remote add origin "https://github.com/$1.git"; \
      git -C "$3" fetch --depth=1 origin "$2"; \
      git -C "$3" checkout --detach FETCH_HEAD; \
      test "$(git -C "$3" rev-parse HEAD)" = "$2"; \
    }; \
    mkdir -p /src; \
    fetch_revision synaptics-synap/TIM-VX b0dc5d7436e7c4c09ac83fa1c3e16ef101884a3b /src/tim-vx; \
    fetch_revision synaptics-astra/synap-release 7b5c2b4c6449c25f703f796c11e2efe71cc3376b /src/synap-release; \
    fetch_revision synaptics-astra/synap-framework cf7986dbfa328d8d40c5bcc3a62dbe98bc32cc3b /src/synap-framework

RUN set -eu; \
    mkdir -p /opt/bonsai-synap/include /opt/bonsai-synap/lib /usr/share/synap/vxk; \
    cp -a /src/synap-release/include/. /opt/bonsai-synap/include/; \
    for headers in /src/synap-framework/lib/*/inc; do \
      if test -d "$headers"; then cp -a "$headers/." /opt/bonsai-synap/include/; fi; \
    done; \
    cp /src/synap-release/lib/aarch64-oe-dolphin/libovxlib.so \
       /src/synap-release/lib/aarch64-oe-dolphin/libebg_utils.so \
       /opt/bonsai-synap/lib/; \
    cp -L /usr/lib/libsynapnb.so /usr/lib/libtensorflow-lite.so /opt/bonsai-synap/lib/; \
    cp -a /src/synap-release/vxk/dolphin/. /usr/share/synap/vxk/

RUN cmake -S /src/tim-vx -B /src/tim-vx/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/opt/bonsai-synap \
      -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
      -DBUILD_SHARED_LIBS=ON \
      -DTIM_VX_ENABLE_SYNAP=ON \
      -DTIM_VX_USE_EXTERNAL_OVXLIB=ON \
      -DTIM_VX_ENABLE_VIPLITE=OFF \
      -DTIM_VX_ENABLE_TEST=OFF \
      -DTIM_VX_BUILD_EXAMPLES=OFF \
      -DTIM_VX_ENABLE_TENSOR_CACHE=OFF \
      -DTIM_VX_ENABLE_PLATFORM=OFF \
      -DSYNAP_LIBDIR=/opt/bonsai-synap/lib \
      -DSYNAP_INCDIR=/opt/bonsai-synap/include \
    && cmake --build /src/tim-vx/build --parallel 2 \
    && cmake --install /src/tim-vx/build

COPY images/cpu-v7.2.8/native /src/bonsai-native
RUN cmake -S /src/bonsai-native -B /src/bonsai-native/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/opt/bonsai-synap \
      -DCMAKE_INSTALL_LIBDIR=lib \
      -DBONSAI_SYNAP_ROOT=/opt/bonsai-synap \
      -DBONSAI_TIMVX_ROOT=/opt/bonsai-synap \
      -DBONSAI_NPU_STUB_BACKEND=OFF \
    && cmake --build /src/bonsai-native/build --parallel 2 \
    && cmake --install /src/bonsai-native/build
```

The runtime stage needs `/opt/bonsai-synap/lib/` copied to its library directory,
`bonsai-npu-path-test` copied to its executable directory, and
`/usr/share/synap/vxk/` copied to the same location. For example:

```dockerfile
COPY --from=npu-native-build /opt/bonsai-synap/lib/ /usr/local/lib/
COPY --from=npu-native-build /opt/bonsai-synap/bin/bonsai-npu-path-test /usr/local/bin/
COPY --from=npu-native-build /usr/share/synap/vxk/ /usr/share/synap/vxk/
RUN ldconfig
```

Check the installed shared libraries with `readelf -d` or `ldd` during the build
and fail packaging if any dependency is missing. Preserve the same Astra ABI and
the `/dev/synap` device mapping in the runtime container. The source recipe for
the [shader resource layout](https://github.com/synaptics-astra/meta-synaptics/blob/5cc32c89b07c58c5d00ea6f39877f9b80cd07c46/recipes-devtools/synasdk/synasdk-synap-models_git.bb)
installs the SL1680 `dolphin` resources without an extra `dolphin` directory.

The native CMake project derives build-time SDK search directories from the
resolved TIM-VX, OVXLIB, SyNAP, and EBG libraries. It propagates those libraries
as link-only dependencies and supplies Linux `-rpath-link` plus build RPATHs for
the bridge and tester. A standalone build therefore needs no extra
`CMAKE_BUILD_RPATH` setting or `LD_LIBRARY_PATH` merely to link the tester when
the SDK is in a non-system prefix. Installed binaries retain relative RPATHs;
the runtime still needs the packaged SDK library directory configured through
`ldconfig` or `LD_LIBRARY_PATH`, including the vendor libraries' dependencies.

## Shipped Prism integration

The [production Dockerfile](../Dockerfile) runs
[collect_sdk_deps.py](../collect_sdk_deps.py) to collect the vendor libraries'
non-system dependencies, then applies [patch_prism.py](patch_prism.py) to the
pinned PrismML source. The patch connects the bridge to the CPU graph worker,
PQ2 row decoder, marked sign transforms, and samplers. Building the standalone
bridge alone does not install those live runtime hooks.

Prism is built with `CMAKE_PREFIX_PATH=/opt/bonsai-synap`, shared libraries, and
the ARMv8 CPU backend. Both `LLAMA_BUILD_UI=OFF` and
`LLAMA_USE_PREBUILT_UI=OFF` are required to disable upstream UI provisioning.
The JSON server remains available; Bonsai supplies its own authenticated UI.

The packaged runtime puts the patched server and its libraries under
`/opt/prism`, the native SDK and bridge libraries under `/opt/bonsai-synap/lib`,
and the tester under `/opt/bonsai-npu`. Build checks resolve shared-library
dependencies with `ldd`, read the server's `--help`, and write the tester's
static `--list` output to `/opt/bonsai-npu/capabilities.json`.

## Native graph contract

Create graphs with `Context::Create()->CreateGraph()` **without a compile-options
argument**. The pinned fork's no-argument overload chooses `GraphSynap`; its
options overload instead constructs `GraphImpl`. See
[context.cc](https://github.com/synaptics-synap/TIM-VX/blob/b0dc5d7436e7c4c09ac83fa1c3e16ef101884a3b/src/tim/vx/context.cc).

On the router, `GraphSynap::Compile()` converts the graph into NBG and then EBG
and loads it using the SyNAP framework. `Run()` calls `Network::predict()`.
It copies inputs and outputs internally, so end-to-end speed measurements must
include those copies. Cache compiled graphs by operation, shape, and dtype; do
not recompile on every token. See the
[native SyNAP graph implementation](https://github.com/synaptics-synap/TIM-VX/blob/b0dc5d7436e7c4c09ac83fa1c3e16ef101884a3b/src/tim/vx/synap/graph_synap.cc).

## Live path coverage

All seven saved switches default to off. Enabling a switch permits eligible
operations to enter calibration; unsupported types or shapes retain the CPU
implementation. The scope implemented by [llama_hook.cpp](llama_hook.cpp),
[patch_prism.py](patch_prism.py), and [bridge.cpp](bridge.cpp) is:

| Switch | Live operation and limits |
| --- | --- |
| `prefill` | Tiled multi-token PQ2 matrix operations for prompts and MTP verification, retaining the original Q8 activation rounding. The transformer scheduler stays on the CPU. |
| `unpack` | PQ2 row decoding, including eligible embedding reads. Fused SIMD matrix-dot unpacking stays on the CPU. |
| `scale` | Block-scale multiplication during PQ2 row decoding. It can run independently or fuse with `unpack`; fused SIMD matrix-dot scaling stays on the CPU. |
| `sign` | Marked Hadamard activation and inverse-embedding sign-vector multiplications. |
| `activation` | Eligible F32 SiLU, sigmoid, softplus, and SwiGLU operations. |
| `kv` | Packed Q4 cache-row updates. Exact quantization, indexing, cache allocation, and recurrent-state management stay on the CPU; candidate cache tiles are compared exactly before live writes. |
| `sampling` | Argmax and softmax. Candidate IDs, top-p ordering and cumulative filtering, and random selection stay on the CPU. |

When both `unpack` and `scale` are enabled, the decoder uses a combined graph.
The on-board tester exposes this additional case as `unpack_scale`; it is not
an eighth saved switch. [The tester controller](../npu_paths.py) automatically
adds this case whenever both paths are selected, including **Test All**. The
[native case](path_test.cpp) checks the combined PQ2 unpack-and-scale operation
over 2,560 weights, alongside the two independent path tests.

## On-board tests and runtime calibration

Use Bonsai's NPU tester to run hardware checks with its idle-state, cancellation,
and memory guards. It invokes `bonsai-npu-path-test --path <name> --iterations 12`
on the router and includes the combined case described above when applicable.
The standalone CLI accepts 1–1,000 iterations and defaults to 12. Each operation
has one discarded timing warm-up whose output is still checked. The tester has
no overall duration limit; cancellation and emergency memory handling remain
available through the application.

The [native harness](path_test.cpp) emits JSON progress and a final result.
`npu_executed` records successful device execution; `passed` requires execution,
correct output, and completion of every requested sample. The reported CPU
baseline is `reference`, and `profitable` requires a measured ratio of at least
1.03 against that reference. Results explicitly set
`runtime_calibration_required: true`. A passing standalone test does not approve
a model operation for routing or change the saved switches.

Live routing is decided separately for each operation/shape in the model
process. It requires three correct, faster comparisons against the original
optimized CPU kernel, with a minimum speed ratio of 1.03. Timing includes input
preparation, transfers, NPU execution, output readback, and destination-copy
work. Graph compilation is reported separately. During calibration, the first
call after compilation is checked for correctness without counting toward speed approval.
An operation/shape rejected by calibration remains blocked for that model process.
End-to-end model throughput still requires measurement on the router.

Sampling calibration checks both each probability and the whole distribution.
Softmax must meet the per-entry bound
`abs(cpu - npu) <= 2e-5 + 3e-4 * abs(cpu)` and the aggregate bound
`sum(abs(cpu - npu)) <= 2e-4`. Every returned softmax also undergoes finite-value,
range `[0, 1]`, and normalization checks. The aggregate check prevents small
per-token errors from accumulating into a large redistribution of probability
mass. [CPU-only regression coverage](tests/reference_test.cpp) includes a
65,536-entry case that accepts rounding-scale differences and rejects a
normalized result that moves half the probability mass.

## Local reference build

```sh
cmake -S images/cpu-v7.2.8/native -B /tmp/bonsai-npu-reference \
  -DBONSAI_NPU_STUB_BACKEND=ON -DCMAKE_BUILD_TYPE=Debug
cmake --build /tmp/bonsai-npu-reference --parallel 2
```

This mode defines `BONSAI_NPU_STUB_BACKEND=1` for both targets and requires no
vendor SDK. Its results must remain explicitly CPU reference results with no NPU
execution claim. [run_native_test.py](tests/run_native_test.py) covers reference
math, calibration rejection, patch contracts, and static metadata; its tester
invocation uses only `--list`. Hardware validation is not registered as a CTest
or build step.
