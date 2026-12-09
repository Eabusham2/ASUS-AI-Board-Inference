#ifndef BONSAI_NPU_BRIDGE_H
#define BONSAI_NPU_BRIDGE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define BONSAI_NPU_ABI 1
enum bonsai_npu_path {
    BONSAI_NPU_PREFILL = 1u << 0, BONSAI_NPU_UNPACK = 1u << 1,
    BONSAI_NPU_SCALE = 1u << 2, BONSAI_NPU_SIGN = 1u << 3,
    BONSAI_NPU_ACTIVATION = 1u << 4, BONSAI_NPU_KV = 1u << 5,
    BONSAI_NPU_SAMPLING = 1u << 6
};
enum bonsai_npu_operation {
    BONSAI_NPU_PQ2_MATMUL = 1, BONSAI_NPU_PQ2_DEQUANT,
    BONSAI_NPU_MULTIPLY, BONSAI_NPU_SILU, BONSAI_NPU_SIGMOID,
    BONSAI_NPU_SOFTPLUS, BONSAI_NPU_SWIGLU, BONSAI_NPU_CACHE_ROW,
    BONSAI_NPU_ARGMAX, BONSAI_NPU_SOFTMAX
};

/* Contiguous host data. PQ2 is the pinned 34-byte block (fp16 + 32 bytes).
 * MATMUL: a[m,k] packed PQ2, b[n,k] F32, result[n,m] F32.
 * DEQUANT: a[n] packed PQ2, result[n] F32; path mask selects unpack/scale.
 * MULTIPLY: a[n] and repeated b[k], result[n].
 * CACHE_ROW: a[m,n] existing packed bytes represented exactly as F32,
 *            b[n] new row and c[m] one-hot row mask, result[m,n] F32.
 * Other operations use a[n] and (SWIGLU only) b[n]. ARGMAX returns int32.
 * The caller owns inputs until bonsai_npu_compute returns.
 */
struct bonsai_npu_request {
    uint32_t abi;
    uint32_t paths;
    uint32_t operation;
    size_t n, m, k;
    const void * a;
    const void * b;
    const void * c;
};

struct bonsai_npu_job;
uint32_t bonsai_npu_enabled(void);
int bonsai_npu_would_try(const struct bonsai_npu_request * request);
/* force is reserved for the explicit synthetic on-device tester. */
struct bonsai_npu_job * bonsai_npu_compute(const struct bonsai_npu_request * request, int force);
const void * bonsai_npu_output(const struct bonsai_npu_job * job);
size_t bonsai_npu_output_size(const struct bonsai_npu_job * job);
double bonsai_npu_elapsed_ms(const struct bonsai_npu_job * job);
double bonsai_npu_compile_ms(const struct bonsai_npu_job * job);
void bonsai_npu_add_elapsed(struct bonsai_npu_job * job, double milliseconds);
int bonsai_npu_stage_output(struct bonsai_npu_job * job, size_t stride, size_t offset);
int bonsai_npu_approved(const struct bonsai_npu_job * job);
/* Compare against the untouched original CPU kernel after all workers finish.
 * Calibration never writes the NPU candidate into live model/cache buffers.
 * Returns numerical correctness; only three consistently faster samples allow
 * a shape to bypass its original CPU operation on subsequent calls.
 */
int bonsai_npu_finish(struct bonsai_npu_job * job, const void * reference,
                     size_t bytes, double cpu_ms, int optimized_cpu);
void bonsai_npu_used(struct bonsai_npu_job * job);
void bonsai_npu_free(struct bonsai_npu_job * job);
void bonsai_npu_fallback(uint32_t paths, const char * reason);
const char * bonsai_npu_last_error(void);
const char * bonsai_npu_capabilities_json(void);
const char * bonsai_npu_statistics_json(void);
void bonsai_npu_flush_statistics(void);
/* Standalone reference math is for synthetic tests, never a claimed NPU path. */
size_t bonsai_npu_reference_size(const struct bonsai_npu_request * request);
int bonsai_npu_reference(const struct bonsai_npu_request * request, void * output, size_t bytes);
float bonsai_npu_fp16_to_f32(uint16_t value);

/* Hooks for the existing scalar PQ2 decoder and CPU samplers. The stride and
 * field offsets let the sampler retain llama_token_data ordering and RNG. */
int bonsai_npu_try_dequant_pq2(const void * packed, float * output, int64_t n);
int bonsai_npu_try_argmax(const void * records, size_t n, size_t stride,
                         size_t logit_offset, int64_t * selected);
int bonsai_npu_try_softmax(void * records, size_t n, size_t stride,
                          size_t logit_offset, size_t probability_offset);

#ifdef __cplusplus
}
#endif
#endif
