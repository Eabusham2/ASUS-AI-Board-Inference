#!/usr/bin/env python3
"""Grant the app access to its mapped NPU node, then drop root permanently."""
import os
from pathlib import Path
import stat


if os.geteuid() == 0:
    device = Path('/dev/synap')
    try:
        info = device.stat()
        if not stat.S_ISCHR(info.st_mode):
            raise OSError('Mapped /dev/synap is not a character device')
        # Keep root ownership so chmod needs no FOWNER capability. The app's
        # primary group receives access before privileges are dropped.
        os.chown(device, 0, 10001)
        os.chmod(device, 0o660)
    except OSError as exc:
        # CPU chat still starts. The tester reports unavailable NPU access.
        print('Native NPU access unavailable: ' + str(exc), flush=True)
    os.setgroups([])
    os.setgid(10001)
    os.setuid(10001)
os.execv('/usr/bin/python3', ['/usr/bin/python3', '/app/authchat.py'])
