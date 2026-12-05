#!/usr/bin/env python3
"""Bonsai v7.2.1 -> v7.2.2: memory guards count swap as well as free RAM.

Edits the source already present in the v7.2.1-prism-toggle-http Docker image.
The start guard, the chat pre-check and the emergency watchdog all use
"usable" memory = MemAvailable + free swap. zram is RAM-backed, so its free
space counts at BONSAI_ZRAM_CREDIT (default 0.5); swap files and partitions
count in full. BONSAI_COUNT_SWAP=false restores the original RAM-only checks.

Fails the Docker build if an expected source anchor is missing instead of
silently shipping a half-upgraded application.
"""
from __future__ import annotations
import ast
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
VERSION = '7.2.2-swap-aware-guard'


def replace(source, old, new, *, label, count=1):
    seen = source.count(old)
    if seen != count:
        raise ValueError(f'{label}: expected {count} exact occurrence(s), got {seen}. Stopping upgrade before modifying source.')
    return source.replace(old, new, count)


supfile = ROOT / 'supervisor.py'
authfile = ROOT / 'authchat.py'
for f in (supfile, authfile):
    if not f.is_file():
        raise FileNotFoundError('Missing Bonsai v7.2.1 source: ' + str(f))
sup = supfile.read_text()
auth = authfile.read_text()
if 'BONSAI_COUNT_SWAP' in sup or VERSION in auth:
    raise ValueError('Patch appears already applied; build from the v7.2.1-prism-toggle-http image')
if '7.2.1-prism-thinking-http-hotfix' not in auth:
    raise ValueError('Base image is not Bonsai v7.2.1-prism-toggle-http')

# ---- settings -------------------------------------------------------------
sup = replace(sup,
    "CRITICAL_PCT = int(os.environ.get('BONSAI_EMERGENCY_USED_PCT', '95'))\n",
    "CRITICAL_PCT = int(os.environ.get('BONSAI_EMERGENCY_USED_PCT', '95'))\n"
    "COUNT_SWAP = os.environ.get('BONSAI_COUNT_SWAP', 'true').lower() == 'true'\n"
    "ZRAM_CREDIT = min(max(float(os.environ.get('BONSAI_ZRAM_CREDIT', '0.5')), 0.0), 1.0)\n"
    "SWAP_LABEL = ' + swap' if COUNT_SWAP else ''\n",
    label='Swap settings')

# ---- host memory: RAM + swap ----------------------------------------------
sup = replace(sup, "def host_mem():\n", '''def swap_devices():
    """Active swap areas from /proc/swaps (sizes in KiB)."""
    devices = []
    try:
        with open(PROC_ROOT / 'swaps', 'rt') as f:
            next(f, None)
            for line in f:
                parts = line.split()
                if len(parts) >= 4:
                    name = parts[0]
                    devices.append({'name': name, 'size_kib': int(parts[2]), 'used_kib': int(parts[3]),
                                    'zram': name.rsplit('/', 1)[-1].startswith('zram')})
    except (OSError, ValueError):
        pass
    return devices


def host_mem():
''', label='Swap device reader')

sup = replace(sup, '''    total = data['MemTotal']; avail = data['MemAvailable']
    used_pct = round(100 * (total - avail) / total, 2) if total else 0
    return {'total_mib': round(total / 1024), 'available_mib': round(avail / 1024),
            'used_pct': used_pct, 'swap_total_mib': round(data.get('SwapTotal', 0) / 1024)}
''', '''    total = data['MemTotal']; avail = data['MemAvailable']
    used_pct = round(100 * (total - avail) / total, 2) if total else 0
    # v7.2.2: usable = free RAM + free swap. zram is RAM-backed, so only
    # ZRAM_CREDIT of its free space counts; swap files/partitions count in full.
    swap_free = swap_cap = 0.0
    if COUNT_SWAP:
        for dev in swap_devices():
            credit = ZRAM_CREDIT if dev['zram'] else 1.0
            swap_cap += dev['size_kib'] * credit
            swap_free += max(dev['size_kib'] - dev['used_kib'], 0) * credit
    usable = avail + swap_free
    capacity = total + swap_cap
    usable_used_pct = round(100 * (capacity - usable) / capacity, 2) if capacity else 0
    return {'total_mib': round(total / 1024), 'available_mib': round(avail / 1024),
            'used_pct': used_pct, 'swap_total_mib': round(data.get('SwapTotal', 0) / 1024),
            'swap_counted': COUNT_SWAP, 'zram_credit': ZRAM_CREDIT,
            'swap_usable_mib': round(swap_free / 1024), 'usable_mib': round(usable / 1024),
            'usable_used_pct': usable_used_pct}
''', label='host_mem RAM + swap')

