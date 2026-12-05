#!/usr/bin/env python3
"""Bonsai v7.2.2 -> v7.2.3: keep the model in RAM, report where it lives, stop NPU stalls.

1. The model weights are locked in RAM (BONSAI_MLOCK, default true): llama-server gets
   --load-mode mmap+mlock (the PrismML build's option; older builds use --mlock, picked
   from --help before each launch). The 1.27 GB of weights can then never be swapped out
   or evicted and re-read from flash. Needs the memlock ulimit raised (compose: -1).
2. /status gains model_memory (RAM, locked, swap of the llama-server process), and the
   log shows "MODEL MEMORY: ..." after loading and whenever its swap use changes.
3. Optional NPU (BONSAI_REQUIRE_NPU=false): retrieval times out after BONSAI_NPU_TIMEOUT
   seconds (default 8) and is skipped for BONSAI_NPU_RETRY_SECONDS (default 300) after a
   failure, so a broken NPU no longer adds 60 s to every chat. Required mode is unchanged.

Fails the Docker build if an expected source anchor is missing.
"""
from __future__ import annotations
import ast
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
VERSION = '7.2.3-model-in-ram'


def replace(source, old, new, *, label, count=1):
    seen = source.count(old)
    if seen != count:
        raise ValueError(f'{label}: expected {count} exact occurrence(s), got {seen}. Stopping upgrade before modifying source.')
    return source.replace(old, new, count)


supfile = ROOT / 'supervisor.py'
authfile = ROOT / 'authchat.py'
sup = supfile.read_text()
auth = authfile.read_text()
if 'BONSAI_MLOCK' in sup or VERSION in auth:
    raise ValueError('Patch appears already applied; build from the v7.2.2-swap-aware image')
if "APP_VERSION = '7.2.2-swap-aware-guard'" not in auth:
    raise ValueError('Base image is not Bonsai v7.2.2-swap-aware')

# ---- settings -------------------------------------------------------------------
sup = replace(sup, "NPU_KEY = os.environ.get('BONSAI_NPU_TOKEN',API_KEY)\n",
    "NPU_KEY = os.environ.get('BONSAI_NPU_TOKEN',API_KEY)\n"
    "MLOCK = os.environ.get('BONSAI_MLOCK', 'true').lower() == 'true'\n"
    "NPU_TIMEOUT = max(int(os.environ.get('BONSAI_NPU_TIMEOUT', '60' if NPU_REQUIRED else '8')), 1)\n"
    "NPU_RETRY_SECONDS = max(int(os.environ.get('BONSAI_NPU_RETRY_SECONDS', '0' if NPU_REQUIRED else '300')), 0)\n",
    label='Settings')

# ---- 1. lock the weights in RAM ------------------------------------------------------
sup = replace(sup, """                '--presence-penalty','1.0','--repeat-penalty','1.0','--repeat-last-n','64'])
    return cmd
""", """                '--presence-penalty','1.0','--repeat-penalty','1.0','--repeat-last-n','64'])
    if MLOCK:  # keep the model weights resident: never swapped or evicted
        cmd.extend(STATE.get('mlock_args', ['--load-mode', 'mmap+mlock']))
    return cmd
""", label='Lock option')
sup = replace(sup, "        output = help_result.stdout + help_result.stderr\n",
    "        output = help_result.stdout + help_result.stderr\n"
    "        STATE['mlock_args'] = (['--load-mode', 'mmap+mlock'] if '--load-mode' in output\n"
    "                               else ['--mlock'] if '--mlock' in output else [])\n"
    "        if MLOCK and not STATE['mlock_args']:\n"
    "            log('WARNING: llama-server has no --load-mode or --mlock option; model weights are NOT locked')\n",
    label='Pick lock option from --help')

