"""Remove the embedding benchmark's overall timer from the verified v7.2.7 app."""
import ast


def replace(source, before, after, count=1):
    if source.count(before) != count:
        raise ValueError('Expected NPU embedding anchor ' + repr(before[:100]))
    return source.replace(before, after)


def patch(npu_source, js, html):
    npu_source = replace(npu_source,
        '"""Persistent NPU retrieval switch and a bounded, read-only embedding benchmark."""',
        '"""Persistent NPU retrieval switch and read-only embedding benchmark without an overall time limit."""')
    npu_source = replace(npu_source, 'BUDGET_SECONDS = 60\n',
        '# Bound stalled network operations, not the duration of the whole test.\nNETWORK_TIMEOUT_SECONDS = 30\n')
    npu_source = replace(npu_source,
        "    def cancel_benchmark(self, reason='NPU speed test stopped', *, job=None, timeout=False):",
        "    def cancel_benchmark(self, reason='NPU speed test stopped', *, job=None):")
    npu_source = replace(npu_source,
        "            self._benchmark.update(phase='cancelling', error=reason, timed_out=timeout)",
        "            self._benchmark.update(phase='cancelling', error=reason)")
    npu_source = replace(npu_source, '''        if time.monotonic() >= deadline:
            raise TimeoutError('NPU embedding test reached its 60-second time limit')
''', '')
    npu_source = replace(npu_source, 'event, generation, deadline)', 'event, generation)', count=10)
    npu_source = replace(npu_source,
        'connection = cls(url.hostname, url.port, timeout=max(0.1, min(10, deadline - time.monotonic())))',
        'connection = cls(url.hostname, url.port, timeout=NETWORK_TIMEOUT_SECONDS)')
    npu_source = replace(npu_source, '''        deadline = started + BUDGET_SECONDS
        timer = threading.Timer(max(0.001, deadline - time.monotonic()), lambda: self.cancel_benchmark(
            'NPU embedding test reached its 60-second time limit', job=job, timeout=True))
        timer.daemon = True
        timer.start()
''', '')
    npu_source = replace(npu_source, '''                timed_out = self._benchmark.get('timed_out') or isinstance(exc, TimeoutError)
                phase = 'error' if timed_out else 'cancelled' if cancelled else 'unavailable' if not samples else 'error'
                message = self._benchmark.get('error') if cancelled else str(exc)
''', '''                phase = 'cancelled' if cancelled else 'error' if samples or isinstance(exc, TimeoutError) else 'unavailable'
                if cancelled:
                    message = self._benchmark.get('error') or str(exc)
                elif isinstance(exc, TimeoutError):
                    message = 'NPU embedding network operation timed out (%s-second socket timeout)' % NETWORK_TIMEOUT_SECONDS
                else:
                    message = str(exc)
''')
    npu_source = replace(npu_source, '            timer.cancel()\n', '')
    html = replace(html,
        "Measures retrieval's embedding stage with one warmup and eight varied sample texts, with a 60-second limit.",
        "Measures retrieval's embedding stage with one warmup and eight varied sample texts. No overall time limit; Stop test cancels it. A stalled network operation times out after 30 seconds.")
    ast.parse(npu_source, filename='npu_settings.py')
    # The UI already polls actual monotonic elapsed time and has a Stop button.
    return npu_source, js, html
