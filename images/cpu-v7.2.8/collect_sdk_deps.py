"""Copy vendor runtime dependencies after link inspection; never load a graph."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


directory = Path(sys.argv[1]).resolve()
# The final image is Ubuntu 24.04 too. Keep its loader and core C/C++ runtime.
system = re.compile(r'^(?:ld-linux|libc\.|libm\.|libdl\.|libpthread\.|librt\.|libstdc\+\+\.|libgcc_s\.|libgomp\.)')
environment = {**os.environ, 'LD_LIBRARY_PATH': str(directory)}
pending = list(directory.glob('*.so*'))
seen = set()
while pending:
    library = pending.pop()
    if library.name in seen:
        continue
    seen.add(library.name)
    result = subprocess.run(['ldd', str(library)], env=environment, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
    if 'not found' in result.stdout:
        raise SystemExit('Missing SDK library dependency for ' + library.name + ':\n' + result.stdout)
    for line in result.stdout.splitlines():
        match = re.match(r'\s*(\S+) => (/\S+) \(', line)
        if not match:
            continue
        name, source = match.groups()
        if system.match(name):
            continue
        target = directory / name
        if not target.exists():
            shutil.copyfile(source, target)
            pending.append(target)
print('Vendor shared-library dependencies collected without inference')