# ---- container cgroup: RAM + swap -----------------------------------------
sup = replace(sup, '''def container_mem():
    # v2 or v1 cgroup; may be absent in the embedded kernel.
    candidates = [(Path('/sys/fs/cgroup/memory.current'), Path('/sys/fs/cgroup/memory.max')),
                  (Path('/sys/fs/cgroup/memory/memory.usage_in_bytes'),
                   Path('/sys/fs/cgroup/memory/memory.limit_in_bytes'))]
    for curr, limit in candidates:
        try:
            used, cap = curr.read_text().strip(), limit.read_text().strip()
            if cap != 'max' and int(cap) < 1 << 55:
                return {'used_mib': round(int(used)/1048576), 'limit_mib': round(int(cap)/1048576),
                        'used_pct': round(int(used)*100/int(cap), 2)}
        except (OSError, ValueError, ZeroDivisionError):
            pass
    return None
''', '''def _cg_int(path):
    value = path.read_text().strip()
    return None if value == 'max' else int(value)


def container_mem():
    # v2 or v1 cgroup; may be absent in the embedded kernel.
    # v7.2.2: when swap is counted, used_pct is RAM + swap against the container's
    # RAM + swap limit. It is None when this container's swap is not capped (no swap
    # accounting in the kernel); the host RAM + swap guard still applies then.
    big = 1 << 55
    layouts = [(Path('/sys/fs/cgroup/memory.current'), Path('/sys/fs/cgroup/memory.max'),
                Path('/sys/fs/cgroup/memory.swap.current'), Path('/sys/fs/cgroup/memory.swap.max'), False),
               (Path('/sys/fs/cgroup/memory/memory.usage_in_bytes'),
                Path('/sys/fs/cgroup/memory/memory.limit_in_bytes'),
                Path('/sys/fs/cgroup/memory/memory.memsw.usage_in_bytes'),
                Path('/sys/fs/cgroup/memory/memory.memsw.limit_in_bytes'), True)]
    for curr, limit, swap_curr, swap_limit, combined in layouts:
        try:
            used, cap = _cg_int(curr), _cg_int(limit)
        except (OSError, ValueError):
            continue
        if used is None or cap is None or cap <= 0 or cap >= big:
            continue
        ram_pct = round(used * 100 / cap, 2)
        out = {'used_mib': round(used/1048576), 'limit_mib': round(cap/1048576),
               'used_pct': ram_pct, 'ram_used_pct': ram_pct}
        if COUNT_SWAP and swap_devices():
            try:
                s_used, s_cap = _cg_int(swap_curr), _cg_int(swap_limit)
            except (OSError, ValueError):
                s_used = s_cap = None
            if s_used is None or s_cap is None or s_cap >= big:
                out['used_pct'] = None
            elif combined:  # cgroup v1 memsw counts RAM + swap together
                out['used_pct'] = round(s_used * 100 / s_cap, 2) if s_cap > 0 else ram_pct
                out['swap_limit_mib'] = round(max(s_cap - cap, 0) / 1048576)
            else:           # cgroup v2 swap.* counts swap only
                out['used_pct'] = round((used + s_used) * 100 / (cap + s_cap), 2)
                out['swap_limit_mib'] = round(s_cap / 1048576)
        return out
    return None
''', label='container_mem RAM + swap')

