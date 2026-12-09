// Native SyNAP paths for the pinned PrismML runtime. No CPU result is ever
// labelled NPU execution: only GraphSynap::Run -> Network.predict is counted.
#include "bonsai_npu_bridge.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <limits>
#include <memory>
#include <mutex>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>
#include <unistd.h>

#ifndef BONSAI_NPU_STUB_BACKEND
#include "tim/vx/context.h"
#include "tim/vx/graph.h"
#include "tim/vx/tensor.h"
#include "tim/vx/ops/activations.h"
#include "tim/vx/ops/arg.h"
#include "tim/vx/ops/elementwise.h"
#include "tim/vx/ops/matmul.h"
#include "tim/vx/ops/reshape.h"
#include "tim/vx/ops/simple_operations.h"
#include "tim/vx/ops/softmax.h"
#endif

namespace {
using Clock = std::chrono::steady_clock;
double milliseconds(Clock::time_point since) {
    return std::chrono::duration<double, std::milli>(Clock::now() - since).count();
}
constexpr size_t MAX_ELEMENTS = 4 * 1024 * 1024;
constexpr size_t MAX_GRAPHS = 4;
constexpr size_t MAX_GRAPH_BYTES = 24 * 1024 * 1024;
constexpr size_t GRAPH_CACHE_BYTES = 48 * 1024 * 1024;
constexpr size_t MAX_POLICIES = 256;
constexpr size_t MAT_ROWS = 64, MAT_TOKENS = 32;
const char * const PATHS[] = {"prefill", "unpack", "scale", "sign", "activation", "kv", "sampling"};
thread_local std::string error_text;

std::string escaped(const std::string & text) {
    std::string out;
    for (unsigned char ch : text) {
        if (ch == '"' || ch == '\\') { out += '\\'; out += static_cast<char>(ch); }
        else if (ch >= 32) out += static_cast<char>(ch);
        else out += ' ';
    }
    return out;
}

uint32_t enabled_paths() {
    uint32_t mask = 0;
    const char * value = std::getenv("BONSAI_NPU_PATHS");
    std::istringstream input(value ? value : "");
    std::string item;
    while (std::getline(input, item, ',')) {
        for (unsigned i = 0; i < 7; ++i) if (item == PATHS[i]) mask |= 1u << i;
    }
    return mask;
}

size_t output_size(const bonsai_npu_request & r) {
    if (r.abi != BONSAI_NPU_ABI || !r.n || r.n > MAX_ELEMENTS || !r.a) return 0;
    switch (r.operation) {
        case BONSAI_NPU_PQ2_MATMUL:
            if (!r.m || !r.k || r.k % 128 || r.k > 32768 || r.m > MAX_ELEMENTS / r.n ||
                r.k > MAX_ELEMENTS / r.n || !r.b) return 0;
            return r.n * r.m * sizeof(float);
        case BONSAI_NPU_PQ2_DEQUANT:
            if (r.n % 128 || r.n > 65536 || !(r.paths & (BONSAI_NPU_UNPACK | BONSAI_NPU_SCALE))) return 0;
            break;
        case BONSAI_NPU_MULTIPLY:
            if (!r.k || r.n % r.k || !r.b) return 0;
            break;
        case BONSAI_NPU_CACHE_ROW:
            if (!r.m || r.m > 16 || r.n > MAX_ELEMENTS / r.m || !r.b || !r.c) return 0;
            return r.n * r.m * sizeof(float);
        case BONSAI_NPU_SWIGLU:
            if (!r.b) return 0;
            break;
        case BONSAI_NPU_ARGMAX: return sizeof(int32_t);
        case BONSAI_NPU_SILU: case BONSAI_NPU_SIGMOID:
        case BONSAI_NPU_SOFTPLUS: case BONSAI_NPU_SOFTMAX: break;
        default: return 0;
    }
    return r.n * sizeof(float);
}

std::string request_key(const bonsai_npu_request & r) {
    return std::to_string(r.operation) + ":" + std::to_string(r.paths) + ":" +
           std::to_string(r.n) + ":" + std::to_string(r.m) + ":" + std::to_string(r.k);
}

float pq2_value(const uint8_t * packed, size_t index) {
    const uint8_t * block = packed + (index / 128) * 34;
    uint16_t scale;
    std::memcpy(&scale, block, sizeof(scale));
    const unsigned code = (block[2 + (index % 128) / 4] >> ((index % 4) * 2)) & 3u;
    return (static_cast<int>(code) - 1) * bonsai_npu_fp16_to_f32(scale);
}

[[maybe_unused]] bool finite_array(const float * values, size_t n) {
    for (size_t i = 0; i < n; ++i) if (!std::isfinite(values[i])) return false;
    return true;
}

struct PathStats {
    uint64_t eligible = 0, device_calls = 0, candidates = 0, used = 0, fallback = 0, failures = 0;
    uint64_t calibrated = 0, profitable_shapes = 0;
    double cpu_ms = 0, npu_ms = 0, compile_ms = 0;
    std::string reason;
};
struct Policy {
    enum State { PROBING, APPROVED, BLOCKED } state = PROBING;
    unsigned samples = 0;
    double cpu_ms = 0, npu_ms = 0;
    std::string reason;
};

#ifndef BONSAI_NPU_STUB_BACKEND
using Tensor = std::shared_ptr<tim::vx::Tensor>;
using Shape = tim::vx::ShapeType;
using Attribute = tim::vx::TensorAttribute;
using Type = tim::vx::DataType;
struct GraphUnit {
    std::shared_ptr<tim::vx::Graph> graph;
    std::vector<Tensor> inputs;
    Tensor output;
    uint64_t touched = 0;
    size_t estimated_bytes = 0;
};
#endif

struct Manager {
    std::mutex mutex;
    const uint32_t enabled = enabled_paths();
    double min_gain = 1.03;
    std::array<PathStats, 7> stats;
    std::unordered_map<std::string, Policy> policies;
    Clock::time_point last_write = Clock::now() - std::chrono::seconds(2);
    std::string unavailable;
#ifndef BONSAI_NPU_STUB_BACKEND
    std::shared_ptr<tim::vx::Context> context;
    std::unordered_map<std::string, std::shared_ptr<GraphUnit>> graphs;
    uint64_t touched = 0;
#endif
    Manager() {
        const char * raw = std::getenv("BONSAI_NPU_MIN_GAIN");
        if (raw) {
            char * end = nullptr;
            double gain = std::strtod(raw, &end);
            if (end && !*end && std::isfinite(gain) && gain >= 1.03 && gain <= 10) min_gain = gain;
        }
    }
    template <typename F> void each(uint32_t paths, F function) {
        for (unsigned i = 0; i < 7; ++i) if (paths & (1u << i)) function(stats[i]);
    }
    std::string json() const {
        std::ostringstream s;
        s << std::setprecision(9) << "{\"version\":\"7.2.8\",\"abi\":1,\"pid\":" << getpid()
          << ",\"backend\":\"synap-tim-vx\",\"cpu_baseline\":\"original-runtime-kernel\",\"paths\":{";
        for (unsigned i = 0; i < 7; ++i) {
            const auto & p = stats[i];
            if (i) s << ',';
            s << '"' << PATHS[i] << "\":{\"enabled\":" << ((enabled & (1u << i)) ? "true" : "false")
              << ",\"eligible\":" << p.eligible << ",\"device_calls\":" << p.device_calls
              << ",\"candidates\":" << p.candidates << ",\"used\":" << p.used
              << ",\"fallback\":" << p.fallback << ",\"failures\":" << p.failures
              << ",\"calibration_samples\":" << p.calibrated << ",\"profitable_shapes\":" << p.profitable_shapes
              << ",\"cpu_ms\":" << p.cpu_ms << ",\"npu_ms\":" << p.npu_ms
              << ",\"compile_ms\":" << p.compile_ms << ",\"reason\":\"" << escaped(p.reason) << "\"}";
        }
        s << "},\"error\":\"" << escaped(unavailable) << "\"}";
        return s.str();
    }
    void write(bool force = false) {
        const char * filename = std::getenv("BONSAI_NPU_STATS_FILE");
        if (!filename || !*filename || (!force && milliseconds(last_write) < 1000)) return;
        last_write = Clock::now();
        std::string temporary = std::string(filename) + ".tmp." + std::to_string(getpid());
        std::ofstream file(temporary, std::ios::out | std::ios::trunc);
        if (file) {
            file << json() << '\n';
            file.close();
            if (file) std::rename(temporary.c_str(), filename);
        }
    }
};
Manager & manager() { static Manager instance; return instance; }

bool reference(const bonsai_npu_request & r, void * output, size_t bytes) {
    const size_t size = output_size(r);
    if (!size || bytes != size || !output) return false;
    const auto * a = static_cast<const float *>(r.a);
    const auto * b = static_cast<const float *>(r.b);
    auto * out = static_cast<float *>(output);
    switch (r.operation) {
        case BONSAI_NPU_PQ2_DEQUANT:
            for (size_t i = 0; i < r.n; ++i) out[i] = pq2_value(static_cast<const uint8_t *>(r.a), i);
            break;
        case BONSAI_NPU_PQ2_MATMUL:
            for (size_t token = 0; token < r.n; ++token) for (size_t row = 0; row < r.m; ++row) {
                float sum = 0;
                const uint8_t * w = static_cast<const uint8_t *>(r.a) + row * (r.k / 128) * 34;
                for (size_t k = 0; k < r.k; ++k) sum += pq2_value(w, k) * b[token * r.k + k];
                out[token * r.m + row] = sum;
            }
            break;
        case BONSAI_NPU_MULTIPLY:
            for (size_t i = 0; i < r.n; ++i) out[i] = a[i] * b[i % r.k];
            break;
        case BONSAI_NPU_SILU:
            for (size_t i = 0; i < r.n; ++i) out[i] = a[i] / (1.0f + std::exp(-a[i]));
            break;
        case BONSAI_NPU_SIGMOID:
            for (size_t i = 0; i < r.n; ++i) out[i] = 1.0f / (1.0f + std::exp(-a[i]));
            break;
        case BONSAI_NPU_SOFTPLUS:
            for (size_t i = 0; i < r.n; ++i) out[i] = a[i] > 20.0f ? a[i] : std::log1p(std::exp(a[i]));
            break;
        case BONSAI_NPU_SWIGLU:
            for (size_t i = 0; i < r.n; ++i) out[i] = (a[i] / (1.0f + std::exp(-a[i]))) * b[i];
            break;
        case BONSAI_NPU_CACHE_ROW: {
            const auto * mask = static_cast<const float *>(r.c);
            for (size_t row = 0; row < r.m; ++row) for (size_t i = 0; i < r.n; ++i)
                out[row * r.n + i] = mask[row] == 1.0f ? b[i] : a[row * r.n + i];
            break;
        }
        case BONSAI_NPU_ARGMAX: {
            int32_t index = 0;
            for (size_t i = 1; i < r.n; ++i) if (a[i] > a[index]) index = static_cast<int32_t>(i);
            std::memcpy(output, &index, sizeof(index));
            break;
        }
        case BONSAI_NPU_SOFTMAX: {
            float maximum = a[0], sum = 0;
            for (size_t i = 1; i < r.n; ++i) maximum = std::max(maximum, a[i]);
            for (size_t i = 0; i < r.n; ++i) { out[i] = std::exp(a[i] - maximum); sum += out[i]; }
            for (size_t i = 0; i < r.n; ++i) out[i] /= sum;
            break;
        }
        default: return false;
    }
    return true;
}

bool matches(const bonsai_npu_request & r, const void * expected, const void * actual, size_t bytes) {
    if (r.operation == BONSAI_NPU_ARGMAX || r.operation == BONSAI_NPU_CACHE_ROW)
        return std::memcmp(expected, actual, bytes) == 0;
    const float * ref = static_cast<const float *>(expected), * got = static_cast<const float *>(actual);
    const bool exact = r.operation == BONSAI_NPU_PQ2_DEQUANT || r.operation == BONSAI_NPU_MULTIPLY;
    const bool softmax = r.operation == BONSAI_NPU_SOFTMAX;
    double probability_l1 = 0;
    for (size_t i = 0; i < bytes / sizeof(float); ++i) {
        if (!std::isfinite(ref[i]) || !std::isfinite(got[i])) return false;
        if (exact) { if (ref[i] != got[i]) return false; }
        else if (std::fabs(ref[i] - got[i]) > 2e-5f + 3e-4f * std::fabs(ref[i])) return false;
        if (softmax) probability_l1 += std::fabs(static_cast<double>(ref[i]) - got[i]);
    }
    // For normalized probabilities half the L1 distance is total variation:
    // cap the change in probability of any token subset at 0.0001, regardless
    // of vocabulary size. Tiny per-token errors alone can move substantial mass.
    return !softmax || probability_l1 <= 2e-4;
}
} // namespace

