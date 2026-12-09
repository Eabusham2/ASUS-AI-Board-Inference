#!/usr/bin/env python3
"""CPU-only native math/calibration and source-patch checks; no model or NPU calls."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

NATIVE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('patch_prism_native', NATIVE / 'patch_prism.py')
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)


def fixture(root):
    sources = {
        'CMakeLists.txt': 'cmake_minimum_required(VERSION 3.16)\nproject(fixture)\n',
        'ggml/src/ggml-cpu/ggml-cpu.c': '''struct ggml_threadpool { int field; };
        const struct ggml_tensor * mul_w = (mul_node->src[0] == node)
        const int n_fused = ggml_cpu_try_fuse_ops(cgraph, node_n, &params, cplan);
        if (n_fused > 0) {
            node_n += n_fused;
        } else {
            ggml_compute_forward(&params, node);
        }
''',
        'ggml/src/ggml-quants.c': '''void dequantize_row_pq2_0(const void *x, float *y, int64_t k) {
    original_cpu_quant_decoder(x, y, k);
}
''',
        'src/llama-graph.cpp': '''    x = ggml_mul(ctx0, x, t.signs);
    cur = ggml_mul(ctx0, cur, it->second.signs);
    cb(cur, "embd", -1);
''',
        'src/models/qwen35.cpp': '''    e = ggml_mul(ctx0, e, inv->signs);
    cb(e, "mtp_tok_embd", 32);
''',
        'src/llama-sampler.cpp': '''static void llama_sampler_softmax_impl(llama_token_data_array * cur_p, bool do_sort) {
    if (do_sort) { original_sort(); }
    float max_l = cur_p->data[0].logit;
    original_cpu_softmax(cur_p);
}
static void llama_sampler_greedy_apply(void * smpl, llama_token_data_array * cur_p) {
    original_cpu_greedy(cur_p);
}
''',
    }
    for relative, text in sources.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return sources


class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which('g++')
        if not compiler:
            raise RuntimeError('g++ is required for CPU-only native compile checks')
        cls.directory = tempfile.TemporaryDirectory(prefix='bonsai-native-test-')
        cls.work = Path(cls.directory.name)
        cls.reference = cls.work / 'native-reference-test'
        cls.harness = cls.work / 'native-harness-stub'
        common = [compiler, '-std=c++17', '-O2', '-Wall', '-Wextra', '-Werror', '-pthread']
        subprocess.run(common + [str(NATIVE / 'tests/reference_test.cpp'), '-o', str(cls.reference)], check=True)
        bridge = cls.work / 'stub.o'
        subprocess.run(common + ['-DBONSAI_NPU_STUB_BACKEND=1', '-c', str(NATIVE / 'bridge.cpp'),
                                 '-o', str(bridge)], check=True)
        subprocess.run(common + [str(bridge), str(NATIVE / 'path_test.cpp'), '-o', str(cls.harness)], check=True)
        cls.cases = cls.work / 'path-case-contract'
        subprocess.run(common + [str(bridge), str(NATIVE / 'tests/path_case_test.cpp'),
                                 '-o', str(cls.cases)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_reference_math_and_calibration(self):
        result = subprocess.run([str(self.reference)], check=True, capture_output=True, text=True)
        self.assertIn('no NPU execution', result.stdout)

    def test_pq2_fixture_masks_match_the_individual_and_fused_graphs(self):
        subprocess.run([str(self.cases)], check=True)

    def test_static_capabilities_do_not_probe_hardware(self):
        result = subprocess.run([str(self.harness), '--list'], check=True, capture_output=True, text=True)
        data = json.loads(result.stdout)
        self.assertFalse(data['hardware_checked'])
        self.assertEqual(data['build'], 'reference-only')
        self.assertEqual({row['key'] for row in data['paths']}, {'prefill', 'unpack', 'scale', 'sign', 'activation', 'kv', 'sampling'})

    def test_pinned_patch_contract_and_idempotence(self):
        with tempfile.TemporaryDirectory(prefix='bonsai-patch-test-') as directory:
            root = Path(directory)
            fixture(root)
            patcher.patch(root, NATIVE)
            cpu = (root / 'ggml/src/ggml-cpu/ggml-cpu.c').read_text()
            self.assertIn('const bool bonsai_compare = tp->bonsai_npu_cookie != NULL', cpu)
            self.assertLess(cpu.index('ggml_barrier(tp);'), cpu.index('tp->bonsai_npu_cpu_started = ggml_time_us();'))
            self.assertIn('if (bonsai_compare)', cpu)
            self.assertIn('original_cpu_quant_decoder', (root / 'ggml/src/ggml-quants.c').read_text())
            graph = (root / 'src/llama-graph.cpp').read_text()
            self.assertIn('ggml_set_name(t.signs, "bonsai_npu_signs")', graph)
            self.assertIn('ggml_set_name(it->second.signs, "bonsai_npu_signs")', graph)
            self.assertIn('cb(cur, "embd", -1)', graph)
            sampler = (root / 'src/llama-sampler.cpp').read_text()
            self.assertIn('original_cpu_softmax', sampler)
            self.assertIn('catch (...)', sampler)
            self.assertIn('bonsai_npu_stage_output(job, stride, offset)', sampler)
            self.assertLess(sampler.index('bonsai_npu_would_try'), sampler.index('logits.reserve'))
            self.assertNotIn('std::vector<float> reference(cur_p->size)', sampler)
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            patcher.patch(root, NATIVE)
            after = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            self.assertEqual(before, after)

    def test_anchor_failure_leaves_source_untouched(self):
        with tempfile.TemporaryDirectory(prefix='bonsai-patch-test-') as directory:
            root = Path(directory)
            sources = fixture(root)
            cpu = root / 'ggml/src/ggml-cpu/ggml-cpu.c'
            cpu.write_text(cpu.read_text().replace('struct ggml_threadpool {', 'struct changed_threadpool {'))
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            with self.assertRaises(RuntimeError):
                patcher.patch(root, NATIVE)
            self.assertFalse((root / 'bonsai_npu').exists())
            self.assertEqual(before, {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()})


if __name__ == '__main__':
    unittest.main(verbosity=2)
