# Native SyNAP generation paths

These targets provide the native bridge used by the patched PrismML runtime and
the on-device NPU tester:

- `libbonsai_npu_bridge.so` from `bridge.cpp`, with public API `bonsai_npu_bridge.h`.
- `bonsai-npu-path-test` from `path_test.cpp`.

Building and linking these targets does not load a model or execute inference.
GitHub workflows must not run the hardware tester, `Graph::Compile()`,
`Graph::Run()`, `Network::predict()`, or a language-model generation command.
Hardware capability, correctness, and speed are measured on the router.

## Pinned SDK inputs

Use the sources from the same Astra release as the existing worker image,
`ghcr.io/aduggan-syna/astra_dev:kirkstone_5.15_v1.8.0`:

| Component | Repository | Revision |
| --- | --- | --- |
| SyNAP-enabled TIM-VX | `synaptics-synap/TIM-VX` | `b0dc5d7436e7c4c09ac83fa1c3e16ef101884a3b` |
| SL1680 prebuilts and shader resources | `synaptics-astra/synap-release` | `7b5c2b4c6449c25f703f796c11e2efe71cc3376b` |
| Matching framework headers | `synaptics-astra/synap-framework` | `cf7986dbfa328d8d40c5bcc3a62dbe98bc32cc3b` |

These revisions and options come from the official
[Astra version manifest](https://github.com/synaptics-astra/meta-synaptics/blob/5cc32c89b07c58c5d00ea6f39877f9b80cd07c46/conf/syna-versions.conf)
and [TIM-VX recipe](https://github.com/synaptics-astra/meta-synaptics/blob/5cc32c89b07c58c5d00ea6f39877f9b80cd07c46/recipes-synap/tim-vx/tim-vx_syna-1.1.88-1_git.bb).
The image itself contains `libsynapnb.so` and the shader resources but does not
explicitly install TIM-VX or the required development headers; see its
[Dockerfile](https://github.com/aduggan-syna/astra_dev/blob/c55ebd6ce37a4bf7d6711f23547824e195cb3c38/Dockerfile).

## ARM64 Docker build recipe

The following is a build-stage recipe, to be incorporated into the image's
Dockerfile with the repository root as build context. It never runs inference.
Retain the dependency repositories' license files when packaging their binaries.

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

## Local reference build

```sh
cmake -S images/cpu-v7.2.8/native -B /tmp/bonsai-npu-reference \
  -DBONSAI_NPU_STUB_BACKEND=ON -DCMAKE_BUILD_TYPE=Debug
cmake --build /tmp/bonsai-npu-reference --parallel 2
```

This mode defines `BONSAI_NPU_STUB_BACKEND=1` for both targets and requires no
vendor SDK. Its results must remain explicitly CPU reference results with no NPU
execution claim. Hardware validation is not registered as a CTest or build step.
