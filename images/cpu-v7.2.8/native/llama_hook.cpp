// Compiled into the pinned ggml-cpu target. The outer CPU worker loop supplies
// barriers around begin/end so a cache update never races a CPU row writer.
#include "bonsai_npu_bridge.h"
#include "ggml.h"
#include "ggml-cpu.h"
#include "ggml-backend.h"
#include "ggml-impl.h"
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using Clock = std::chrono::steady_clock;
double elapsed(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}
using Job = std::unique_ptr<bonsai_npu_job, decltype(&bonsai_npu_free)>;
struct CacheCheck {
    std::vector<float> reference;
    uint8_t * destination;
    std::vector<uint8_t> row;
};
struct Pending {
    std::vector<Job> jobs;
    std::vector<CacheCheck> checks;
    std::map<size_t, std::vector<float>> tiles;
    uint8_t * cache = nullptr;
    size_t row_bytes = 0;
    uint32_t paths = 0;
    std::vector<uint8_t> copy_scratch;
};
bool plain_f32(const ggml_tensor * tensor) {
    return tensor && tensor->type == GGML_TYPE_F32 && tensor->data && ggml_is_contiguous(tensor);
}
uint32_t paths_for(const ggml_tensor * node) {
    const uint32_t enabled = bonsai_npu_enabled();
    switch (node->op) {
        case GGML_OP_MUL_MAT:
            return (enabled & BONSAI_NPU_PREFILL) && node->src[0] && node->src[0]->type == GGML_TYPE_PQ2_0 &&
                   node->src[1] && node->src[1]->ne[1] > 1 ? BONSAI_NPU_PREFILL : 0;
        case GGML_OP_MUL:
            return (enabled & BONSAI_NPU_SIGN) &&
                   (std::strncmp(node->name, "bonsai_npu_sign", 15) == 0 ||
                    (node->src[1] && std::strcmp(node->src[1]->name, "bonsai_npu_signs") == 0)) ? BONSAI_NPU_SIGN : 0;
        case GGML_OP_UNARY:
            if (enabled & BONSAI_NPU_ACTIVATION) {
                const auto op = ggml_get_unary_op(node);
                if (op == GGML_UNARY_OP_SILU || op == GGML_UNARY_OP_SIGMOID || op == GGML_UNARY_OP_SOFTPLUS)
                    return BONSAI_NPU_ACTIVATION;
            }
            return 0;
        case GGML_OP_GLU:
            return (enabled & BONSAI_NPU_ACTIVATION) && ggml_get_glu_op(node) == GGML_GLU_OP_SWIGLU ? BONSAI_NPU_ACTIVATION : 0;
        case GGML_OP_SET_ROWS:
            return (enabled & BONSAI_NPU_KV) && node->type == GGML_TYPE_Q4_0 ? BONSAI_NPU_KV : 0;
        default: return 0;
    }
}

void ensure(bool condition, const char * message) {
    if (!condition) throw std::runtime_error(message);
}

