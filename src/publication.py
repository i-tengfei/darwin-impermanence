"""Publish a stable application path only on a verified, volatile mount."""
import os
import pwd
import subprocess
from pathlib import Path

from inventory import OPEN
from reset import lookup, require


def verify(gate):
    # The module pins PATH to the packaged native helper. It runs unprivileged.
    user = pwd.getpwuid(os.getuid()).pw_name
    subprocess.run(['di-tmpfs', 'gate-ready', gate, user, '1'], check=True)


def update(gate, backing, action):
    """Called under the enrollment lock, exclusive except for readiness checks."""
    verify(gate)
    # The root-owned gate allows traversal, not directory listing. The
    # helper checked its layout and the mount's backing directory is 0000.
    links = os.open(Path(gate) / '.links', OPEN)
    try:
        exists = lookup(links, 'current') is not None
        if exists:
            require(os.readlink('current', dir_fd=links) == backing, '发布入口冲突，拒绝覆盖')
        if action == 'close':
            if exists:
                os.unlink('current', dir_fd=links)
            return
        if action == 'open' and not exists:
            # A symlink is created atomically and cannot overwrite a concurrent entry.
            os.symlink(backing, 'current', dir_fd=links)
        require(os.readlink('current', dir_fd=links) == backing and
                os.path.samefile(Path(gate) / 'live', backing), '发布入口未就绪')
    finally:
        os.close(links)
