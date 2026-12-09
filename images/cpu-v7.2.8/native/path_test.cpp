// Explicit on-board synthetic operation test. Never loads a language model.
#include "bonsai_npu_bridge.h"
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <string>
#include <vector>

namespace {
using Clock = std::chrono::steady_clock;
double elapsed(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}
std::string quote(std::string value) {
    std::string out = "\"";
    for (unsigned char c : value) {
        if (c == '"' || c == '\\') out += '\\';
        out += c >= 32 ? static_cast<char>(c) : ' ';
    }
    return out + '"';
}
struct Case {
    std::string name;
    bonsai_npu_request request{};
    std::vector<float> a, b, c;
    std::vector<uint8_t> packed;
    void bind() {
        request.a = packed.empty() ? static_cast<const void *>(a.data()) : packed.data();
        request.b = b.empty() ? nullptr : b.data();
        request.c = c.empty() ? nullptr : c.data();
    }
};
void fill(std::vector<float> & values, float scale = 1.0f) {
    for (size_t i = 0; i < values.size(); ++i)
        values[i] = scale * static_cast<float>(static_cast<int>((i * 37 + 19) % 101) - 50) / 13.0f;
}
void pack(std::vector<uint8_t> & values, size_t weights) {
    values.resize(weights / 128 * 34);
    const uint16_t scales[] = {0x3c00, 0x3000, 0x0001, 0xbc00, 0x0000, 0x3800};
    for (size_t i = 0; i < weights / 128; ++i) {
        std::memcpy(values.data() + i * 34, &scales[i % 6], 2);
        for (unsigned j = 0; j < 32; ++j) values[i * 34 + 2 + j] = static_cast<uint8_t>((i * 31 + j * 17) & 255);
    }
}
std::vector<Case> cases(const std::string & path) {
    std::vector<Case> out;
    auto add = [&](const char * name, uint32_t mask, uint32_t op, size_t n, size_t m = 0, size_t k = 0) -> Case & {
        out.push_back(Case{});
        auto & c = out.back(); c.name = name;
        c.request = {BONSAI_NPU_ABI, mask, op, n, m, k, nullptr, nullptr, nullptr};
        return c;
    };
    if (path == "prefill") {
        auto & c = add("pq2_matmul_2560x64x16", BONSAI_NPU_PREFILL, BONSAI_NPU_PQ2_MATMUL, 16, 64, 2560);
        pack(c.packed, c.request.m * c.request.k);
        c.b.resize(c.request.n * c.request.k); fill(c.b, 0.125f);
    } else if (path == "unpack" || path == "scale") {
        auto & c = add(path == "unpack" ? "pq2_unpack_all_codes" : "pq2_scale_broadcast", path == "unpack" ? BONSAI_NPU_UNPACK : BONSAI_NPU_SCALE,
                      BONSAI_NPU_PQ2_DEQUANT, 4096);
        pack(c.packed, c.request.n);
    } else if (path == "unpack_scale") {
        auto & c = add("pq2_fused_unpack_scale", BONSAI_NPU_UNPACK | BONSAI_NPU_SCALE,
                      BONSAI_NPU_PQ2_DEQUANT, 2560);
        pack(c.packed, c.request.n);
    } else if (path == "sign") {
        auto & c = add("hadamard_signs", BONSAI_NPU_SIGN, BONSAI_NPU_MULTIPLY, 8192, 0, 256);
        c.a.resize(8192); fill(c.a); c.b.resize(256);
        for (size_t i = 0; i < c.b.size(); ++i) c.b[i] = i % 3 ? -1.0f : 1.0f;
    } else if (path == "activation") {
        for (auto op : {BONSAI_NPU_SILU, BONSAI_NPU_SIGMOID, BONSAI_NPU_SOFTPLUS, BONSAI_NPU_SWIGLU}) {
            auto & c = add(op == BONSAI_NPU_SILU ? "silu" : op == BONSAI_NPU_SIGMOID ? "sigmoid" : op == BONSAI_NPU_SOFTPLUS ? "softplus" : "swiglu",
                          BONSAI_NPU_ACTIVATION, op, 8192);
            c.a.resize(8192); fill(c.a, 3.0f);
            if (op == BONSAI_NPU_SWIGLU) { c.b.resize(8192); fill(c.b, 0.125f); }
        }
    } else if (path == "kv") {
        auto & c = add("packed_q4_cache_row_update", BONSAI_NPU_KV, BONSAI_NPU_CACHE_ROW, 288, 4);
        c.a.resize(288 * 4); c.b.resize(288); c.c = {0, 0, 1, 0};
        for (size_t i = 0; i < c.a.size(); ++i) c.a[i] = static_cast<float>((i * 19) & 255);
        for (size_t i = 0; i < c.b.size(); ++i) c.b[i] = static_cast<float>((i * 31 + 3) & 255);
    } else if (path == "sampling") {
        {
            auto & c = add("argmax_first_tie", BONSAI_NPU_SAMPLING, BONSAI_NPU_ARGMAX, 4096);
            c.a.resize(4096); fill(c.a); c.a[31] = c.a[42] = 100;
        }
        {
            auto & c = add("top_p_softmax", BONSAI_NPU_SAMPLING, BONSAI_NPU_SOFTMAX, 2048);
            c.a.resize(2048); fill(c.a, 2.0f);
        }
    }
    for (auto & c : out) c.bind();
    return out;
}
} // namespace

