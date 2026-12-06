#!/usr/bin/env python3
"""Bonsai v7.2.3 -> v7.2.4: the KV cache grows as it is used, up to 65,536 tokens.

llama.cpp zero-fills the whole 64K KV cache up front, which claimed ~1.1 GiB of
RAM before the first token and pushed it into swap on the AI Board. v7.2.4 starts
llama-server with LD_PRELOAD=/opt/lazykv/liblazykv.so (lazy_kv_clear.c), which
turns that zero-fill into madvise(MADV_DONTNEED): same zeros, but RAM is only used
for the cells a conversation actually fills. BONSAI_LAZY_KV=false turns it off.

Fails the Docker build if an expected source anchor is missing.
"""
from __future__ import annotations
import ast
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
VERSION = '7.2.4-lazy-kv'


def replace(source, old, new, *, label, count=1):
    seen = source.count(old)
    if seen != count:
        raise ValueError(f'{label}: expected {count} exact occurrence(s), got {seen}. Stopping upgrade before modifying source.')
    return source.replace(old, new, count)


supfile = ROOT / 'supervisor.py'
authfile = ROOT / 'authchat.py'
sup = supfile.read_text()
auth = authfile.read_text()
if 'BONSAI_LAZY_KV' in sup or VERSION in auth:
    raise ValueError('Patch appears already applied; build from the v7.2.3-model-in-ram image')
if "APP_VERSION = '7.2.3-model-in-ram'" not in auth:
    raise ValueError('Base image is not Bonsai v7.2.3-model-in-ram')

sup = replace(sup, "MLOCK = os.environ.get('BONSAI_MLOCK', 'true').lower() == 'true'\n",
    "MLOCK = os.environ.get('BONSAI_MLOCK', 'true').lower() == 'true'\n"
    "LAZY_KV_LIB = Path('/opt/lazykv/liblazykv.so')\n"
    "LAZY_KV = os.environ.get('BONSAI_LAZY_KV', 'true').lower() == 'true' and LAZY_KV_LIB.is_file()\n",
    label='Lazy KV settings')

sup = replace(sup, """    env['LD_LIBRARY_PATH'] = ':'.join(libs + [env.get('LD_LIBRARY_PATH','')])
    return env
""", """    env['LD_LIBRARY_PATH'] = ':'.join(libs + [env.get('LD_LIBRARY_PATH','')])
    if LAZY_KV:  # KV cache takes RAM only as it fills (lazy_kv_clear.c)
        env['LD_PRELOAD'] = ':'.join(p for p in (str(LAZY_KV_LIB), env.get('LD_PRELOAD', '')) if p)
    return env
""", label='LD_PRELOAD for llama-server')

sup = replace(sup, "'kv_cache': 'q4_0', ", "'kv_cache': 'q4_0', 'kv_grows_with_use': LAZY_KV, ", label='Status field')

sup = replace(sup, "        log('MODEL STARTED pid='+str(proc.pid)+' (requested 64K context, Q4 KV, 2-token MTP)')\n",
    "        log('MODEL STARTED pid='+str(proc.pid)+' (requested 64K context, Q4 KV, 2-token MTP'\n"
    "            +(', KV cache grows with use)' if LAZY_KV else ', KV cache reserved up front)'))\n",
    label='Model start log')

auth = replace(auth, "APP_VERSION = '7.2.3-model-in-ram'", f"APP_VERSION = '{VERSION}'", label='App version')
auth = replace(auth, "    core.log('BONSAI V7.2.3 STARTED: '+APP_VERSION+'; browser uses PIN')\n",
    "    core.log('BONSAI V7.2.4 STARTED: '+APP_VERSION+'; browser uses PIN')\n"
    "    core.log('KV cache: '+('grows with use, up to '+f'{core.CONTEXT:,}'+' tokens' if core.LAZY_KV\n"
    "             else 'full '+f'{core.CONTEXT:,}'+' tokens reserved up front'))\n",
    label='Startup log')

for filename, body in [(supfile, sup), (authfile, auth)]:
    ast.parse(body, filename=str(filename))
supfile.write_text(sup)
authfile.write_text(auth)
print('BONSAI V7.2.4 PATCH OK: KV cache grows with use (LD_PRELOAD liblazykv.so)')