void prepare_cache(ggml_tensor * node, Pending & pending) {
    const auto * source = node->src[0];
    const auto * indices = node->src[1];
    ensure(plain_f32(source) && indices && indices->data && ggml_is_contiguous(indices) &&
           (indices->type == GGML_TYPE_I32 || indices->type == GGML_TYPE_I64), "Unsupported cache input or index type");
    ensure(source->ne[2] == 1 && source->ne[3] == 1 && node->ne[2] == 1 && node->ne[3] == 1 &&
           indices->ne[1] == 1 && indices->ne[2] == 1 && indices->ne[3] == 1,
           "Multistream cache writes retain the original CPU kernel");
    ensure(source->ne[0] == node->ne[0] && source->ne[0] % 32 == 0 && source->ne[1] == indices->ne[0],
           "Unsupported Q4 cache row layout");
    const size_t row_bytes = ggml_row_size(GGML_TYPE_Q4_0, source->ne[0]);
    ensure(node->data && node->nb[1] == row_bytes && row_bytes <= 1024 * 1024,
           "Unsupported Q4 cache stride or row size");
    const auto quantize = ggml_get_type_traits_cpu(GGML_TYPE_Q4_0)->from_float;
    ensure(quantize != nullptr, "Original Q4 quantizer unavailable");
    if (node->ne[1] % 4 == 0) {
        const bonsai_npu_request policy_request{BONSAI_NPU_ABI, BONSAI_NPU_KV, BONSAI_NPU_CACHE_ROW,
                                               row_bytes, 4, 0, node->data, source->data, indices->data};
        if (!bonsai_npu_would_try(&policy_request))
            throw std::runtime_error("Q4 cache update shape retained on CPU after calibration");
    }
    const size_t count = static_cast<size_t>(source->ne[1]);
    std::vector<size_t> rows;
    std::set<size_t> unique;
    for (size_t i = 0; i < count; ++i) {
        int64_t row = indices->type == GGML_TYPE_I64 ? static_cast<const int64_t *>(indices->data)[i]
                                                    : static_cast<const int32_t *>(indices->data)[i];
        ensure(row >= 0 && row < node->ne[1], "Out-of-range cache index");
        ensure(unique.insert(static_cast<size_t>(row)).second, "Overlapping cache indices retain the CPU write semantics");
        rows.push_back(static_cast<size_t>(row));
    }
    pending.cache = static_cast<uint8_t *>(node->data);
    pending.row_bytes = row_bytes;
    for (size_t i = 0; i < rows.size(); ++i) {
        const size_t tile_start = rows[i] / 4 * 4;
        const size_t tile_rows = std::min<size_t>(4, static_cast<size_t>(node->ne[1]) - tile_start);
        auto & tile = pending.tiles[tile_start];
        if (tile.empty()) {
            tile.resize(tile_rows * row_bytes);
            const uint8_t * data = pending.cache + tile_start * row_bytes;
            for (size_t byte = 0; byte < tile.size(); ++byte) tile[byte] = data[byte];
        }
        CacheCheck check;
        check.row.resize(row_bytes);
        check.destination = pending.cache + rows[i] * row_bytes;
        quantize(reinterpret_cast<const float *>(static_cast<const uint8_t *>(source->data) + i * source->nb[1]),
                 check.row.data(), source->ne[0]);
        std::vector<float> update(row_bytes), mask(tile_rows, 0.0f);
        for (size_t byte = 0; byte < row_bytes; ++byte) update[byte] = check.row[byte];
        mask[rows[i] - tile_start] = 1.0f;
        bonsai_npu_request request{BONSAI_NPU_ABI, BONSAI_NPU_KV, BONSAI_NPU_CACHE_ROW,
                                  row_bytes, tile_rows, 0, tile.data(), update.data(), mask.data()};
        if (!bonsai_npu_would_try(&request)) throw std::runtime_error("Q4 cache update shape retained on CPU after calibration");
        Job job(bonsai_npu_compute(&request, 0), bonsai_npu_free);
        if (!job) throw std::runtime_error(bonsai_npu_last_error());
        check.reference = tile;
        std::copy(update.begin(), update.end(), check.reference.begin() + (rows[i] - tile_start) * row_bytes);
        // Readback is staged. Nothing touches the live KV cache until every
        // candidate has succeeded and all of its shapes are approved.
        const float * result = static_cast<const float *>(bonsai_npu_output(job.get()));
        for (size_t byte = 0; byte < tile.size(); ++byte) {
            ensure(std::isfinite(result[byte]) && result[byte] >= 0 && result[byte] <= 255 && std::floor(result[byte]) == result[byte],
                   "NPU cache output was not an exact byte value");
            ensure(result[byte] == check.reference[byte],
                   "NPU cache output differed from the exact packed Q4 update");
        }
        std::copy(result, result + tile.size(), tile.begin());
        pending.jobs.push_back(std::move(job));
        pending.checks.push_back(std::move(check));
    }
}