struct bonsai_npu_job {
    bonsai_npu_request request;
    std::string key;
    std::vector<float> output;
    size_t bytes = 0;
    double elapsed_ms = 0, compile_ms = 0;
    bool approved = false, force = false;
    std::vector<uint8_t> staged_output;
    size_t staged_stride = 0, staged_offset = 0;
};

namespace {
#ifndef BONSAI_NPU_STUB_BACKEND
Tensor tensor(GraphUnit & unit, const Shape & shape, Attribute attr = Attribute::TRANSIENT,
              Type type = Type::FLOAT32, const void * data = nullptr) {
    auto result = unit.graph->CreateTensor(tim::vx::TensorSpec(type, shape, attr), data);
    if (!result) throw std::runtime_error("SyNAP could not allocate a tensor");
    if (attr == Attribute::INPUT) unit.inputs.push_back(result);
    if (attr == Attribute::OUTPUT) unit.output = result;
    return result;
}

template <typename Op, typename... Args>
void operation(GraphUnit & unit, const std::vector<Tensor> & inputs, const Tensor & output, Args... args) {
    auto op = unit.graph->CreateOperation<Op>(args...);
    if (!op) throw std::runtime_error("SyNAP could not create an operation");
    op->BindInputs(inputs).BindOutputs({output});
}

std::shared_ptr<GraphUnit> graph_for(Manager & state, const bonsai_npu_request & r,
                                   size_t matrix_rows, size_t matrix_tokens, double & compile_ms) {
    namespace ops = tim::vx::ops;
    std::string key = request_key(r);
    if (r.operation == BONSAI_NPU_PQ2_MATMUL)
        key = "matrix:" + std::to_string(r.k) + ':' + std::to_string(matrix_rows) + ':' + std::to_string(matrix_tokens);
    auto found = state.graphs.find(key);
    if (found != state.graphs.end()) {
        found->second->touched = ++state.touched;
        return found->second;
    }
    // Bound retained graph I/O and working tensors conservatively, including
    // GraphSynap's extra host/device copies. Driver allocations can differ, so
    // also require physical memory headroom before constructing a new graph.
    size_t estimate = output_size(r) * 8;
    if (r.operation == BONSAI_NPU_PQ2_MATMUL)
        estimate = (matrix_rows * r.k + matrix_tokens * r.k + matrix_rows * matrix_tokens) * sizeof(float) * 4;
    if (estimate > MAX_GRAPH_BYTES) throw std::runtime_error("Graph exceeds the bounded NPU working-memory allowance");
    std::ifstream memory("/proc/meminfo");
    std::string field, unit_name;
    uint64_t amount;
    while (memory >> field >> amount >> unit_name) {
        if (field == "MemAvailable:") {
            if (amount * 1024 < estimate + 64 * 1024 * 1024)
                throw std::runtime_error("Insufficient physical RAM headroom for another NPU graph");
            break;
        }
    }
    if (access("/dev/synap", R_OK | W_OK) != 0)
        throw std::runtime_error("The SyNAP device is missing or inaccessible");
    if (!state.context) state.context = tim::vx::Context::Create();
    if (!state.context) throw std::runtime_error("SyNAP context creation failed");
    auto retained = [&]() { size_t total = 0; for (const auto & graph : state.graphs) total += graph.second->estimated_bytes; return total; };
    while (!state.graphs.empty() && (state.graphs.size() >= MAX_GRAPHS || retained() + estimate > GRAPH_CACHE_BYTES)) {
        auto oldest = std::min_element(state.graphs.begin(), state.graphs.end(),
                [](const auto & a, const auto & b) { return a.second->touched < b.second->touched; });
        state.graphs.erase(oldest);
    }
    auto start = Clock::now();
    auto unit = std::make_shared<GraphUnit>();
    unit->estimated_bytes = estimate;
    // The CompileOption overload creates generic GraphImpl in this SDK fork.
    // The no-argument overload is required for actual GraphSynap execution.
    unit->graph = state.context->CreateGraph();
    if (!unit->graph) throw std::runtime_error("SyNAP graph creation failed");
    const uint32_t n = static_cast<uint32_t>(r.n), m = static_cast<uint32_t>(r.m), k = static_cast<uint32_t>(r.k);
    switch (r.operation) {
        case BONSAI_NPU_PQ2_MATMUL: {
            const uint32_t rows = static_cast<uint32_t>(matrix_rows), tokens = static_cast<uint32_t>(matrix_tokens);
            auto a = tensor(*unit, {k, rows}, Attribute::INPUT);
            auto b = tensor(*unit, {tokens, k}, Attribute::INPUT);
            auto out = tensor(*unit, {tokens, rows}, Attribute::OUTPUT);
            operation<ops::Matmul>(*unit, {a, b}, out);
            break;
        }
        case BONSAI_NPU_PQ2_DEQUANT: {
            Tensor codes;
            if (r.paths & BONSAI_NPU_UNPACK) {
                auto packed = tensor(*unit, {1, n / 4}, Attribute::INPUT);
                const float divisors[] = {1, 4, 16, 64};
                const float divisors_next[] = {4, 16, 64, 256};
                auto low_div = tensor(*unit, {4, 1}, Attribute::CONSTANT, Type::FLOAT32, divisors);
                auto high_div = tensor(*unit, {4, 1}, Attribute::CONSTANT, Type::FLOAT32, divisors_next);
                auto low = tensor(*unit, {4, n / 4});
                auto high = tensor(*unit, {4, n / 4});
                auto high4 = tensor(*unit, {4, n / 4});
                auto unsigned_codes = tensor(*unit, {4, n / 4});
                auto signed_codes = tensor(*unit, {4, n / 4});
                operation<ops::FloorDiv>(*unit, {packed, low_div}, low);
                operation<ops::FloorDiv>(*unit, {packed, high_div}, high);
                operation<ops::Linear>(*unit, {high}, high4, 4.0f, 0.0f);
                operation<ops::Sub>(*unit, {low, high4}, unsigned_codes);
                operation<ops::Linear>(*unit, {unsigned_codes}, signed_codes, 1.0f, -1.0f);
                codes = tensor(*unit, {128, n / 128});
                operation<ops::Reshape>(*unit, {signed_codes}, codes, Shape{128, n / 128});
            } else {
                codes = tensor(*unit, {128, n / 128}, Attribute::INPUT);
            }
            if (r.paths & BONSAI_NPU_SCALE) {
                auto scales = tensor(*unit, {1, n / 128}, Attribute::INPUT);
                auto out = tensor(*unit, {128, n / 128}, Attribute::OUTPUT);
                operation<ops::Multiply>(*unit, {codes, scales}, out);
            } else {
                auto out = tensor(*unit, {128, n / 128}, Attribute::OUTPUT);
                operation<ops::Linear>(*unit, {codes}, out, 1.0f, 0.0f);
            }
            break;
        }
        case BONSAI_NPU_MULTIPLY: {
            auto a = tensor(*unit, {k, n / k}, Attribute::INPUT);
            auto b = tensor(*unit, {k, 1}, Attribute::INPUT);
            auto out = tensor(*unit, {k, n / k}, Attribute::OUTPUT);
            operation<ops::Multiply>(*unit, {a, b}, out);
            break;
        }
        case BONSAI_NPU_CACHE_ROW: {
            auto original = tensor(*unit, {n, m}, Attribute::INPUT);
            auto update = tensor(*unit, {n, 1}, Attribute::INPUT);
            auto mask = tensor(*unit, {1, m}, Attribute::INPUT);
            auto inverse = tensor(*unit, {1, m});
            auto retained = tensor(*unit, {n, m});
            auto changed = tensor(*unit, {n, m});
            auto out = tensor(*unit, {n, m}, Attribute::OUTPUT);
            operation<ops::Linear>(*unit, {mask}, inverse, -1.0f, 1.0f);
            operation<ops::Multiply>(*unit, {original, inverse}, retained);
            operation<ops::Multiply>(*unit, {update, mask}, changed);
            operation<ops::Add>(*unit, {retained, changed}, out);
            break;
        }
        case BONSAI_NPU_ARGMAX: {
            auto a = tensor(*unit, {n}, Attribute::INPUT);
            auto out = tensor(*unit, {1}, Attribute::OUTPUT, Type::INT32);
            operation<ops::ArgMax>(*unit, {a}, out, int32_t{0});
            break;
        }
        case BONSAI_NPU_SOFTMAX: {
            auto a = tensor(*unit, {n}, Attribute::INPUT);
            auto out = tensor(*unit, {n}, Attribute::OUTPUT);
            operation<ops::Softmax>(*unit, {a}, out, 1.0f, int32_t{0});
            break;
        }
        case BONSAI_NPU_SWIGLU: {
            auto a = tensor(*unit, {n}, Attribute::INPUT);
            auto b = tensor(*unit, {n}, Attribute::INPUT);
            auto activated = tensor(*unit, {n});
            auto out = tensor(*unit, {n}, Attribute::OUTPUT);
            operation<ops::Swish>(*unit, {a}, activated);
            operation<ops::Multiply>(*unit, {activated, b}, out);
            break;
        }
        default: {
            auto a = tensor(*unit, {n}, Attribute::INPUT);
            auto out = tensor(*unit, {n}, Attribute::OUTPUT);
            if (r.operation == BONSAI_NPU_SILU) operation<ops::Swish>(*unit, {a}, out);
            else if (r.operation == BONSAI_NPU_SIGMOID) operation<ops::Sigmoid>(*unit, {a}, out);
            else if (r.operation == BONSAI_NPU_SOFTPLUS) operation<ops::SoftRelu>(*unit, {a}, out);
            else throw std::runtime_error("The requested native operation is unavailable");
            break;
        }
    }
    if (!unit->graph->Compile()) throw std::runtime_error("The installed SyNAP SDK rejected this operation or shape");
    compile_ms += milliseconds(start);
    unit->touched = ++state.touched;
    state.graphs.emplace(key, unit);
    return unit;
}

void run_graph(Manager & state, GraphUnit & unit, uint32_t paths,
               const std::vector<std::pair<const void *, size_t>> & values, void * output) {
    if (values.size() != unit.inputs.size()) throw std::runtime_error("Native graph input mismatch");
    for (size_t i = 0; i < values.size(); ++i) {
        if (!unit.inputs[i]->CopyDataToTensor(values[i].first, static_cast<uint32_t>(values[i].second)))
            throw std::runtime_error("SyNAP input copy failed");
    }
    if (!unit.graph->Run()) throw std::runtime_error("SyNAP NPU execution failed");
    state.each(paths, [](PathStats & p) { ++p.device_calls; });
    if (!unit.output->CopyDataFromTensor(output)) throw std::runtime_error("SyNAP output copy failed");
}

void execute(Manager & state, bonsai_npu_job & job) {
    const auto & r = job.request;
    auto unit = graph_for(state, r, MAT_ROWS, MAT_TOKENS, job.compile_ms);
    const auto begin = Clock::now();
    if (r.operation == BONSAI_NPU_PQ2_MATMUL) {
        const size_t row_bytes = r.k / 128 * 34;
        const auto * packed = static_cast<const uint8_t *>(r.a);
        const auto * activations = static_cast<const float *>(r.b);
        if (!finite_array(activations, r.n * r.k)) throw std::runtime_error("Nonfinite matrix input requires the CPU kernel");
        std::vector<float> weights(MAT_ROWS * r.k), inputs(MAT_TOKENS * r.k), output(MAT_ROWS * MAT_TOKENS);
        for (size_t row = 0; row < r.m; row += MAT_ROWS) {
            std::fill(weights.begin(), weights.end(), 0.0f);
            const size_t rows = std::min(MAT_ROWS, r.m - row);
            for (size_t i = 0; i < rows; ++i) for (size_t k = 0; k < r.k; ++k)
                weights[i * r.k + k] = pq2_value(packed + (row + i) * row_bytes, k);
            if (!finite_array(weights.data(), weights.size())) throw std::runtime_error("Nonfinite PQ2 scales require the CPU kernel");
            for (size_t token = 0; token < r.n; token += MAT_TOKENS) {
                std::fill(inputs.begin(), inputs.end(), 0.0f);
                const size_t tokens = std::min(MAT_TOKENS, r.n - token);
                for (size_t k = 0; k < r.k; ++k) for (size_t t = 0; t < tokens; ++t)
                    inputs[k * MAT_TOKENS + t] = activations[(token + t) * r.k + k];
                run_graph(state, *unit, r.paths, {{weights.data(), weights.size() * 4}, {inputs.data(), inputs.size() * 4}}, output.data());
                for (size_t i = 0; i < rows; ++i) for (size_t t = 0; t < tokens; ++t)
                    job.output[(token + t) * r.m + row + i] = output[i * MAT_TOKENS + t];
            }
        }
    } else if (r.operation == BONSAI_NPU_PQ2_DEQUANT) {
        const auto * packed = static_cast<const uint8_t *>(r.a);
        const bool unpack = r.paths & BONSAI_NPU_UNPACK, scale = r.paths & BONSAI_NPU_SCALE;
        std::vector<float> codes(unpack ? r.n / 4 : r.n), scales(r.n / 128);
        for (size_t block = 0; block < scales.size(); ++block) {
            uint16_t half;
            std::memcpy(&half, packed + block * 34, 2);
            scales[block] = bonsai_npu_fp16_to_f32(half);
            if (!std::isfinite(scales[block])) throw std::runtime_error("Nonfinite PQ2 scale requires the CPU decoder");
            for (size_t byte = 0; byte < 32; ++byte) {
                unsigned value = packed[block * 34 + 2 + byte];
                if (unpack) codes[block * 32 + byte] = static_cast<float>(value);
                else for (size_t pair = 0; pair < 4; ++pair)
                    codes[block * 128 + byte * 4 + pair] = static_cast<float>(static_cast<int>((value >> (pair * 2)) & 3u) - 1);
            }
        }
        std::vector<std::pair<const void *, size_t>> data = {{codes.data(), codes.size() * 4}};
        if (scale) data.emplace_back(scales.data(), scales.size() * 4);
        run_graph(state, *unit, r.paths, data, job.output.data());
        if (!scale) for (size_t i = 0; i < r.n; ++i) job.output[i] *= scales[i / 128];
    } else {
        const size_t count = r.operation == BONSAI_NPU_CACHE_ROW ? r.n * r.m : r.n;
        if (!finite_array(static_cast<const float *>(r.a), count)) throw std::runtime_error("Nonfinite inputs require the original CPU operation");
        std::vector<std::pair<const void *, size_t>> data = {{r.a, count * 4}};
        if (r.operation == BONSAI_NPU_MULTIPLY) data.emplace_back(r.b, r.k * 4);
        if (r.operation == BONSAI_NPU_SWIGLU) data.emplace_back(r.b, r.n * 4);
        if (r.operation == BONSAI_NPU_CACHE_ROW) {
            const auto * mask = static_cast<const float *>(r.c);
            if (std::count(mask, mask + r.m, 1.0f) != 1 ||
                std::any_of(mask, mask + r.m, [](float v) { return v != 0.0f && v != 1.0f; }))
                throw std::runtime_error("Invalid cache row mask");
            data.emplace_back(r.b, r.n * 4);
            data.emplace_back(r.c, r.m * 4);
        }
        if (r.b && r.operation != BONSAI_NPU_PQ2_MATMUL &&
            !finite_array(static_cast<const float *>(r.b), r.operation == BONSAI_NPU_MULTIPLY ? r.k : r.n))
            throw std::runtime_error("Nonfinite second input requires the CPU operation");
        run_graph(state, *unit, r.paths, data, job.output.data());
    }
    job.elapsed_ms = milliseconds(begin);
}
#else
void execute(Manager &, bonsai_npu_job &) {
    throw std::runtime_error("This build has no SyNAP backend; CPU reference results are not NPU execution");
}
#endif
} // namespace

