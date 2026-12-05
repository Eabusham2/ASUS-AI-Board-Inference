#!/usr/bin/env python3
"""MiniLM SyNAP NPU v4 -> v4.1: memory checks count swap as well as free RAM.

Without this, the NPU worker refuses to load (below NPU_MIN_AVAILABLE_MB) or
unloads itself (below 300 MiB / at 95%) whenever Bonsai is using swap, and
Bonsai's chat fails because the NPU is required. Same rule as Bonsai v7.2.2:
usable = MemAvailable + free swap, zram counted at NPU_ZRAM_CREDIT (default 0.5).
NPU_COUNT_SWAP=false restores the original RAM-only checks.
"""
from __future__ import annotations
import ast
from pathlib import Path
import sys

TARGET = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app/npu_worker.py')


def replace(source, old, new, *, label, count=1):
    seen = source.count(old)
    if seen != count:
        raise ValueError(f'{label}: expected {count} exact occurrence(s), got {seen}. Stopping upgrade before modifying source.')
    return source.replace(old, new, count)


src = TARGET.read_text()
if 'NPU_COUNT_SWAP' in src:
    raise ValueError('Patch appears already applied; build from bonsai-minilm-synap-arm64:v4')

src = replace(src, "MIN_FREE_MB = int(os.getenv('NPU_MIN_AVAILABLE_MB', '300'))\n",
    "MIN_FREE_MB = int(os.getenv('NPU_MIN_AVAILABLE_MB', '300'))\n"
    "COUNT_SWAP = os.getenv('NPU_COUNT_SWAP', 'true').lower() == 'true'\n"
    "ZRAM_CREDIT = min(max(float(os.getenv('NPU_ZRAM_CREDIT', '0.5')), 0.0), 1.0)\n",
    label='Swap settings')

src = replace(src, "def mem_avail_mb():\n", '''def swap_kib():
    """(capacity, free) of active swap in KiB; zram counts at ZRAM_CREDIT."""
    cap = free = 0.0
    if not COUNT_SWAP:
        return 0, 0
    try:
        for line in Path('/proc/swaps').read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 4:
                credit = ZRAM_CREDIT if parts[0].rsplit('/', 1)[-1].startswith('zram') else 1.0
                size, used = int(parts[2]), int(parts[3])
                cap += size * credit
                free += max(size - used, 0) * credit
    except (OSError, ValueError):
        pass
    return int(cap), int(free)


def mem_avail_mb():
''', label='Swap reader')

src = replace(src, '''        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) // 1024
''', '''        if line.startswith('MemAvailable:'):
            return (int(line.split()[1]) + swap_kib()[1]) // 1024
''', label='Load check RAM + swap')

src = replace(src, '''                    total=values.get('MemTotal',1)
                    avail=values.get('MemAvailable',0)
''', '''                    swap_cap, swap_free = swap_kib()
                    total=values.get('MemTotal',1)+swap_cap
                    avail=values.get('MemAvailable',0)+swap_free
''', label='Emergency check RAM + swap')

ast.parse(src, filename=str(TARGET))
TARGET.write_text(src)
print('NPU V4.1 PATCH OK: load and emergency checks count RAM + swap')
