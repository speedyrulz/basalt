"""A lock file one process holds at a time: it is free again when the file is closed or the process ends."""
from __future__ import annotations

import contextlib
import errno
import os
from pathlib import Path


def locked(path: Path, mode="ab"):
    """The file, open, and locked until it is closed or this process ends. BlockingIOError while it is held elsewhere."""
    f = open(path, mode)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        f.close()
        raise BlockingIOError(errno.EAGAIN, "locked by another process", str(path)) from e
    return f


def claim(path: Path):
    """locked(), for a lock file that release() removes: a file removed between its opening and its lock is not the one
    the next process opens, so it is opened again."""
    while True:
        if path.is_symlink():
            os.unlink(path)
        f = locked(path)
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(os.fstat(f.fileno()), os.stat(path)):
                return f
        f.close()


def release(f) -> None:
    """Remove and unlock a claim()ed file. Windows removes no open file, and keeps one another process opened meanwhile."""
    if os.name == "nt":
        f.close()
    with contextlib.suppress(OSError):
        os.unlink(f.name)
    f.close()