extern "C" uint32_t bonsai_npu_enabled(void) { try { return manager().enabled; } catch (...) { return 0; } }

extern "C" int bonsai_npu_would_try(const bonsai_npu_request * request) {
    try {
    if (!request || !output_size(*request)) return 0;
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    if ((state.enabled & request->paths) != request->paths) return 0;
    auto found = state.policies.find(request_key(*request));
    if (found != state.policies.end() && found->second.state == Policy::BLOCKED) {
        error_text = found->second.reason;
        return 0;
    }
    return 1;
    } catch (...) { return 0; }
}

static bonsai_npu_job * compute_impl(const bonsai_npu_request * request, int force) {
    error_text.clear();
    if (!request || !output_size(*request)) { error_text = "Unsupported operation, type or shape"; return nullptr; }
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    if (!force && (state.enabled & request->paths) != request->paths) return nullptr;
    const auto key = request_key(*request);
    state.each(request->paths, [](PathStats & p) { ++p.eligible; });
    auto found = state.policies.find(key);
    if (!force && found != state.policies.end() && found->second.state == Policy::BLOCKED) {
        error_text = found->second.reason;
        state.each(request->paths, [&](PathStats & p) { ++p.fallback; p.reason = error_text; });
        state.write();
        return nullptr;
    }
    if (!force && found == state.policies.end() && state.policies.size() >= MAX_POLICIES) {
        error_text = "Shape calibration cache is full; using the original CPU kernel";
        state.each(request->paths, [&](PathStats & p) { ++p.fallback; p.reason = error_text; });
        state.write();
        return nullptr;
    }
    auto job = std::make_unique<bonsai_npu_job>();
    job->request = *request;
    job->key = key;
    job->bytes = output_size(*request);
    job->output.resize((job->bytes + sizeof(float) - 1) / sizeof(float));
    job->force = force != 0;
    job->approved = !force && found != state.policies.end() && found->second.state == Policy::APPROVED;
    try {
        execute(state, *job);
        if (request->operation == BONSAI_NPU_ARGMAX) {
            int32_t index;
            std::memcpy(&index, job->output.data(), sizeof(index));
            if (index < 0 || static_cast<size_t>(index) >= request->n)
                throw std::runtime_error("NPU argmax returned an out-of-range index");
        } else if (!finite_array(job->output.data(), job->bytes / sizeof(float))) {
            throw std::runtime_error("NPU output was nonfinite; original CPU result retained");
        }
        if (request->operation == BONSAI_NPU_SOFTMAX) {
            double sum = 0;
            for (float value : job->output) {
                if (value < 0 || value > 1) throw std::runtime_error("NPU softmax returned an invalid probability");
                sum += value;
            }
            if (std::fabs(sum - 1.0) > 0.001) throw std::runtime_error("NPU softmax did not normalize probabilities");
        }
        state.each(request->paths, [&](PathStats & p) { ++p.candidates; p.compile_ms += job->compile_ms; });
        state.write();
        return job.release();
    } catch (const std::exception & exc) {
        error_text = exc.what();
    } catch (...) {
        error_text = "The native NPU path failed";
    }
    state.each(request->paths, [&](PathStats & p) { ++p.failures; ++p.fallback; p.reason = error_text; });
    if (!force) { auto & policy = state.policies[key]; policy.state = Policy::BLOCKED; policy.reason = error_text; }
    state.unavailable = error_text;
    state.write(true);
    return nullptr;
}

