"""Exercise artifact checks with tiny files and fake native dependency modules."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('artifact_verifier', HERE / 'verify_artifacts.py')
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = self.root / 'app'
        self.models = self.root / 'models'
        self.app.mkdir()
        self.models.mkdir()
        files = {'minilm.onnx': b'fixture only; not a model',
                 'tokenizer.json': json.dumps({'model': {'type': 'WordPiece'}}).encode()}
        for name, data in files.items():
            (self.models / name).write_bytes(data)
        for name in ('MODEL_CARD.md', 'LICENSE'):
            (self.models / name).write_text('Fixture documentation\n')
        for name in verifier.SOURCES:
            # Valid syntax, but importing/executing runtime source must fail.
            (self.app / name).write_text('raise AssertionError("Runtime was executed")\n')
        self.hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        self.modules = {name: SimpleNamespace() for name in verifier.DEPENDENCIES}
        self.modules['onnxruntime'].get_available_providers = lambda: ['CPUExecutionProvider']
        for p in (patch.dict(verifier.MODEL_HASHES, self.hashes, clear=True),
                  patch.object(verifier.metadata, 'version', side_effect=verifier.DEPENDENCIES.__getitem__),
                  patch.object(verifier.importlib, 'import_module', side_effect=self.modules.__getitem__)):
            p.start()
            self.addCleanup(p.stop)

    def test_verifies_without_loading_source_or_model(self):
        result = verifier.verify(self.app, self.models)
        self.assertEqual(result['sha256'], self.hashes)
        self.assertEqual(result['dependencies'], verifier.DEPENDENCIES)
        self.assertFalse(result['inference_executed'])
        self.assertEqual(result['providers'], ['CPUExecutionProvider'])

    def test_corrupt_model_or_tokenizer_is_rejected(self):
        for name in self.hashes:
            with self.subTest(name=name):
                path = self.models / name
                original = path.read_bytes()
                path.write_bytes(original + b'corrupt')
                with self.assertRaisesRegex(ValueError, 'SHA256 mismatch: ' + name):
                    verifier.verify(self.app, self.models)
                path.write_bytes(original)

    def test_missing_documentation_and_invalid_source_are_rejected(self):
        (self.models / 'LICENSE').write_text('')
        with self.assertRaisesRegex(ValueError, 'Missing model documentation: LICENSE'):
            verifier.verify(self.app, self.models)
        (self.models / 'LICENSE').write_text('Fixture license')
        (self.app / 'infer.py').write_text('def broken(:\n')
        with self.assertRaises(SyntaxError):
            verifier.verify(self.app, self.models)

    def test_dependency_mismatch_and_native_import_error_are_rejected(self):
        with patch.object(verifier.metadata, 'version', return_value='wrong'):
            with self.assertRaisesRegex(ValueError, 'Dependency version mismatch'):
                verifier.verify(self.app, self.models)
        with patch.object(verifier.importlib, 'import_module', side_effect=ImportError('missing native library')):
            with self.assertRaisesRegex(ImportError, 'missing native library'):
                verifier.verify(self.app, self.models)

    def test_missing_cpu_provider_is_rejected(self):
        self.modules['onnxruntime'].get_available_providers = lambda: ['AzureExecutionProvider']
        with self.assertRaisesRegex(ValueError, 'CPU execution provider is unavailable'):
            verifier.verify(self.app, self.models)


if __name__ == '__main__':
    # The production verifier must use the same immutable artifacts as the build.
    dockerfile = (HERE / 'Dockerfile').read_text()
    for filename, digest in verifier.MODEL_HASHES.items():
        assert digest + '  ' + filename in dockerfile
    assert 'verify_artifacts.py /app/' in dockerfile
    unittest.main()
