"""Advisory file locks that work on POSIX and native Windows."""

from __future__ import annotations

import os

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    try:
        import msvcrt
    except ImportError:  # pragma: no cover
        msvcrt = None
else:
    msvcrt = None

LOCK_EX = 1
LOCK_SH = 2
LOCK_NB = 4
LOCK_UN = 8


def flock(fd: int, operation: int) -> None:
    """Exclusive or shared lock. Raises OSError when a non-blocking lock is busy."""
    if fcntl is not None:
        flags = 0
        if operation & LOCK_UN:
            flags |= fcntl.LOCK_UN
        elif operation & LOCK_SH:
            flags |= fcntl.LOCK_SH
        else:
            flags |= fcntl.LOCK_EX
        if operation & LOCK_NB:
            flags |= fcntl.LOCK_NB
        fcntl.flock(fd, flags)
        return
    if msvcrt is None:
        raise OSError("no file-lock primitive is available")
    if os.fstat(fd).st_size == 0:
        os.write(fd, b"\0")
    os.lseek(fd, 0, os.SEEK_SET)
    if operation & LOCK_UN:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    mode = msvcrt.LK_NBLCK if operation & LOCK_NB else msvcrt.LK_LOCK
    msvcrt.locking(fd, mode, 1)