extern "C" bonsai_npu_job * bonsai_npu_compute(const bonsai_npu_request * request, int force) {
    // No allocation or SDK exception may cross a C/ggml boundary.
    try { return compute_impl(request, force); } catch (...) { return nullptr; }
}

extern "C" const void * bonsai_npu_output(const bonsai_npu_job * job) { return job ? job->output.data() : nullptr; }
extern "C" size_t bonsai_npu_output_size(const bonsai_npu_job * job) { return job ? job->bytes : 0; }
extern "C" double bonsai_npu_elapsed_ms(const bonsai_npu_job * job) { return job ? job->elapsed_ms : 0; }
extern "C" double bonsai_npu_compile_ms(const bonsai_npu_job * job) { return job ? job->compile_ms : 0; }
extern "C" int bonsai_npu_approved(const bonsai_npu_job * job) { return job && job->approved; }
extern "C" void bonsai_npu_add_elapsed(bonsai_npu_job * job, double elapsed) {
    if (job && std::isfinite(elapsed) && elapsed >= 0) job->elapsed_ms += elapsed;
}

extern "C" int bonsai_npu_stage_output(bonsai_npu_job * job, size_t stride, size_t offset) {
    try {
        if (!job || stride < sizeof(float) || offset > stride - sizeof(float) ||
            stride > 256 || job->bytes / sizeof(float) > MAX_ELEMENTS) return 0;
        const auto start = Clock::now();
        const size_t count = job->bytes / sizeof(float);
        job->staged_output.resize(count * stride);
        for (size_t i = 0; i < count; ++i)
            std::memcpy(job->staged_output.data() + i * stride + offset, job->output.data() + i, sizeof(float));
        job->staged_stride = stride;
        job->staged_offset = offset;
        job->elapsed_ms += milliseconds(start);
        return 1;
    } catch (...) { return 0; }
}

