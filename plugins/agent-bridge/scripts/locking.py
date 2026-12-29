"""Cross-platform locks shared by CLI processes and the local installer."""

import contextlib
import errno
import os
import re
import secrets
from typing import NamedTuple

from store import db_path


class Runner(NamedTuple):
    name: str
    inherit: tuple


@contextlib.contextmanager
def runner(root):
    """Hold a lock for one running job, so that others can tell a dead worker from a slow one.

    On POSIX the CLI process inherits the lock. An orphan that may still edit files counts as running.
    """
    folder = db_path(root).parent / "runners"
    folder.mkdir(mode=0o700, exist_ok=True)
    name = secrets.token_hex(12)
    path = folder / (name + ".lock")
    try:
        with file_lock(path) as lock:
            yield Runner(name, (lock.fileno(),) if os.name == "posix" else ())
    finally:
        remove(path)


def abandoned(root, name):
    """True once no process holds the lock. Never guess from elapsed time, a computer may have slept."""
    path = db_path(root).parent / "runners" / (name + ".lock")
    if not re.fullmatch(r"[0-9a-f]{24}", name):
        return False
    try:
        if path.exists():
            with file_lock(path) as lock:
                if not lock:
                    return False
            remove(path)
    except OSError:
        return False
    return True


def remove(path):
    # Windows refuses to delete a file that another process is probing. The next cleanup removes it.
    with contextlib.suppress(OSError):
        path.unlink()


def sweep(root):
    """Remove lock files of crashed workers."""
    for path in (db_path(root).parent / "runners").glob("*.lock"):
        abandoned(root, path.stem)


def exclusive(root, agent):
    """One receiver per project and app. Never hold a SQLite transaction across an app call."""
    return file_lock(db_path(root).parent / (agent + ".lock"))


@contextlib.contextmanager
def file_lock(path):
    """Yield the locked file, or False if it is taken. The OS releases it on process exit."""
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
                yield lock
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
                yield lock
