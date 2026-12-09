"""Guard release entrypoints; manual model tests remain available off CI.

This checks executable workflow/build commands, not runtime source or docs.
New build or test entrypoints still require review for actual model execution.
"""
import ast
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
MANUAL_TESTS = {'real_smoke.py', 'run_lazy_kv_test.py', 'run_runtime_benchmark_test.py'}
RUNTIME_SCRIPTS = {'infer.py', 'worker.py', 'npu_worker.py', 'supervisor.py', 'authchat.py'}
MODEL_CALLS = {'InferenceSession', 'Network', 'predict', 'generate', 'forward',
               'spawn_model', 'start_benchmark', 'start_model', 'embed'}


def workflow_runs(source):
    """Read shell run scalars while ignoring descriptions, notes and other YAML."""
    lines = source.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r'^(\s*)(?:-\s*)?run:\s*(.*)$', line)
        if not match:
            continue
        indent, value = len(match[1]), match[2]
        if value.startswith(('|', '>')):
            block = []
            for following in lines[i + 1:]:
                if following.strip() and len(following) - len(following.lstrip()) <= indent:
                    break
                block.append(following)
            yield '\n'.join(block)
        else:
            yield value


def no_inference(command, label):
    lexer = shlex.shlex(command.replace('\\\n', ' '), posix=True, punctuation_chars=';&|()\n')
    lexer.whitespace = ' \t\r'
    lexer.whitespace_split = True
    words = list(lexer)
    def boundary(word):
        return bool(word) and all(char in ';&|()\n' for char in word)
    def is_executable(index):
        begin = index
        while begin and not boundary(words[begin - 1]):
            begin -= 1
        prefix = words[begin:index]
        while prefix and (prefix[0] in {'if', 'then', 'do', '!'} or re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', prefix[0])):
            prefix = prefix[1:]
        return (not prefix or prefix[0] in {'env', 'timeout', 'exec', 'command', 'nice', 'stdbuf', 'xargs'}
                or '-exec' in prefix or '-execdir' in prefix)
    for i, word in enumerate(words):
        name = Path(word).name
        script_name = Path(word.split(':', 1)[0]).name
        if script_name in MANUAL_TESTS:
            raise AssertionError(label + ': manual inference test ' + script_name)
        if name == 'docker' and i + 1 < len(words) and words[i + 1] in {'run', 'exec', 'compose'}:
            if label != 'build-images.sh':
                raise AssertionError(label + ': container execution belongs in the checked build entrypoint')
        if name in {'llama-server', 'llama-cli', 'llama-bench'} and is_executable(i):
            if i + 1 >= len(words) or words[i + 1] not in {'--help', '--version'}:
                raise AssertionError(label + ': model executable ' + name)
        if name == 'bonsai-npu-path-test' and is_executable(i):
            end = i + 1
            while end < len(words) and not boundary(words[end]) and not re.match(r'^\d*>', words[end]):
                end += 1
            if words[i + 1:end] not in (['--list'], ['--version']):
                raise AssertionError(label + ': native tensor execution is board-only')
        if name in {'bash', 'sh'} and words[i + 1:i + 2] == ['-c'] and i + 2 < len(words):
            no_inference(words[i + 2], label)
        if not re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', name):
            continue
        args = words[i + 1:]
        while args and args[0] in {'-u', '-B', '-I', '-s', '-S'}:
            args = args[1:]
        if args and Path(args[0]).name in RUNTIME_SCRIPTS:
            raise AssertionError(label + ': runtime entrypoint ' + args[0])
        if len(args) > 1 and args[0] == '-m' and args[1] + '.py' in RUNTIME_SCRIPTS:
            raise AssertionError(label + ': runtime module ' + args[1])
        if len(args) < 2 or args[0] != '-c':
            continue
        for node in ast.walk(ast.parse(args[1])):
            if not isinstance(node, ast.Call):
                continue
            call = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
            if call in MODEL_CALLS:
                raise AssertionError(label + ': model call ' + call)
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                owner = node.func.value.id
                if owner in {'infer', 'session', 'model', 'network'} and call in {'run', '__call__'}:
                    raise AssertionError(label + ': model execution ' + owner + '.' + call)
                if owner == 'subprocess' and call in {'run', 'Popen', 'call', 'check_call', 'check_output'}:
                    # The existing pinned-runtime flag check invokes only --help.
                    argv = node.args[0] if node.args else None
                    if not (isinstance(argv, (ast.List, ast.Tuple)) and len(argv.elts) == 2
                            and isinstance(argv.elts[1], ast.Constant)
                            and argv.elts[1].value in {'--help', '--version'}):
                        raise AssertionError(label + ': unreviewed inline subprocess')


class NoInferenceTests(unittest.TestCase):
    def test_executable_workflow_and_docker_build_commands(self):
        for path in sorted((ROOT / '.github/workflows').glob('*')):
            if path.suffix in {'.yml', '.yaml'}:
                for command in workflow_runs(path.read_text()):
                    no_inference(command, str(path.relative_to(ROOT)))
        no_inference((ROOT / 'scripts/build-images.sh').read_text(), 'build-images.sh')
        for path in sorted((ROOT / 'images').glob('*/Dockerfile')):
            for line in path.read_text().replace('\\\n', ' ').splitlines():
                if line.lstrip().startswith('RUN '):
                    no_inference(line.lstrip()[4:], str(path.relative_to(ROOT)))

    def test_rejects_previous_inference_steps_and_direct_model_calls(self):
        for command in (
            'python3 "$GITHUB_WORKSPACE/images/cpu-v7.2.4/tests/run_lazy_kv_test.py" runtime model lib',
            'python3 images/cpu-v7.2.6/tests/run_runtime_benchmark_test.py runtime model',
            'docker run -v "$PWD/images/minilm-cpu/tests/real_smoke.py:/test.py:ro" image /test.py',
            'python /app/infer.py /opt/minilm',
            'python3 -m npu_worker',
            '/opt/prism/llama-cli --model model.gguf --prompt hello',
            'set -eu\ntimeout 30 /opt/prism/llama-server --model model.gguf',
            'python -c "import onnxruntime as ort; ort.InferenceSession(\'model.onnx\')"',
            'python -c "from synap import Network; Network(\'model.synap\')"',
            'python -c "import subprocess; subprocess.run([\'llama-cli\', \'--model\', \'m.gguf\'])"',
            'docker run model-image /app/infer.py',
            '/opt/bonsai-npu/bonsai-npu-path-test --path prefill --iterations 12',
            'set -eu\n./bonsai-npu-path-test --path kv',
            'timeout 30 ./bonsai-npu-path-test --path sampling',
            'bash -c "./bonsai-npu-path-test --path activation"',
            './bonsai-npu-path-test --list --path sign',
            './bonsai-npu-path-test',
        ):
            with self.subTest(command=command):
                with self.assertRaises(AssertionError):
                    no_inference(command, 'regression fixture')

    def test_allows_source_compilation_flag_checks_and_manual_test_documentation(self):
        no_inference('python3 -m py_compile /app/infer.py /app/worker.py', 'syntax')
        no_inference('find /opt/prism -name llama-server -print', 'binary lookup')
        no_inference('/opt/prism/llama-server --help', 'flag check')
        no_inference('cmake --build /tmp/prism --target llama-server', 'model compile')
        no_inference('ldd /opt/prism/llama-server', 'model dependency check')
        no_inference('cp /tmp/build/llama-server /opt/prism/llama-server', 'model packaging')
        no_inference('/opt/bonsai-npu/bonsai-npu-path-test --list > /opt/bonsai-npu/capabilities.json', 'static native metadata')
        no_inference('env PATH=/usr/bin ./bonsai-npu-path-test --version', 'native version')
        no_inference('cmake --build /tmp/native --target bonsai-npu-path-test', 'native compile')
        no_inference('test -x /opt/bonsai-npu/bonsai-npu-path-test', 'native artifact')
        no_inference('# Run real_smoke.py manually on the board\ntrue', 'comment')
        self.assertEqual(list(workflow_runs('name: run_lazy_kv_test.py\nsteps:\n  - run: true\n')), ['true'])

    def assert_artifact_run(self, args, fallback):
        self.assertIn('--network', args)
        self.assertEqual(args[args.index('--network') + 1], 'none')
        self.assertIn('--read-only', args)
        self.assertIn('--entrypoint', args)
        self.assertEqual(args[args.index('--entrypoint') + 1], 'python')
        self.assertEqual(args[-4:], [fallback, '/app/verify_artifacts.py', '/app', '/opt/minilm'])
        self.assertFalse(any('real_smoke.py' in value for value in args))

    def test_build_uses_only_artifact_verification_in_container(self):
        source = (ROOT / 'scripts/build-images.sh').read_text()
        no_inference(source, 'build-images.sh')
        tags = dict(re.findall(r"(?m)^(cpu|npu|fallback)='([^']+)'", source))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            (root / 'bin').mkdir()
            shutil.copy2(ROOT / 'scripts/build-images.sh', root / 'scripts')
            manifest = (ROOT / 'images/build-order.txt').read_text()
            for line in manifest.splitlines():
                if not line.strip() or line.lstrip().startswith('#'):
                    continue
                context = root / line.split()[1]
                context.mkdir(parents=True, exist_ok=True)
                (context / 'Dockerfile').write_text('FROM scratch\n')
            (root / 'images/build-order.txt').write_text(manifest)
            for name in ('README.md', 'compose.yaml'):
                (root / name).write_text('Fixture\n')
            docker = root / 'bin/docker'
            docker.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['CI_DOCKER_LOG'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['image', 'inspect']:
    print('linux/arm64')
elif sys.argv[1] == 'save':
    sys.stdout.buffer.write(b'fake image archive')
''')
            docker.chmod(0o755)
            log = root / 'docker.jsonl'
            env = dict(os.environ, PATH=str(root / 'bin') + os.pathsep + os.environ['PATH'],
                       CI_DOCKER_LOG=str(log))
            subprocess.run(['bash', str(root / 'scripts/build-images.sh')], env=env,
                           check=True, capture_output=True, text=True)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertTrue(all(call[0] in {'build', 'image', 'run', 'save'} for call in calls))
            runs = [call[1:] for call in calls if call[0] == 'run']
            self.assertEqual(len(runs), 1, 'Only the artifact verifier may run a built image')
            self.assert_artifact_run(runs[0], tags['fallback'])
            self.assertTrue((root / 'dist/SHA256SUMS').is_file())


if __name__ == '__main__':
    unittest.main()