void prepare_tensor(ggml_tensor * node, Pending & pending) {
    const auto * a = node->src[0];
    const auto * b = node->src[1];
    ensure(plain_f32(node), "Noncontiguous or non-F32 output retains the CPU kernel");
    bonsai_npu_request request{BONSAI_NPU_ABI, pending.paths, 0,
                              static_cast<size_t>(ggml_nelements(node)), 0, 0, nullptr, nullptr, nullptr};
    std::vector<float> converted;
    if (pending.paths == BONSAI_NPU_PREFILL) {
        ensure(a && a->data && a->type == GGML_TYPE_PQ2_0 && ggml_is_contiguous(a) && a->extra == nullptr && plain_f32(b),
               "Repacked or noncontiguous matrix weights retain the optimized CPU kernel");
        ensure(a->ne[2] == 1 && a->ne[3] == 1 && b->ne[2] == 1 && b->ne[3] == 1,
               "Batched matrix layouts retain the CPU kernel");
        ensure(a->ne[0] == b->ne[0] && a->ne[0] % 128 == 0, "Unsupported PQ2 matrix width");
        request.operation = BONSAI_NPU_PQ2_MATMUL;
        request.n = static_cast<size_t>(b->ne[1]);
        request.m = static_cast<size_t>(a->ne[1]);
        request.k = static_cast<size_t>(a->ne[0]);
        request.a = a->data;
        request.b = b->data;
        if (!bonsai_npu_would_try(&request)) throw std::runtime_error("PQ2 matrix shape retained on CPU after calibration");
        // Match the activation quantizer actually selected by the pinned PQ2
        // SIMD kernel. Using unrounded F32 here would change model arithmetic.
        const ggml_type activation_type = request.k % 256 == 0 ? GGML_TYPE_Q8_K : GGML_TYPE_Q8_0;
        const auto quantize = ggml_get_type_traits_cpu(activation_type)->from_float;
        const auto dequantize = ggml_get_type_traits(activation_type)->to_float;
        ensure(quantize && dequantize, "Original activation quantization unavailable");
        std::vector<uint8_t> quantized(ggml_row_size(activation_type, request.k));
        converted.resize(request.n * request.k);
        for (size_t row = 0; row < request.n; ++row) {
            quantize(static_cast<const float *>(b->data) + row * request.k, quantized.data(), request.k);
            dequantize(quantized.data(), converted.data() + row * request.k, request.k);
        }
        request.b = converted.data();
    } else if (pending.paths == BONSAI_NPU_SIGN) {
        ensure(plain_f32(a) && plain_f32(b) && b->ne[1] == 1 && b->ne[2] == 1 && b->ne[3] == 1,
               "Unsupported Hadamard sign broadcast layout");
        request.operation = BONSAI_NPU_MULTIPLY;
        request.a = a->data; request.b = b->data;
        request.k = static_cast<size_t>(ggml_nelements(b));
    } else {
        ensure(plain_f32(a), "Non-F32 activation retains the CPU kernel");
        request.a = a->data;
        if (node->op == GGML_OP_GLU) {
            ensure(plain_f32(b) && ggml_are_same_shape(a, b) && ggml_are_same_shape(a, node),
                   "Packed or strided SwiGLU retains the CPU kernel");
            request.operation = BONSAI_NPU_SWIGLU;
            request.b = b->data;
        } else {
            const auto op = ggml_get_unary_op(node);
            request.operation = op == GGML_UNARY_OP_SILU ? BONSAI_NPU_SILU :
                                op == GGML_UNARY_OP_SIGMOID ? BONSAI_NPU_SIGMOID : BONSAI_NPU_SOFTPLUS;
        }
    }
    Job job(bonsai_npu_compute(&request, 0), bonsai_npu_free);
    if (!job) throw std::runtime_error(bonsai_npu_last_error());
    pending.jobs.push_back(std::move(job));
}
} // namespace

extern "C" int bonsai_npu_interested(const ggml_tensor * node) {
    return node && paths_for(node) != 0;
}

