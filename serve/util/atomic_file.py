"""Replace a file atomically through a sibling temporary file, without Windows mkstemp spin.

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
               like: os.stat_result | None = None) -> None:
    """Replace `path` whole: a reader sees the old bytes or the new, and a failed write leaves the old. Only the file's owner
    can read it from its creation on, unless `like` names the owner and mode it gets before it takes its name.
    `sync`: the bytes are on the disk first, which a file written on every request can do without."""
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
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