extern "C" int bonsai_npu_finish(bonsai_npu_job * job, const void * expected, size_t bytes,
                                 double cpu_ms, int optimized_cpu) {
    try {
    if (!job || !expected || bytes != job->bytes) return 0;
    // Use the staged destination representation for scalar decoder/sampler
    // comparisons. This also makes the measured final-copy work observable.
    if (job->staged_stride) {
        for (size_t i = 0; i < bytes / sizeof(float); ++i)
            std::memcpy(job->output.data() + i,
                        job->staged_output.data() + i * job->staged_stride + job->staged_offset, sizeof(float));
    }
    const bool correct = matches(job->request, expected, job->output.data(), bytes);
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    state.each(job->request.paths, [&](PathStats & p) {
        ++p.calibrated;
        if (std::isfinite(cpu_ms) && cpu_ms > 0) p.cpu_ms += cpu_ms;
        p.npu_ms += job->elapsed_ms;
        if (!correct) ++p.failures;
    });
    if (!job->force) {
        auto & policy = state.policies[job->key];
        // Several jobs for one cache tile (or decoder workers) can already be
        // in flight when the first comparison rejects the shape. Rejection is
        // terminal for this model process; later pending successes cannot
        // revive a numerically wrong or slower path.
        if (policy.state == Policy::BLOCKED) {
            state.each(job->request.paths, [&](PathStats & p) { p.reason = policy.reason; ++p.fallback; });
            state.write();
            return correct ? 1 : 0;
        }
        ++policy.samples;
        policy.cpu_ms += std::max(0.0, cpu_ms);
        policy.npu_ms += job->elapsed_ms;
        if (!correct) {
            policy.state = Policy::BLOCKED;
            policy.reason = "NPU output did not match the original CPU kernel; CPU retained";
        } else if (!optimized_cpu || !std::isfinite(cpu_ms) || cpu_ms <= 0 || job->elapsed_ms <= 0) {
            policy.state = Policy::BLOCKED;
            policy.reason = "Original CPU-kernel timing is unavailable; CPU retained";
        } else if (job->compile_ms > 0) {
            // The first inference after JIT may initialize device state. Check
            // its output, but do not decide speed from a cold first call.
            --policy.samples;
            policy.reason = "Cold graph validated; waiting for steady-state CPU comparison";
        } else if (cpu_ms / job->elapsed_ms < state.min_gain) {
            policy.state = Policy::BLOCKED;
            policy.reason = "Transfers and NPU work were not faster than the original CPU kernel";
        } else if (policy.samples >= 3) {
            if (policy.state != Policy::APPROVED) state.each(job->request.paths, [](PathStats & p) { ++p.profitable_shapes; });
            policy.state = Policy::APPROVED;
            policy.reason = "Three correct, faster comparisons against the original CPU kernel";
        } else {
            policy.reason = "Checking numerical results and original CPU-kernel speed";
        }
        state.each(job->request.paths, [&](PathStats & p) { p.reason = policy.reason; ++p.fallback; });
    }
    state.write();
    return correct ? 1 : 0;
    } catch (...) { return 0; }
}

