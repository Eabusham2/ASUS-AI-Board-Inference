// CPU-only regression checks. Including the explicit stub implementation makes
// it impossible for this executable to construct or execute an NPU graph.
#define BONSAI_NPU_STUB_BACKEND 1
#include "../bridge.cpp"
#include <iostream>

namespace {
void require(bool value, const char * message) {
    if (!value) throw std::runtime_error(message);
}
bonsai_npu_job sample_job(const std::string & suffix = "", bool good = true) {
    static float values[] = {1, 2, 3, 4};
    bonsai_npu_job job;
    job.request = {BONSAI_NPU_ABI, BONSAI_NPU_SIGN, BONSAI_NPU_MULTIPLY, 4, 0, 4, values, values, nullptr};
    job.key = request_key(job.request) + suffix;
    job.output = {1, 2, 3, good ? 4.0f : 5.0f};
    job.bytes = 16;
    job.elapsed_ms = 1;
    return job;
}
void policy_checks() {
    const float expected[] = {1, 2, 3, 4};
    auto bad = sample_job("bad", false);
    auto pending_a = sample_job("bad"), pending_b = sample_job("bad");
    require(!bonsai_npu_finish(&bad, expected, 16, 10, 1), "Incorrect candidate accepted");
    bonsai_npu_finish(&pending_a, expected, 16, 10, 1);
    bonsai_npu_finish(&pending_b, expected, 16, 10, 1);
    require(manager().policies[bad.key].state == Policy::BLOCKED, "Pending successes revived a rejected shape");
    auto slow = sample_job("slow");
    bonsai_npu_finish(&slow, expected, 16, 0.5, 1);
    auto fast_a = sample_job("slow"), fast_b = sample_job("slow");
    bonsai_npu_finish(&fast_a, expected, 16, 10, 1);
    bonsai_npu_finish(&fast_b, expected, 16, 10, 1);
    require(manager().policies[slow.key].state == Policy::BLOCKED, "Slow shape revived");
    auto cold = sample_job("cold"); cold.compile_ms = 100;
    bonsai_npu_finish(&cold, expected, 16, 10, 1);
    require(manager().policies[cold.key].samples == 0, "Cold JIT inference affected speed decision");
    for (int i = 0; i < 3; ++i) {
        auto job = sample_job("cold");
        bonsai_npu_finish(&job, expected, 16, 10, 1);
        require(manager().policies[job.key].state == (i == 2 ? Policy::APPROVED : Policy::PROBING),
                "Approval did not require three successful comparisons");
    }
    auto no_original = sample_job("reference");
    bonsai_npu_finish(&no_original, expected, 16, 100, 0);
    require(manager().policies[no_original.key].state == Policy::BLOCKED, "Reference timing enabled a live path");
    auto forced = sample_job("forced"); forced.force = true;
    bonsai_npu_finish(&forced, expected, 16, 100, 1);
    require(manager().policies.find(forced.key) == manager().policies.end(), "Synthetic test altered routing policy");
    auto staged = sample_job("staged");
    require(bonsai_npu_stage_output(&staged, 12, 8), "Strided output staging failed");
    staged.output.assign(4, 999.0f);
    require(bonsai_npu_finish(&staged, expected, 16, 100, 1), "Comparison ignored staged final-copy output");
}
void softmax_calibration_checks() {
    constexpr size_t n = 65536;
    const std::vector<float> logits(n, 0.0f);
    bonsai_npu_job job;
    job.request = {BONSAI_NPU_ABI, BONSAI_NPU_SAMPLING, BONSAI_NPU_SOFTMAX, n, 0, 0,
                   logits.data(), nullptr, nullptr};
    job.key = request_key(job.request);
    job.bytes = n * sizeof(float);
    job.elapsed_ms = 1;
    const float p = 1.0f / n;
    const std::vector<float> reference(n, p); // Equal logits give exactly uniform probabilities.
    // One representable step up and the same absolute step down: genuine
    // rounding-scale differences, with no change in total probability mass.
    const float step = std::nextafter(p, 1.0f) - p;
    job.output.assign(n, p + step);
    std::fill_n(job.output.begin(), n / 2, p - step);
    require(bonsai_npu_finish(&job, reference.data(), job.bytes, 10, 1),
            "Softmax calibration rejected rounding-scale differences");

    job.output.assign(n, 2 * p);
    std::fill_n(job.output.begin(), n / 2, 0.0f);
    // Still sums to one and every absolute error is below 2e-5, but half
    // of all probability mass moved to different tokens.
    require(!bonsai_npu_finish(&job, reference.data(), job.bytes, 10, 1),
            "Softmax calibration accepted a normalized distribution with half its mass moved");
    require(!bonsai_npu_would_try(&job.request), "Incorrect softmax shape was not blocked");
}
void math_checks() {
    require(bonsai_npu_fp16_to_f32(0x3c00) == 1.0f, "Half 1.0 conversion");
    require(bonsai_npu_fp16_to_f32(0xbc00) == -1.0f, "Negative half conversion");
    require(bonsai_npu_fp16_to_f32(1) == std::ldexp(1.0f, -24), "Half subnormal conversion");
    require(std::isinf(bonsai_npu_fp16_to_f32(0x7c00)), "Half infinity conversion");
    require(std::isnan(bonsai_npu_fp16_to_f32(0x7e00)), "Half NaN conversion");
    std::vector<uint8_t> packed(8 * 34);
    for (size_t block = 0; block < 8; ++block) {
        const uint16_t scale = block % 2 ? 0x3800 : 0xbc00;
        std::memcpy(packed.data() + block * 34, &scale, 2);
        for (size_t i = 0; i < 32; ++i) packed[block * 34 + 2 + i] = static_cast<uint8_t>(block * 32 + i);
    }
    std::vector<float> output(1024);
    for (uint32_t mask : std::array<uint32_t, 3>{BONSAI_NPU_UNPACK, BONSAI_NPU_SCALE, BONSAI_NPU_UNPACK | BONSAI_NPU_SCALE}) {
        bonsai_npu_request r{BONSAI_NPU_ABI, mask, BONSAI_NPU_PQ2_DEQUANT, 1024, 0, 0, packed.data(), nullptr, nullptr};
        require(bonsai_npu_reference(&r, output.data(), 4096), "PQ2 reference failed");
        for (size_t i = 0; i < output.size(); ++i) {
            const unsigned byte = static_cast<unsigned>(i / 4);
            const int code = static_cast<int>((byte >> ((i % 4) * 2)) & 3u) - 1;
            const float scale = (i / 128) % 2 ? 0.5f : -1.0f;
            require(output[i] == code * scale, "PQ2 codec or scale broadcast mismatch");
        }
    }
    float cache[12], update[] = {255, 17, 0};
    for (int i = 0; i < 12; ++i) cache[i] = static_cast<float>(i);
    for (int row = 0; row < 4; ++row) {
        float mask[4] = {}; mask[row] = 1;
        float result[12];
        bonsai_npu_request r{BONSAI_NPU_ABI, BONSAI_NPU_KV, BONSAI_NPU_CACHE_ROW, 3, 4, 0, cache, update, mask};
        require(bonsai_npu_reference(&r, result, sizeof(result)), "Cache reference failed");
        for (int i = 0; i < 12; ++i) require(result[i] == (i / 3 == row ? update[i % 3] : cache[i]), "Untouched cache byte changed");
    }
    float logits[] = {-10, 7, 7, 1};
    bonsai_npu_request argmax{BONSAI_NPU_ABI, BONSAI_NPU_SAMPLING, BONSAI_NPU_ARGMAX, 4, 0, 0, logits, nullptr, nullptr};
    int32_t chosen = -1;
    require(bonsai_npu_reference(&argmax, &chosen, sizeof(chosen)) && chosen == 1, "Argmax did not preserve first-tie semantics");
    auto softmax = argmax; softmax.operation = BONSAI_NPU_SOFTMAX;
    float probabilities[4];
    require(bonsai_npu_reference(&softmax, probabilities, sizeof(probabilities)), "Softmax reference failed");
    require(std::fabs(std::accumulate(probabilities, probabilities + 4, 0.0f) - 1) < 1e-6f, "Softmax normalization failed");
    require(probabilities[1] == probabilities[2], "Softmax tie changed");
    auto invalid = softmax; invalid.n = MAX_ELEMENTS + 1;
    require(bonsai_npu_reference_size(&invalid) == 0 && !bonsai_npu_compute(&invalid, 1), "Oversized request accepted");
    require(bonsai_npu_compute(&softmax, 1) == nullptr, "Stub reported hardware work");
    for (const auto & stat : manager().stats) require(stat.device_calls == 0, "CPU tests claimed NPU device execution");
}
} // namespace

int main() {
    try {
        setenv("BONSAI_NPU_PATHS", "prefill,unpack,scale,sign,activation,kv,sampling", 1);
        unsetenv("BONSAI_NPU_STATS_FILE");
        math_checks();
        policy_checks();
        softmax_calibration_checks();
        std::cout << "Native reference math, memory bounds, copy accounting and calibration regressions passed; no NPU execution\n";
        return 0;
    } catch (const std::exception & error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
