// lazy_kv_clear.c - make llama.cpp's KV cache grow as it is used instead of
// claiming all of its RAM up front.
//
// llama.cpp zero-fills the whole KV cache when it is created and on every clear
// (llama-kv-cache.cpp -> ggml_backend_buffer_clear -> memset). That memset touches
// every page, so a 65,536-token cache takes its full size in RAM (or swap) before
// the first token. This library is LD_PRELOADed into llama-server and takes over
// ggml_backend_buffer_clear for plain-RAM CPU buffers ("CPU" buffer type) cleared
// to 0: it zeroes the partial pages at both ends and releases the whole pages in
// between with madvise(MADV_DONTNEED). Linux then returns fresh zero pages on the
// next access, so the contents are exactly the same zeros, but RAM is only used
// for the cells that are actually written. Anything else (other buffer types,
// non-zero values, small buffers, or a failed madvise) goes to the original
// function unchanged.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

typedef struct ggml_backend_buffer *buffer_t;
typedef struct ggml_backend_buffer_type *buffer_type_t;

static void (*real_clear)(buffer_t, uint8_t);
static void *(*get_base)(buffer_t);
static size_t (*get_size)(buffer_t);
static buffer_type_t (*get_type)(buffer_t);
static const char *(*type_name)(buffer_type_t);

static void resolve(void) {
    real_clear = (void (*)(buffer_t, uint8_t))dlsym(RTLD_NEXT, "ggml_backend_buffer_clear");
    get_base = (void *(*)(buffer_t))dlsym(RTLD_DEFAULT, "ggml_backend_buffer_get_base");
    get_size = (size_t (*)(buffer_t))dlsym(RTLD_DEFAULT, "ggml_backend_buffer_get_size");
    get_type = (buffer_type_t (*)(buffer_t))dlsym(RTLD_DEFAULT, "ggml_backend_buffer_get_type");
    type_name = (const char *(*)(buffer_type_t))dlsym(RTLD_DEFAULT, "ggml_backend_buft_name");
}

void ggml_backend_buffer_clear(buffer_t buffer, uint8_t value) {
    if (!real_clear) {
        resolve();
        if (!real_clear) {
            fprintf(stderr, "lazy_kv_clear: ggml_backend_buffer_clear not found\n");
            abort();
        }
    }
    if (value == 0 && buffer && get_base && get_size && get_type && type_name) {
        const char *name = type_name(get_type(buffer));
        size_t size = get_size(buffer);
        long page = sysconf(_SC_PAGESIZE);
        if (name && strcmp(name, "CPU") == 0 && page > 0 && size >= ((size_t)1 << 20)) {
            uintptr_t start = (uintptr_t)get_base(buffer);
            uintptr_t end = start + size;
            uintptr_t first = (start + (uintptr_t)page - 1) & ~((uintptr_t)page - 1);
            uintptr_t last = end & ~((uintptr_t)page - 1);
            if (start && last > first && madvise((void *)first, last - first, MADV_DONTNEED) == 0) {
                memset((void *)start, 0, first - start);
                memset((void *)last, 0, end - last);
                if (getenv("LAZY_KV_DEBUG")) {
                    fprintf(stderr, "lazy_kv_clear: released %zu MiB (%s buffer)\n",
                            (size_t)((last - first) >> 20), name);
                }
                return;
            }
        }
    }
    real_clear(buffer, value);
}