extern "C" void bonsai_npu_used(bonsai_npu_job * job) {
    try {
    if (!job) return;
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    state.each(job->request.paths, [&](PathStats & p) { ++p.used; p.npu_ms += job->elapsed_ms; });
    state.write();
    } catch (...) { }
}
extern "C" void bonsai_npu_free(bonsai_npu_job * job) { delete job; }
extern "C" void bonsai_npu_fallback(uint32_t paths, const char * reason) {
    try {
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    state.each(paths, [&](PathStats & p) { ++p.fallback; if (reason) p.reason = reason; });
    state.write();
    } catch (...) { }
}
extern "C" const char * bonsai_npu_last_error(void) { return error_text.c_str(); }
extern "C" const char * bonsai_npu_statistics_json(void) {
    try {
    static thread_local std::string result;
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    result = state.json();
    return result.c_str();
    } catch (...) { return "{}"; }
}
extern "C" void bonsai_npu_flush_statistics(void) {
    try {
    auto & state = manager();
    std::lock_guard<std::mutex> lock(state.mutex);
    state.write(true);
    } catch (...) { }
}
extern "C" size_t bonsai_npu_reference_size(const bonsai_npu_request * request) {
    return request ? output_size(*request) : 0;
}
extern "C" int bonsai_npu_reference(const bonsai_npu_request * request, void * output, size_t bytes) {
    return request && reference(*request, output, bytes);
}
extern "C" float bonsai_npu_fp16_to_f32(uint16_t value) {
    uint32_t sign = static_cast<uint32_t>(value & 0x8000u) << 16;
    uint32_t exponent = (value >> 10) & 31u, fraction = value & 1023u, bits;
    if (exponent == 0) {
        if (fraction == 0) bits = sign;
        else {
            int exponent32 = 113;
            while (!(fraction & 1024u)) { fraction <<= 1; --exponent32; }
            bits = sign | (static_cast<uint32_t>(exponent32) << 23) | ((fraction & 1023u) << 13);
        }
    } else if (exponent == 31) bits = sign | 0x7f800000u | (fraction << 13);
    else bits = sign | ((exponent + 112u) << 23) | (fraction << 13);
    float out;
    std::memcpy(&out, &bits, sizeof(out));
    return out;
}

