// Inspect the actual tester inputs without running its main, a model or an NPU.
#define main board_only_path_test_main
#include "../path_test.cpp"
#undef main
#include <cassert>

int main() {
    const auto check = [](const char * name, uint32_t expected_mask) {
        const auto entries = cases(name);
        assert(entries.size() == 1);
        const auto & c = entries.front();
        assert(c.request.paths == expected_mask && c.request.operation == BONSAI_NPU_PQ2_DEQUANT);
        assert(c.request.n > 128 && c.request.n % 128 == 0);
        assert(c.request.a == c.packed.data() && c.packed.size() == c.request.n / 128 * 34);
    };
    check("unpack", BONSAI_NPU_UNPACK);
    check("scale", BONSAI_NPU_SCALE);
    check("unpack_scale", BONSAI_NPU_UNPACK | BONSAI_NPU_SCALE);
}
