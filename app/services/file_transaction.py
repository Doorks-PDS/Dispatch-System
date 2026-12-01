"""Atomic writes and reentrant per-file transactions for JSON stores."""
import fcntl
import os
import tempfile
import threading
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

_TRANSACTION_LOCKS: dict[str, threading.RLock] = {}
_TRANSACTION_REGISTRY_LOCK = threading.Lock()
_TRANSACTION_STATE = threading.local()


@contextmanager
def file_transaction(path: Path):
    """Serialize a file read/modify/write across threads/workers.

    The same path can be used by more than one store instance. Nested store
    calls reuse this thread's flock; opening a second flock would self-block.
    """
    key = str(Path(path).resolve())
    with _TRANSACTION_REGISTRY_LOCK:
        lock = _TRANSACTION_LOCKS.setdefault(key, threading.RLock())
    with lock:
        held = getattr(_TRANSACTION_STATE, 'held', None)
        if held is None:
            held = _TRANSACTION_STATE.held = set()
        if key in held:
            yield
            return
        lock_path = Path(key).with_name(Path(key).name + '.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a+b') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.add(key)
            try:
                yield
            finally:
                held.remove(key)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def transactional(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with file_transaction(self.path):
            return method(self, *args, **kwargs)
    return wrapped


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except Exception:
            pass
