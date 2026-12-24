"""Cross-platform locks shared by CLI processes and the local installer."""

import contextlib
import errno
import os

from store import db_path


def exclusive(root, agent):
    """One receiver per project and app. Never hold a SQLite transaction across an app call."""
    return file_lock(db_path(root).parent / (agent + ".lock"))


@contextlib.contextmanager
def file_lock(path):
    """Yield whether the lock was acquired. The OS releases it on process exit."""
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            # Windows can lock a byte beyond EOF. All receivers reserve the same byte.
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                yield False
                return
            try:
                yield True
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
