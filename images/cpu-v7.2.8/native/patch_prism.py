#!/usr/bin/env python3
"""Add native SyNAP hooks to the exact PrismML source pinned by the image.

This patches source and build metadata only. It never loads or runs a model.
Every anchor is unique and checked so an upstream source change fails the build.
"""
import argparse
from pathlib import Path
import re
import shutil

VERSION = 'bonsai-native-npu-v728-1'


def replace_once(text, old, new, label):
    if text.count(old) != 1:
        raise RuntimeError('Pinned Prism source anchor mismatch: ' + label)
    return text.replace(old, new, 1)


def function(text, signature, transform):
    start = text.index(signature)
    opening = text.index('{', start)
    level = 1
    end = opening + 1
    while level:
        if end >= len(text):
            raise RuntimeError('Unclosed function: ' + signature)
        level += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[:opening + 1] + transform(text[opening + 1:end - 1]) + text[end - 1:]


def patch(root, native):
    destination = root / 'bonsai_npu'
    marker = destination / 'patch-version.txt'
    if marker.exists():
        if marker.read_text().strip() != VERSION:
            raise RuntimeError('A different Bonsai native source patch is already installed')
        print('Pinned Prism native hooks already installed')
        return
    changes = {}
    cpu_path = root / 'ggml/src/ggml-cpu/ggml-cpu.c'
    cpu = cpu_path.read_text()
    cpu = '#include "bonsai_npu_bridge.h"\n' + cpu
    declaration = '''
// Bonsai native NPU hooks; no hardware is touched when paths are disabled.
int bonsai_npu_interested(const struct ggml_tensor * node);
int bonsai_npu_begin(struct ggml_tensor * node, void ** cookie);
void bonsai_npu_end(struct ggml_tensor * node, void * cookie, double cpu_ms);

'''
    cpu = replace_once(cpu, 'struct ggml_threadpool {', declaration + '''struct ggml_threadpool {
    // Accessed only by worker 0, with graph-worker barriers for publication.
    void * bonsai_npu_cookie;
    bool bonsai_npu_handled;
    int64_t bonsai_npu_cpu_started;
''', 'CPU threadpool declaration')
    cpu = replace_once(cpu, '        const struct ggml_tensor * mul_w = (mul_node->src[0] == node)',
                       '        if (bonsai_npu_interested(mul_node)) { return 0; }\n'
                       '        const struct ggml_tensor * mul_w = (mul_node->src[0] == node)', 'CPU fusion guard')
    old_compute = '''        const int n_fused = ggml_cpu_try_fuse_ops(cgraph, node_n, &params, cplan);
        if (n_fused > 0) {
            node_n += n_fused;
        } else {
            ggml_compute_forward(&params, node);
        }'''
    new_compute = '''        if (!cplan->use_ref && bonsai_npu_interested(node)) {
            if (state->ith == 0) {
                tp->bonsai_npu_cookie = NULL;
                tp->bonsai_npu_handled = bonsai_npu_begin(node, &tp->bonsai_npu_cookie) != 0;
            }
            ggml_barrier(tp);
            const bool bonsai_compare = tp->bonsai_npu_cookie != NULL;
            if (!tp->bonsai_npu_handled) {
                if (state->ith == 0 && bonsai_compare) {
                    tp->bonsai_npu_cpu_started = ggml_time_us();
                }
                ggml_compute_forward(&params, node);
            }
            if (bonsai_compare) {
                ggml_barrier(tp);
                if (state->ith == 0) {
                    const double cpu_ms = (ggml_time_us() - tp->bonsai_npu_cpu_started) / 1000.0;
                    bonsai_npu_end(node, tp->bonsai_npu_cookie, cpu_ms);
                    tp->bonsai_npu_cookie = NULL;
                }
                ggml_barrier(tp);
            }
        } else {
            const int n_fused = ggml_cpu_try_fuse_ops(cgraph, node_n, &params, cplan);
            if (n_fused > 0) {
                node_n += n_fused;
            } else {
                ggml_compute_forward(&params, node);
            }
        }'''
    cpu = replace_once(cpu, old_compute, new_compute, 'CPU graph compute loop')
    changes[cpu_path] = cpu

    quant_path = root / 'ggml/src/ggml-quants.c'
    quant = '#include "bonsai_npu_bridge.h"\n' + quant_path.read_text()
    def decoder(body):
        prologue = '''
    struct bonsai_npu_job * bonsai_job = NULL;
    const uint32_t bonsai_paths = bonsai_npu_enabled() & (BONSAI_NPU_UNPACK | BONSAI_NPU_SCALE);
    if (bonsai_paths && k > 0) {
        const int64_t bonsai_call_started = ggml_time_us();
        const struct bonsai_npu_request request = {
            BONSAI_NPU_ABI, bonsai_paths, BONSAI_NPU_PQ2_DEQUANT,
            (size_t) k, 0, 0, x, NULL, NULL
        };
        bonsai_job = bonsai_npu_compute(&request, 0);
        if (bonsai_job && bonsai_npu_approved(bonsai_job)) {
            memcpy(y, bonsai_npu_output(bonsai_job), (size_t) k * sizeof(float));
            const double all_ms = (ggml_time_us() - bonsai_call_started) / 1000.0;
            const double covered_ms = bonsai_npu_elapsed_ms(bonsai_job) + bonsai_npu_compile_ms(bonsai_job);
            if (all_ms > covered_ms) { bonsai_npu_add_elapsed(bonsai_job, all_ms - covered_ms); }
            bonsai_npu_used(bonsai_job);
            bonsai_npu_free(bonsai_job);
            return;
        }
        if (bonsai_job && !bonsai_npu_stage_output(bonsai_job, sizeof(float), 0)) {
            bonsai_npu_free(bonsai_job);
            bonsai_job = NULL;
        }
        if (bonsai_job) {
            const double all_ms = (ggml_time_us() - bonsai_call_started) / 1000.0;
            const double covered_ms = bonsai_npu_elapsed_ms(bonsai_job) + bonsai_npu_compile_ms(bonsai_job);
            if (all_ms > covered_ms) { bonsai_npu_add_elapsed(bonsai_job, all_ms - covered_ms); }
        }
    }
    const int64_t bonsai_cpu_started = bonsai_job ? ggml_time_us() : 0;
'''
        epilogue = '''
    if (bonsai_job) {
        bonsai_npu_finish(bonsai_job, y, (size_t) k * sizeof(float),
                          (ggml_time_us() - bonsai_cpu_started) / 1000.0, 1);
        bonsai_npu_free(bonsai_job);
    }
'''
        return prologue + body + epilogue
    quant = function(quant, 'void dequantize_row_pq2_0(', decoder)
    changes[quant_path] = quant

    # Mark only genuine Hadamard sign transforms. Ordinary MUL and model scale
    # tensors are not re-labelled as these paths.
    for relative in ('src/llama-graph.cpp', 'src/models/qwen35.cpp'):
        path = root / relative
        text = path.read_text()
        pattern = r'(?m)^(\s*)(\w+) = ggml_mul\(ctx0, [^\n]+\.signs\);$'
        def mark(match):
            source = re.search(r', ([^,()]+)\);$', match.group(0)).group(1)
            # graph_get_cb() renames outputs, including inverse-embedding
            # transforms. Its immutable sign-vector input retains this tag.
            return (match.group(0) + '\n' + match.group(1) + 'ggml_set_name(' + source + ', "bonsai_npu_signs");'
                    + '\n' + match.group(1) + 'ggml_set_name(' + match.group(2) + ', "bonsai_npu_sign");')
        text, count = re.subn(pattern, mark, text)
        # qwen35 also has inv->signs in its chained MTP graph.
        text, extra = re.subn(r'(?m)^(\s*)(\w+) = ggml_mul\(ctx0, [^\n]+->signs\);$', mark, text)
        if count + extra < 1:
            raise RuntimeError('Pinned Hadamard sign transform anchor missing in ' + relative)
        changes[path] = text

    sampler_path = root / 'src/llama-sampler.cpp'
    sampler = '#include "bonsai_npu_bridge.h"\n' + sampler_path.read_text()
    # Helpers stage input/output arrays without changing IDs, ordering or RNG.
    helpers = '''
struct bonsai_sampler_probe {
    bonsai_npu_job * job = nullptr;
    std::vector<float> logits;
    ~bonsai_sampler_probe() { bonsai_npu_free(job); }
    void begin(llama_token_data_array * cur_p, uint32_t operation) {
        if (!(bonsai_npu_enabled() & BONSAI_NPU_SAMPLING) || cur_p->size == 0) { return; }
        try {
        const bonsai_npu_request policy_request = {BONSAI_NPU_ABI, BONSAI_NPU_SAMPLING, operation,
                                                   cur_p->size, 0, 0, cur_p->data, nullptr, nullptr};
        if (!bonsai_npu_would_try(&policy_request)) { return; }
        const int64_t started = ggml_time_us();
        logits.reserve(cur_p->size);
        for (size_t i = 0; i < cur_p->size; ++i) { logits.push_back(cur_p->data[i].logit); }
        const bonsai_npu_request request = {BONSAI_NPU_ABI, BONSAI_NPU_SAMPLING, operation,
                                            cur_p->size, 0, 0, logits.data(), nullptr, nullptr};
        job = bonsai_npu_compute(&request, 0);
        if (job && !bonsai_npu_approved(job)) {
            const size_t stride = operation == BONSAI_NPU_ARGMAX ? sizeof(int32_t) : sizeof(llama_token_data);
            const size_t offset = operation == BONSAI_NPU_ARGMAX ? 0 : offsetof(llama_token_data, p);
            if (!bonsai_npu_stage_output(job, stride, offset)) {
                bonsai_npu_free(job);
                job = nullptr;
            }
        }
        if (job) {
            const double all_ms = (ggml_time_us() - started) / 1000.0;
            const double covered_ms = bonsai_npu_elapsed_ms(job) + bonsai_npu_compile_ms(job);
            if (all_ms > covered_ms) { bonsai_npu_add_elapsed(job, all_ms - covered_ms); }
        }
        } catch (...) {
            bonsai_npu_free(job);
            job = nullptr;
            logits.clear();
        }
    }
};

'''
    sampler = replace_once(sampler, 'static void llama_sampler_softmax_impl(', helpers + 'static void llama_sampler_softmax_impl(', 'sampler helper')
    def softmax(body):
        # Keep sorting before the probe. The exact original max/exp/sum/divide
        # loops below are the runtime calibration baseline.
        anchor = '    float max_l = cur_p->data[0].logit;'
        prefix = '''    bonsai_sampler_probe bonsai_probe;
    bonsai_probe.begin(cur_p, BONSAI_NPU_SOFTMAX);
    if (bonsai_probe.job && bonsai_npu_approved(bonsai_probe.job)) {
        const int64_t copy_started = ggml_time_us();
        const float * probabilities = static_cast<const float *>(bonsai_npu_output(bonsai_probe.job));
        for (size_t i = 0; i < cur_p->size; ++i) { cur_p->data[i].p = probabilities[i]; }
        bonsai_npu_add_elapsed(bonsai_probe.job, (ggml_time_us() - copy_started) / 1000.0);
        bonsai_npu_used(bonsai_probe.job);
        return;
    }
    const int64_t bonsai_cpu_started = bonsai_probe.job ? ggml_time_us() : 0;
'''
        body = replace_once(body, anchor, prefix + anchor, 'softmax CPU baseline')
        return body + '''
    if (bonsai_probe.job) {
        const double cpu_ms = (ggml_time_us() - bonsai_cpu_started) / 1000.0;
        for (size_t i = 0; i < cur_p->size; ++i) { bonsai_probe.logits[i] = cur_p->data[i].p; }
        bonsai_npu_finish(bonsai_probe.job, bonsai_probe.logits.data(), cur_p->size * sizeof(float), cpu_ms, 1);
    }
'''
    sampler = function(sampler, 'static void llama_sampler_softmax_impl(', softmax)
    def greedy(body):
        return '''
    bonsai_sampler_probe bonsai_probe;
    bonsai_probe.begin(cur_p, BONSAI_NPU_ARGMAX);
    if (bonsai_probe.job && bonsai_npu_approved(bonsai_probe.job)) {
        int32_t index;
        memcpy(&index, bonsai_npu_output(bonsai_probe.job), sizeof(index));
        if (index >= 0 && (size_t) index < cur_p->size) {
            cur_p->selected = index;
            bonsai_npu_used(bonsai_probe.job);
            return;
        }
    }
    const int64_t bonsai_cpu_started = bonsai_probe.job ? ggml_time_us() : 0;
''' + body + '''
    if (bonsai_probe.job) {
        const int32_t reference = (int32_t) cur_p->selected;
        bonsai_npu_finish(bonsai_probe.job, &reference, sizeof(reference),
                          (ggml_time_us() - bonsai_cpu_started) / 1000.0, 1);
    }
'''
    sampler = function(sampler, 'static void llama_sampler_greedy_apply(', greedy)
    changes[sampler_path] = sampler

    cmake_path = root / 'CMakeLists.txt'
    cmake = cmake_path.read_text()
    cmake += '''
# Bonsai native SyNAP paths. The SDK bridge is built and installed separately.
find_path(BONSAI_NPU_INCLUDE_DIR bonsai_npu_bridge.h REQUIRED)
find_library(BONSAI_NPU_BRIDGE_LIBRARY NAMES bonsai_npu_bridge REQUIRED)
add_library(bonsai_npu_bridge_import SHARED IMPORTED GLOBAL)
set_target_properties(bonsai_npu_bridge_import PROPERTIES
    IMPORTED_LOCATION "${BONSAI_NPU_BRIDGE_LIBRARY}"
    INTERFACE_INCLUDE_DIRECTORIES "${BONSAI_NPU_INCLUDE_DIR}")
foreach(bonsai_target IN ITEMS ggml-base ggml-cpu llama)
    if(NOT TARGET ${bonsai_target})
        message(FATAL_ERROR "Bonsai native paths require the pinned single CPU backend")
    endif()
    target_link_libraries(${bonsai_target} PRIVATE bonsai_npu_bridge_import)
endforeach()
target_sources(ggml-cpu PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/bonsai_npu/llama_hook.cpp")
target_include_directories(ggml-cpu PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/bonsai_npu")
'''
    changes[cmake_path] = cmake
    # No source mutation occurs until all anchors and native inputs validate.
    for name in ('llama_hook.cpp', 'bonsai_npu_bridge.h'):
        if not (native / name).is_file():
            raise RuntimeError('Missing native source: ' + name)
    destination.mkdir(parents=True, exist_ok=True)
    for name in ('llama_hook.cpp', 'bonsai_npu_bridge.h'):
        shutil.copyfile(native / name, destination / name)
    for path, text in changes.items():
        path.write_text(text)
    marker.write_text(VERSION + '\n')
    print('Installed pinned Prism native SyNAP hooks; no inference executed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('--native-dir', type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    patch(args.source.resolve(), args.native_dir.resolve())
