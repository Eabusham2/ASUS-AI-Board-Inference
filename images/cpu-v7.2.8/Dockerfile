# All stages compile/package only. Graph compilation and execution happen on the
# router through its tester or live model hooks, never during a GitHub build.
FROM --platform=linux/arm64 ghcr.io/aduggan-syna/astra_dev:kirkstone_5.15_v1.8.0 AS native-build
USER root
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential cmake ninja-build git ca-certificates zlib1g-dev libcurl4-openssl-dev \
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
    fetch_revision synaptics-astra/synap-framework cf7986dbfa328d8d40c5bcc3a62dbe98bc32cc3b /src/synap-framework; \
    fetch_revision PrismML-Eng/llama.cpp d7b28968306207fd176e7ff10796ccb6be607865 /src/prism

RUN set -eu; \
    mkdir -p /opt/bonsai-synap/include /opt/bonsai-synap/lib /usr/share/synap/vxk /opt/bonsai-licenses; \
    cp -a /src/synap-release/include/. /opt/bonsai-synap/include/; \
    for headers in /src/synap-framework/lib/*/inc; do \
      if test -d "$headers"; then cp -a "$headers/." /opt/bonsai-synap/include/; fi; \
    done; \
    cp /src/synap-release/lib/aarch64-oe-dolphin/libovxlib.so \
       /src/synap-release/lib/aarch64-oe-dolphin/libebg_utils.so /opt/bonsai-synap/lib/; \
    cp -L /usr/lib/libsynapnb.so /usr/lib/libtensorflow-lite.so /opt/bonsai-synap/lib/; \
    cp -a /src/synap-release/vxk/dolphin/. /usr/share/synap/vxk/; \
    for project in tim-vx synap-release synap-framework prism; do \
      mkdir -p "/opt/bonsai-licenses/$project"; \
      find "/src/$project" -maxdepth 2 -type f \( -iname 'license*' -o -iname 'notice*' \) \
        -exec cp --parents '{}' "/opt/bonsai-licenses/$project/" \;; \
    done

RUN cmake -S /src/tim-vx -B /src/tim-vx/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/opt/bonsai-synap -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DBUILD_SHARED_LIBS=ON \
      -DTIM_VX_ENABLE_SYNAP=ON -DTIM_VX_USE_EXTERNAL_OVXLIB=ON -DTIM_VX_ENABLE_VIPLITE=OFF \
      -DTIM_VX_ENABLE_TEST=OFF -DTIM_VX_BUILD_EXAMPLES=OFF -DTIM_VX_ENABLE_TENSOR_CACHE=OFF \
      -DTIM_VX_ENABLE_PLATFORM=OFF -DSYNAP_LIBDIR=/opt/bonsai-synap/lib \
      -DSYNAP_INCDIR=/opt/bonsai-synap/include \
    && cmake --build /src/tim-vx/build --parallel 2 \
    && cmake --install /src/tim-vx/build

COPY native /src/bonsai-native
RUN cmake -S /src/bonsai-native -B /src/bonsai-native/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/opt/bonsai-synap -DCMAKE_INSTALL_LIBDIR=lib \
      -DBONSAI_SYNAP_ROOT=/opt/bonsai-synap -DBONSAI_TIMVX_ROOT=/opt/bonsai-synap \
      -DBONSAI_NPU_STUB_BACKEND=OFF \
    && cmake --build /src/bonsai-native/build --parallel 2 \
    && cmake --install /src/bonsai-native/build

COPY collect_sdk_deps.py /src/collect_sdk_deps.py
# Bonsai serves its own authenticated UI. Build Prism's JSON server without the
# unrelated upstream web bundle, whose current assets can outgrow this pin.
RUN python3 /src/collect_sdk_deps.py /opt/bonsai-synap/lib \
    && python3 /src/bonsai-native/patch_prism.py /src/prism --native-dir /src/bonsai-native \
    && cmake -S /src/prism -B /src/prism/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH=/opt/bonsai-synap \
      -DCMAKE_BUILD_RPATH=/opt/bonsai-synap/lib -DCMAKE_INSTALL_RPATH=/opt/bonsai-synap/lib \
      -DGGML_NATIVE=OFF -DGGML_CPU_ARM_ARCH=armv8-a -DGGML_CPU_ALL_VARIANTS=OFF \
      -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DBUILD_SHARED_LIBS=ON \
      -DLLAMA_CURL=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON \
      -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF \
    && cmake --build /src/prism/build --target llama-server --parallel 2
RUN set -eu; \
    mkdir -p /opt/prism/bin /opt/prism/lib; \
    cp /src/prism/build/bin/llama-server /opt/prism/bin/; \
    find /src/prism/build \( -type f -o -type l \) -name '*.so*' -exec cp -P '{}' /opt/prism/lib/ \;

FROM bonsai2-prism-guarded-arm64:v7.2.7-cpu-retrieval
USER root
# Remove the old executable so binary discovery cannot select the unpatched one.
RUN rm -r /opt/prism
COPY --from=native-build /opt/prism/ /opt/prism/
COPY --from=native-build /opt/bonsai-synap/lib/ /opt/bonsai-synap/lib/
COPY --from=native-build /opt/bonsai-synap/bin/bonsai-npu-path-test /opt/bonsai-npu/bonsai-npu-path-test
COPY --from=native-build /usr/share/synap/vxk/ /usr/share/synap/vxk/
COPY --from=native-build /opt/bonsai-licenses/ /usr/share/licenses/bonsai-native/
ENV LD_LIBRARY_PATH=/opt/bonsai-synap/lib:/opt/prism/lib
RUN set -eu; \
    for target in /opt/prism/bin/llama-server /opt/prism/lib/*.so* /opt/bonsai-synap/lib/*.so* /opt/bonsai-npu/bonsai-npu-path-test; do \
      ldd "$target" > /tmp/native-link-check; \
      if grep -q 'not found' /tmp/native-link-check; then cat /tmp/native-link-check; exit 1; fi; \
    done; \
    /opt/bonsai-npu/bonsai-npu-path-test --list > /opt/bonsai-npu/capabilities.json; \
    /opt/prism/bin/llama-server --help > /tmp/prism-help; \
    grep -q -- '--draft-max' /tmp/prism-help; \
    grep -q -- '--load-mode' /tmp/prism-help; \
    rm /tmp/native-link-check /tmp/prism-help
COPY apply_paths_v728.py embedding_patch.py npu_paths.py paths_ui.js paths_ui.html paths_ui.css /tmp/native-v728/
COPY npu_entrypoint.py /app/npu_entrypoint.py
RUN /usr/bin/python3 /tmp/native-v728/apply_paths_v728.py /app \
    && /usr/bin/python3 -m py_compile /app/supervisor.py /app/authchat.py /app/npu_paths.py /app/npu_settings.py /app/emergency.py /app/npu_entrypoint.py \
    && rm -r /tmp/native-v728
# The entrypoint grants only this container's device node, then permanently drops
# to the existing app uid. Compose provides only the three startup capabilities.
ENTRYPOINT ["/usr/bin/python3", "/app/npu_entrypoint.py"]
LABEL org.opencontainers.image.version="7.2.8-native-npu" \
      org.opencontainers.image.description="Optional measured native SyNAP paths, on-board NPU tester and unlimited NPU test duration"