extern "C" const char * bonsai_npu_capabilities_json(void) {
#ifdef BONSAI_NPU_STUB_BACKEND
    static const char * build = "reference-only";
#else
    static const char * build = "native";
#endif
    static const std::string value = std::string("{\"version\":\"7.2.8\",\"abi\":1,\"backend\":\"synap-tim-vx\",\"build\":\"") + build +
        "\",\"hardware_checked\":false,\"paths\":["
        "{\"key\":\"prefill\",\"label\":\"Multi-token PQ2 matrix multiplication\",\"available\":true,\"scope\":\"Tiled prompt and MTP-verification matrix operations; original Q8 activation rounding retained\"},"
        "{\"key\":\"unpack\",\"label\":\"PQ2 weight unpacking\",\"available\":true,\"scope\":\"Live PQ2 row decoding including embedding reads; fused SIMD dot kernels remain unchanged\"},"
        "{\"key\":\"scale\",\"label\":\"PQ2 scale-factor broadcast\",\"available\":true,\"scope\":\"Live PQ2 row decoding; can fuse with unpacking\"},"
        "{\"key\":\"sign\",\"label\":\"Hadamard vector sign flips\",\"available\":true,\"scope\":\"Marked model activation and inverse-embedding sign transforms\"},"
        "{\"key\":\"activation\",\"label\":\"Nonlinear activations\",\"available\":true,\"scope\":\"F32 SiLU, sigmoid, softplus and SwiGLU operations\"},"
        "{\"key\":\"kv\",\"label\":\"Q4 cache row updates\",\"available\":true,\"scope\":\"Packed Q4 row writes; CPU quantizer, indexing, allocation and recurrent-state management retained\"},"
        "{\"key\":\"sampling\",\"label\":\"Argmax and top-p softmax\",\"available\":true,\"scope\":\"NPU argmax and softmax; ordered top-p filtering, candidate IDs and RNG retained on CPU\"}]}";
    return value.c_str();
}
