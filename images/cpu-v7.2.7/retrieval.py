"""NPU-first note selection. CPU is optional and cannot satisfy hardware-only tests."""
import http.client
import json
import os

ADDRESS = ('embeddings-cpu', 8091)
CPU_ENABLED = os.getenv('BONSAI_CPU_EMBED_FALLBACK', 'true').lower() == 'true'
TIMEOUT = max(3, min(int(os.getenv('CPU_EMBED_SECONDS', '12')), 30) + 2)


def request_cpu(question, key):
    # Dedicated, unexposed Compose endpoint; do not use redirects/proxy env for this token.
    client = http.client.HTTPConnection(*ADDRESS, timeout=TIMEOUT)
    try:
        client.request('POST', '/retrieve', json.dumps({'query': question, 'k': 3}),
                       {'Content-Type': 'application/json', 'X-NPU-Token': key})
        response = client.getresponse()
        raw = response.read(32001)
        if len(raw) > 32000:
            raise RuntimeError('CPU fallback returned an oversized reply')
        data = json.loads(raw)
        if not isinstance(data, dict) or response.status != 200:
            raise RuntimeError(str(data.get('error', 'CPU fallback unavailable'))[:200]
                               if isinstance(data, dict) else 'Invalid CPU response')
        ok = (data.get('backend') == 'onnx-cpu' and data.get('cpu_executed') is True)
        empty = (data.get('backend') == 'none' and data.get('cpu_executed') is False
                 and data.get('total_records') == 0 and data.get('items') == [])
        if not (ok or empty) or data.get('npu_executed') is not False or not isinstance(data.get('items'), list):
            raise RuntimeError('CPU fallback did not confirm its backend')
        return data
    finally:
        client.close()


def select(core, question, generation):
    def status(backend, **details):
        with core.LOCK:
            core.STATE['retrieval_last'] = dict(backend=backend, **details)
    if not core.NPU_CONTROL.enabled:
        status('off')
        return None
    if not core.npu_skipping():
        try:
            result = core.npu_request('/retrieve', {'query': question, 'k': 3}, timeout=core.NPU_TIMEOUT)
            if result.get('backend') != 'synap-npu' or result.get('npu_executed') is not True or not isinstance(result.get('items'), list):
                raise RuntimeError('No confirmed SyNAP inference')
        except Exception as exc:
            with core.LOCK:
                core.STATE['npu_last_error'] = str(exc)[:400]
                core.npu_failed()
            if core.NPU_REQUIRED and core.NPU_CONTROL.enabled:
                status('unavailable')
                raise RuntimeError('NPU is required for Bonsai replies: '+str(exc)) from exc
        else:
            with core.LOCK:
                core.STATE['npu_used_calls'] += 1
            if not core.NPU_CONTROL.enabled:
                status('off')
                return None
            status('synap-npu')
            return result
    if not core.NPU_CONTROL.enabled or not CPU_ENABLED or core.NPU_REQUIRED:
        status('off' if not core.NPU_CONTROL.enabled else 'unavailable')
        return None
    core.EMERGENCY.check_start(generation)
    try:
        result = request_cpu(question, core.NPU_KEY)
    except (ValueError, OSError, RuntimeError, http.client.HTTPException) as exc:
        status('unavailable', cpu_error=str(exc)[:200])
        return None  # optional retrieval never makes the chat depend on either worker
    if not core.NPU_CONTROL.enabled:
        status('off')
        return None
    if result['cpu_executed']:
        with core.LOCK:
            core.STATE['cpu_retrieval_calls'] = core.STATE.get('cpu_retrieval_calls', 0) + 1
    status(result['backend'], indexed_records=result.get('indexed_records'), total_records=result.get('total_records'))
    return result