extern "C" int bonsai_npu_begin(ggml_tensor * node, void ** cookie) {
    *cookie = nullptr;
    const uint32_t paths = paths_for(node);
    if (!paths) return 0;
    const auto started = Clock::now();
    try {
        auto pending = std::make_unique<Pending>();
        pending->paths = paths;
        if (paths == BONSAI_NPU_KV) prepare_cache(node, *pending);
        else prepare_tensor(node, *pending);
        const bool all_approved = std::all_of(pending->jobs.begin(), pending->jobs.end(),
                [](const Job & job) { return bonsai_npu_approved(job.get()) != 0; });
        if (!all_approved) {
            // Account for the final copy into model/cache memory during the
            // comparison as well as during approved calls. Stage it privately
            // so the original CPU kernel remains the calibration source.
            if (pending->cache) {
                size_t bytes = 0;
                for (const auto & tile : pending->tiles) bytes += tile.second.size();
                pending->copy_scratch.resize(bytes);
                size_t at = 0;
                for (const auto & tile : pending->tiles)
                    for (float value : tile.second) pending->copy_scratch[at++] = static_cast<uint8_t>(value);
            } else {
                pending->copy_scratch.resize(bonsai_npu_output_size(pending->jobs[0].get()));
                std::memcpy(pending->copy_scratch.data(), bonsai_npu_output(pending->jobs[0].get()), pending->copy_scratch.size());
            }
        }
        double measured = 0;
        for (auto & job : pending->jobs) measured += bonsai_npu_elapsed_ms(job.get()) + bonsai_npu_compile_ms(job.get());
        const double overhead = std::max(0.0, elapsed(started) - measured) / pending->jobs.size();
        bool approved = true;
        for (auto & job : pending->jobs) {
            bonsai_npu_add_elapsed(job.get(), overhead);
            approved = approved && bonsai_npu_approved(job.get());
        }
        if (approved) {
            const auto copy_start = Clock::now();
            if (pending->cache) {
                for (const auto & tile : pending->tiles) {
                    uint8_t * destination = pending->cache + tile.first * pending->row_bytes;
                    for (size_t i = 0; i < tile.second.size(); ++i) destination[i] = static_cast<uint8_t>(tile.second[i]);
                }
            } else {
                std::memcpy(node->data, bonsai_npu_output(pending->jobs[0].get()), bonsai_npu_output_size(pending->jobs[0].get()));
            }
            const double copy_ms = elapsed(copy_start) / pending->jobs.size();
            for (auto & job : pending->jobs) { bonsai_npu_add_elapsed(job.get(), copy_ms); bonsai_npu_used(job.get()); }
            return 1;
        }
        *cookie = pending.release();
    } catch (const std::exception & error) {
        bonsai_npu_fallback(paths, error.what());
    } catch (...) {
        bonsai_npu_fallback(paths, "Native operation preparation failed; original CPU kernel retained");
    }
    return 0;
}

extern "C" void bonsai_npu_end(ggml_tensor * node, void * cookie, double cpu_ms) {
    std::unique_ptr<Pending> pending(static_cast<Pending *>(cookie));
    if (!pending) return;
    try {
        if (pending->cache) {
            for (size_t i = 0; i < pending->jobs.size(); ++i) {
                auto & check = pending->checks[i];
                // Verify the actual original quantizer wrote exactly the bytes
                // used as the graph's update. The NPU also must preserve every
                // untouched byte of the existing tile.
                if (std::memcmp(check.destination, check.row.data(), check.row.size()) != 0) {
                    std::fill(check.reference.begin(), check.reference.end(), -1.0f);
                }
                bonsai_npu_finish(pending->jobs[i].get(), check.reference.data(), check.reference.size() * sizeof(float),
                                  cpu_ms / pending->jobs.size(), 1);
            }
        } else {
            auto & job = pending->jobs[0];
            bonsai_npu_finish(job.get(), node->data, bonsai_npu_output_size(job.get()), cpu_ms, 1);
        }
    } catch (...) {
        bonsai_npu_fallback(pending->paths, "CPU comparison failed; original result retained");
    }
}
