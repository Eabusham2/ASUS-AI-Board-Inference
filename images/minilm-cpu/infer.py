"""On-demand CPU-only inference. The process exits after one retrieval to release native RAM."""
import json
import math
from pathlib import Path
import sys
import time


def run(data, directory, deadline):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
    tokenizer.enable_truncation(max_length=128)
    tokenizer.no_padding()
    opt = ort.SessionOptions()
    opt.intra_op_num_threads, opt.inter_op_num_threads = 1, 1
    opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opt.enable_cpu_mem_arena = False
    opt.enable_mem_pattern = False
    opt.add_session_config_entry('session.intra_op.allow_spinning', '0')
    session = ort.InferenceSession(str(directory / 'minilm.onnx'), sess_options=opt,
                                   providers=['CPUExecutionProvider'])
    inputs = [i.name for i in session.get_inputs()]

    def embed(text):
        t = tokenizer.encode(text)
        arrays = {k: np.asarray([v], dtype=np.int64) for k, v in
                  [('input_ids', t.ids), ('attention_mask', t.attention_mask), ('token_type_ids', t.type_ids)]}
        hidden = session.run(None, {key: arrays[key] for key in inputs})[0]
        if hidden.shape != (1, len(t.ids), 384):
            raise ValueError('Unexpected MiniLM output dimensions')
        mask = arrays['attention_mask'][0].astype(np.float32)
        vector = np.sum(hidden[0] * mask[:, None], axis=0) / max(float(mask.sum()), 1)
        norm = float(np.linalg.norm(vector))
        if not math.isfinite(norm) or norm < 1e-8:
            raise ValueError('Invalid embedding norm')
        return (vector / norm).tolist()

    query = embed(data['query'])
    vectors = {}
    for key, text in data['pending']:
        if time.monotonic() >= deadline:
            break
        vectors[key] = embed(text)
    return {'query': query, 'vectors': vectors}


if __name__ == '__main__':
    result = run(json.load(sys.stdin), Path(sys.argv[1]), float(sys.argv[2]))
    json.dump(result, sys.stdout, allow_nan=False, separators=(',', ':'))
