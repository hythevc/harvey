"""One heartbeat at a time for this checkout.

Two heartbeats on the same data/harvey.db would each send the same approved
email, so the heartbeat holds an exclusive lock on data/harvey.lock while it
runs. The operating system releases the lock when the process ends, however
it ends, so a crash leaves no lock behind. The dashboard tests the lock to
tell whether a heartbeat runs, wherever it was started. It never signals a
process to find out: on Windows, os.kill() ends the process.
"""

import os
import sys

from harvey.paths import PROJECT_ROOT

LOCK_FILE = PROJECT_ROOT / "data" / "harvey.lock"
# The dashboard creates this file to ask the running heartbeat to stop. A file
# works on every platform, and also reaches a heartbeat started in a terminal
# or in a container that shares the data folder.
STOP_FILE = PROJECT_ROOT / "data" / "harvey.stop"

# On Windows another process cannot read locked bytes, so the lock covers one
# byte after the PID and the PID stays readable.
_LOCK_BYTE = 64


def _try_lock(handle) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(_LOCK_BYTE)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(handle):
    # Windows may release the lock of a closed file some time later, so it
    # is released before the file is closed.
    if sys.platform == "win32":
        import msvcrt
        handle.seek(_LOCK_BYTE)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire():
    """Take the lock and write this process's PID into the lock file.

    Returns the open lock file, which holds the lock until release() or the
    end of the process, or None when another heartbeat holds the lock."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Append mode, so opening the file does not empty it while another
    # heartbeat holds it.
    handle = open(LOCK_FILE, "a+b", buffering=0)
    if not _try_lock(handle):
        handle.close()
        return None
    handle.truncate(0)
    handle.write(str(os.getpid()).encode("ascii"))
    return handle


def release(handle):
    _unlock(handle)
    handle.close()


def holder() -> int | None:
    """None when no heartbeat holds the lock. Otherwise the PID the heartbeat
    wrote into the lock file, or 0 before it has written it."""
    try:
        handle = open(LOCK_FILE, "rb", buffering=0)
    except FileNotFoundError:
        return None
    with handle:
        if _try_lock(handle):
            _unlock(handle)
            return None
        handle.seek(0)
        text = handle.read(_LOCK_BYTE).decode("ascii", "replace").strip()
    return int(text) if text.isdigit() else 0