# ---- start guard ------------------------------------------------------------
sup = replace(sup, '''        if mem['available_mib'] < START_MIN:
            reason = (f"Only {mem['available_mib']} MiB host RAM available; "
                      f"requires >= {START_MIN} MiB to launch at {CONTEXT:,} context")
''', '''        if mem['usable_mib'] < START_MIN:
            reason = (f"Only {mem['usable_mib']} MiB host RAM{SWAP_LABEL} available "
                      f"({mem['available_mib']} MiB RAM, {mem['swap_usable_mib']} MiB swap); "
                      f"requires >= {START_MIN} MiB to launch at {CONTEXT:,} context")
''', label='Start guard')
sup = replace(sup, '''        if mem['available_mib'] < START_MIN:
            raise RuntimeError('RAM headroom fell below startup threshold during preflight')
''', '''        if mem['usable_mib'] < START_MIN:
            raise RuntimeError('RAM' + SWAP_LABEL + ' headroom fell below startup threshold during preflight')
''', label='Preflight guard')

# ---- emergency watchdog -------------------------------------------------------
sup = replace(sup, '''                if mem['used_pct'] >= CRITICAL_PCT:
                    reason = f"host RAM usage {mem['used_pct']}% >= {CRITICAL_PCT}%"
                elif mem['available_mib'] < CRITICAL_AVAIL:
                    reason = f"available host RAM {mem['available_mib']} MiB < {CRITICAL_AVAIL} MiB"
                elif cg and cg['used_pct'] >= 94:
                    reason = f"Bonsai container cgroup {cg['used_pct']}% of limit"
''', '''                if mem['usable_used_pct'] >= CRITICAL_PCT:
                    reason = f"host RAM{SWAP_LABEL} usage {mem['usable_used_pct']}% >= {CRITICAL_PCT}%"
                elif mem['usable_mib'] < CRITICAL_AVAIL:
                    reason = f"available host RAM{SWAP_LABEL} {mem['usable_mib']} MiB < {CRITICAL_AVAIL} MiB"
                elif cg and cg['used_pct'] is not None and cg['used_pct'] >= 94:
                    reason = f"Bonsai container cgroup {cg['used_pct']}% of limit{SWAP_LABEL}"
''', label='Emergency watchdog')

# ---- chat pre-check and manual start ------------------------------------------
sup = replace(sup, '''        if host_mem()['available_mib'] < START_MIN:
            self.json_out(503,{'error':'Insufficient host RAM for Bonsai 4B at 64K context',
''', '''        if host_mem()['usable_mib'] < START_MIN:
            self.json_out(503,{'error':'Insufficient host RAM'+SWAP_LABEL+' for Bonsai 4B at 64K context',
''', label='Chat pre-check')
sup = replace(sup, "'available_mib':host_mem()['available_mib']});return",
              "'available_mib':host_mem()['available_mib'],'usable_mib':host_mem()['usable_mib']});return",
              label='Manual start response')

# ---- version + startup log ------------------------------------------------------
auth = replace(auth, "APP_VERSION = '7.2.1-prism-thinking-http-hotfix'", f"APP_VERSION = '{VERSION}'",
               label='App version')
auth = replace(auth,
    "    core.log('BONSAI V7.2.1 PRISM THINKING HTTP STARTED: '+APP_VERSION+'; browser uses PIN')\n",
    "    core.log('BONSAI V7.2.2 SWAP-AWARE GUARD STARTED: '+APP_VERSION+'; browser uses PIN')\n"
    "    _m=core.host_mem()\n"
    "    core.log(('Memory guard counts RAM + swap (zram at '+str(int(core.ZRAM_CREDIT*100))+'%)' if core.COUNT_SWAP else 'Memory guard counts RAM only')\n"
    "             +f\": {_m['usable_mib']} MiB usable now ({_m['available_mib']} MiB RAM, {_m['swap_usable_mib']} MiB swap); start needs {core.START_MIN} MiB\")\n",
    label='Startup log')

# Syntax verification before writing any file: old image content stays intact on failure.
for filename, body in [(supfile, sup), (authfile, auth)]:
    ast.parse(body, filename=str(filename))
supfile.write_text(sup)
authfile.write_text(auth)
print('BONSAI V7.2.2 PATCH OK: start guard, chat pre-check, watchdog and cgroup check count RAM + swap')