int main(int argc, char ** argv) {
    if (argc == 2 && std::string(argv[1]) == "--list") {
        std::cout << bonsai_npu_capabilities_json() << '\n';
        return 0;
    }
    std::string path;
    unsigned iterations = 12;
    for (int i = 1; i < argc; ++i) {
        std::string option = argv[i];
        if (option == "--path" && i + 1 < argc) path = argv[++i];
        else if (option == "--iterations" && i + 1 < argc) {
            char * end = nullptr;
            unsigned long value = std::strtoul(argv[++i], &end, 10);
            if (!end || *end || value < 1 || value > 1000) { std::cerr << "Invalid iteration count\n"; return 2; }
            iterations = static_cast<unsigned>(value);
        } else { std::cerr << "Usage: bonsai-npu-path-test --list | --path NAME --iterations N\n"; return 2; }
    }
    auto tests = cases(path);
    if (tests.empty()) { std::cerr << "Unknown NPU path\n"; return 2; }
    bool executed = false, correct = true;
    double cpu_ms = 0, npu_ms = 0, compile_ms = 0;
    size_t completed = 0, total = tests.size() * iterations;
    std::string error;
    for (auto & test : tests) {
        const size_t bytes = bonsai_npu_reference_size(&test.request);
        std::vector<float> reference((bytes + 3) / 4);
        // One discarded warm-up per operation, including on-device graph JIT.
        for (unsigned repetition = 0; repetition <= iterations; ++repetition) {
            auto start = Clock::now();
            if (!bonsai_npu_reference(&test.request, reference.data(), bytes)) { error = "CPU reference failed"; correct = false; break; }
            const double cpu = elapsed(start);
            std::unique_ptr<bonsai_npu_job, decltype(&bonsai_npu_free)> job(
                bonsai_npu_compute(&test.request, 1), bonsai_npu_free);
            if (!job) { error = bonsai_npu_last_error(); correct = false; break; }
            executed = true;
            compile_ms += bonsai_npu_compile_ms(job.get());
            if (!bonsai_npu_finish(job.get(), reference.data(), bytes, cpu, 0)) {
                error = "NPU result differed from the CPU reference for " + test.name;
                correct = false; break;
            }
            if (repetition) {
                cpu_ms += cpu;
                npu_ms += bonsai_npu_elapsed_ms(job.get());
                ++completed;
                std::cout << "{\"event\":\"progress\",\"path\":" << quote(path)
                          << ",\"operation\":" << quote(test.name) << ",\"completed\":" << completed
                          << ",\"total\":" << total << ",\"progress\":" << (100.0 * completed / total)
                          << ",\"npu_executed\":true}" << std::endl;
            }
        }
        if (!error.empty()) break;
    }
    const double speedup = npu_ms > 0 ? cpu_ms / npu_ms : 0;
    const bool passed = executed && correct && completed == total;
    std::cout << "{\"event\":\"result\",\"path\":" << quote(path)
              << ",\"backend\":\"synap-tim-vx\",\"npu_executed\":" << (executed ? "true" : "false")
              << ",\"correct\":" << (correct ? "true" : "false") << ",\"passed\":" << (passed ? "true" : "false")
              << ",\"cpu_baseline\":\"reference\",\"runtime_calibration_required\":true"
              << ",\"cpu_ms\":" << (completed ? cpu_ms / completed : 0)
              << ",\"npu_ms\":" << (completed ? npu_ms / completed : 0)
              << ",\"compile_ms\":" << compile_ms << ",\"speedup\":" << speedup
              << ",\"profitable\":" << (passed && speedup >= 1.03 ? "true" : "false")
              << ",\"samples\":" << completed << ",\"error\":" << quote(error) << "}" << std::endl;
    bonsai_npu_flush_statistics();
    return passed ? 0 : 1;
}
