"""Bounded, process-local scratch reservations on explicitly eligible volumes."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading

# Preserve the existing encoder's filesystem reserve.
DISK_RESERVE = 128 * 1024 * 1024
CLEANUP_HEADROOM = 16 * 1024 * 1024
_lock = threading.Lock()
_reserved = {}


def _identity(path):
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("scratch_not_directory")
    return info.st_dev, info.st_ino


@contextmanager
def scratch_directory(required_bytes, locations=None):
    """Reserve once per device; never create or fall back to an unmounted path.

    Configured roots must already exist and be private to the service user.
    The system temporary directory remains the default when none are configured.
    """
    if type(required_bytes) is not int or required_bytes <= 0:
        raise ValueError("invalid_scratch_estimate")
    if locations is None:
        configured = os.environ.get("BLACKBOX_SCRATCH_DIRS", "")
        locations = configured.split(os.pathsep) if configured else [tempfile.gettempdir()]
        private = bool(configured)
    else:
        private = True
    amount = required_bytes + CLEANUP_HEADROOM
    selected = None
    with _lock:
        for location in locations:
            path = Path(location)
            try:
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or (private and
                        (info.st_uid != os.getuid() or info.st_mode & 0o077)):
                    continue
                device, inode = _identity(path)
                free = shutil.disk_usage(path).free
                if free - DISK_RESERVE - _reserved.get(device, 0) < amount:
                    continue
                folder = Path(tempfile.mkdtemp(prefix="companion-proxy-", dir=path))
                child_identity = _identity(folder)
                if _identity(path) != (device, inode) or child_identity[0] != device:
                    continue
                _reserved[device] = _reserved.get(device, 0) + amount
                selected = (path, (device, inode), folder, child_identity, device)
                break
            except OSError:
                continue
    if selected is None:
        raise ValueError("filesystem_reserve")
    root, root_id, folder, folder_id, device = selected
    try:
        yield folder
    finally:
        try:
            # A detached/replaced volume must never redirect cleanup elsewhere.
            if _identity(root) == root_id and _identity(folder) == folder_id and not folder.is_symlink():
                shutil.rmtree(folder)
        except OSError:
            pass
        finally:
            with _lock:
                _reserved[device] -= amount
                if not _reserved[device]:
                    del _reserved[device]