# ---- 2. model memory reporting ----------------------------------------------------------
sup = replace(sup, "def snapshot(force=False):\n", '''def model_mem():
    """RAM / locked / swap use of the running llama-server, from /proc/<pid>/status."""
    with LOCK:
        p = STATE['proc']
    if p is None or p.poll() is not None:
        return None
    values = {}
    try:
        for line in Path('/proc/%d/status' % p.pid).read_text().splitlines():
            key, _, val = line.partition(':')
            if key in ('VmRSS', 'VmLck', 'VmSwap', 'RssAnon', 'RssFile'):
                values[key] = round(int(val.split()[0]) / 1024)
    except (OSError, ValueError, IndexError):
        return None
    return {'ram_mib': values.get('VmRSS', 0), 'locked_mib': values.get('VmLck', 0),
            'swap_mib': values.get('VmSwap', 0), 'weights_in_ram_mib': values.get('RssFile', 0),
            'kv_and_buffers_in_ram_mib': values.get('RssAnon', 0), 'mlock': MLOCK}


def log_model_mem(force=False):
    mm = model_mem()
    if not mm:
        return
    last = STATE.get('mm_swap')
    if force or last is None or abs(mm['swap_mib'] - last) >= 64:
        note = ''
        if MLOCK and mm['locked_mib'] == 0:
            note = ' -- mlock FAILED: raise the memlock ulimit (compose: ulimits memlock -1)'
        log(f"MODEL MEMORY: {mm['ram_mib']} MiB in RAM ({mm['locked_mib']} MiB locked weights), "
            f"{mm['swap_mib']} MiB in swap{note}")
        STATE['mm_swap'] = mm['swap_mib']


def npu_skipping():
    return not NPU_REQUIRED and time.monotonic() < STATE.get('npu_skip_until', 0.0)


def npu_failed():
    if not NPU_REQUIRED and NPU_RETRY_SECONDS:
        STATE['npu_skip_until'] = time.monotonic() + NPU_RETRY_SECONDS


def snapshot(force=False):
''', label='Model memory helpers')
sup = replace(sup, "'container_memory': container_mem(),",
              "'container_memory': container_mem(), 'model_memory': model_mem(),",
              label='Status model_memory')
sup = replace(sup, "            STATE['proc'] = proc; STATE['started_at'] = time.monotonic()\n",
              "            STATE['proc'] = proc; STATE['started_at'] = time.monotonic()\n"
              "            STATE['mm_swap'] = None; STATE['mm_at'] = 0.0\n",
              label='Reset model memory log on start')
sup = replace(sup, """            if p is not None and p.poll() is None:
                cg = container_mem()
""", """            if p is not None and p.poll() is None:
                if time.monotonic() - STATE.get('mm_at', 0.0) >= 30 and is_ready():
                    log_model_mem()
                    STATE['mm_at'] = time.monotonic()
                cg = container_mem()
""", label='Watchdog model memory log')

# ---- 3. optional NPU: short timeout + skip after failure ----------------------------------
sup = replace(sup, """        try:
            retrieval=npu_request('/retrieve', {'query':question,'k':3}, timeout=60)
""", """        try:
            if npu_skipping():
                raise RuntimeError('skipped for %d s after the last NPU failure'
                                   % round(STATE['npu_skip_until'] - time.monotonic()))
            retrieval=npu_request('/retrieve', {'query':question,'k':3}, timeout=NPU_TIMEOUT)
""", label='Chat NPU timeout')
sup = replace(sup, "            log('NPU unavailable; explicit optional mode allows CPU only: '+str(exc))\n",
              "            if not npu_skipping():\n"
              "                npu_failed()\n"
              "            log('NPU unavailable; explicit optional mode allows CPU only: '+str(exc))\n",
              label='Chat NPU failure')
sup = replace(sup, "                        npu_request('/remember',{'question':question,'answer':answer},timeout=3)\n",
              "                        if not npu_skipping():\n"
              "                            npu_request('/remember',{'question':question,'answer':answer},timeout=3)\n",
              label='Skip NPU remember while skipping')
sup = replace(sup, """                    with LOCK: STATE['npu_used_calls']+=1
                    self.json_out(200, {'real_npu':True""", """                    with LOCK: STATE['npu_used_calls']+=1; STATE['npu_skip_until']=0.0
                    self.json_out(200, {'real_npu':True""", label='NPU test success clears skip')

# ---- version + startup log ------------------------------------------------------------------
auth = replace(auth, "APP_VERSION = '7.2.2-swap-aware-guard'", f"APP_VERSION = '{VERSION}'", label='App version')
auth = replace(auth,
    "    core.log('BONSAI V7.2.2 SWAP-AWARE GUARD STARTED: '+APP_VERSION+'; browser uses PIN')\n",
    "    core.log('BONSAI V7.2.3 STARTED: '+APP_VERSION+'; browser uses PIN')\n"
    "    core.log('Model weights '+('locked in RAM (mlock)' if core.MLOCK else 'not locked (BONSAI_MLOCK=false)')\n"
    "             +'; NPU '+('required' if core.NPU_REQUIRED else\n"
    "                       f'optional: {core.NPU_TIMEOUT} s timeout, skipped {core.NPU_RETRY_SECONDS} s after a failure'))\n",
    label='Startup log')

for filename, body in [(supfile, sup), (authfile, auth)]:
    ast.parse(body, filename=str(filename))
supfile.write_text(sup)
authfile.write_text(auth)
print('BONSAI V7.2.3 PATCH OK: model weights locked in RAM (--load-mode mmap+mlock), model memory reporting, NPU timeout + skip')
