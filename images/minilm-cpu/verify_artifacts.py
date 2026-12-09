"""Validate the shipped CPU artifacts without loading or executing a model."""
import ast
import hashlib
import importlib
from importlib import metadata
import json
from pathlib import Path
import sys


MODEL_HASHES = {
    'minilm.onnx': '4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474',
    'tokenizer.json': 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037',
}
DEPENDENCIES = {'numpy': '1.26.4', 'onnxruntime': '1.20.1', 'tokenizers': '0.21.4'}
SOURCES = ('infer.py', 'worker.py', 'notes_reader.py')


def verify(app_dir, model_dir):
    app_dir, model_dir = Path(app_dir), Path(model_dir)
    hashes = {}
    for name, expected in MODEL_HASHES.items():
        digest = hashlib.sha256()
        with (model_dir / name).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        hashes[name] = digest.hexdigest()
        if hashes[name] != expected:
            raise ValueError('Artifact SHA256 mismatch: ' + name)
    with (model_dir / 'tokenizer.json').open(encoding='utf-8') as stream:
        if not isinstance(json.load(stream), dict):
            raise ValueError('Tokenizer JSON must be an object')
    for name in ('MODEL_CARD.md', 'LICENSE'):
        if not (model_dir / name).is_file() or not (model_dir / name).stat().st_size:
            raise ValueError('Missing model documentation: ' + name)
    for name in SOURCES:
        path = app_dir / name
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))

    versions = {}
    modules = {}
    for name, expected in DEPENDENCIES.items():
        versions[name] = metadata.version(name)
        if versions[name] != expected:
            raise ValueError('Dependency version mismatch: ' + name)
        # Import native extensions to detect missing shared libraries. Do not
        # construct a tokenizer, an inference session or a model.
        modules[name] = importlib.import_module(name)
    providers = modules['onnxruntime'].get_available_providers()
    if 'CPUExecutionProvider' not in providers:
        raise ValueError('ONNX Runtime CPU execution provider is unavailable')
    return {'sha256': hashes, 'dependencies': versions, 'providers': providers,
            'sources': list(SOURCES), 'inference_executed': False}


if __name__ == '__main__':
    if len(sys.argv) not in (1, 3):
        raise SystemExit('Usage: verify_artifacts.py [APP_DIR MODEL_DIR]')
    app, models = sys.argv[1:] if len(sys.argv) == 3 else ('/app', '/opt/minilm')
    print(json.dumps(verify(app, models), sort_keys=True))
