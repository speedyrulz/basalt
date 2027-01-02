"""Replace a file atomically through a sibling temporary file, without Windows mkstemp spin, and lock a file between processes.

Python's `tempfile.mkstemp` retries `PermissionError` up to `TMP_MAX` (2^31 - 1 on Windows)
whenever `os.access(dir, os.W_OK)` returns True, assuming a same-named directory collided.
On Windows `os.access(..., W_OK)` only checks the DOS read-only attribute and ignores NTFS
deny ACLs, Controlled Folder Access, and sandbox write restrictions — turning a single denied
write (such as saving `totals.json` under `status_lock` before `[DONE]`) into an effective hang.
"""
from __future__ import annotations

import errno
import os
import secrets
import stat

_FLAGS = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
_MAX_ATTEMPTS = 16


def create_temp_file(
    directory: str | os.PathLike[str],
    *,
    prefix: str = "tmp",
    suffix: str = ".tmp",
) -> tuple[int, str]:
    """Create and open an exclusive temporary file in `directory`, failing fast on `PermissionError`."""
    base = os.path.abspath(os.fspath(directory))
    pid = os.getpid()
    for _ in range(_MAX_ATTEMPTS):
        tmp = os.path.join(base, f"{prefix}{pid}-{secrets.token_hex(6)}{suffix}")
        try:
            fd = os.open(tmp, _FLAGS, 0o600)
        except FileExistsError:
            continue
        return fd, tmp
    raise FileExistsError(errno.EEXIST, "No usable temporary file name found", base)


def write_file(path: str | os.PathLike[str], data: bytes, *, prefix: str, sync: bool = True,
               like: os.stat_result | None = None, owner: int | None = None) -> bool:
    """Replace `path` whole: a reader sees the old bytes or the new, and a failed write leaves the old. Only the file's owner
    can read it from its creation on, unless `like` names the owner and mode it gets before it takes its name. `owner`: the
    user who owns it, when that may not be the running one.
    `sync`: the bytes are on the disk first and the new name after, which a file written on every request can do without.
    False when the folder could not be synced: the file is the new one, but a power loss can still bring the old one back."""
    fd, tmp = create_temp_file(os.path.dirname(os.path.abspath(path)), prefix=prefix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            if sync:
                f.flush()
                os.fsync(f.fileno())
        if like is not None:
            now = os.stat(tmp)
            if (now.st_uid, now.st_gid) != (like.st_uid, like.st_gid):
                os.chown(tmp, like.st_uid, like.st_gid)
            os.chmod(tmp, stat.S_IMODE(like.st_mode))
        if owner is not None and os.stat(tmp).st_uid != owner:
            os.chown(tmp, owner, -1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return not sync or _sync_folder(os.path.dirname(tmp))


def _sync_folder(folder: str) -> bool:
    """Put a rename in `folder` on the disk. Windows can't sync a folder."""
    if os.name == "nt":
        return True
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def locked(path: str | os.PathLike[str], mode="ab"):
    """The file, open, and locked until it is closed or this process ends. OSError while another process holds it."""
    f = open(path, mode)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise
    return f
