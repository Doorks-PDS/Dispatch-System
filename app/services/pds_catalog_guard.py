"""Durable writes and the shared, reentrant PDS catalog mutation lock.

Callers must hold catalog_lock(catalog_path) across the whole read/modify/write,
not only the final replace. flock coordinates workers; RLock coordinates threads.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

_registry_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_held = threading.local()


def durable_directory(path: Path):
    """Create missing directories and persist each new parent entry."""
    path=Path(path)
    missing=[];parent=path
    while not parent.exists():
        missing.append(parent);parent=parent.parent
    path.mkdir(parents=True,exist_ok=True)
    for created in reversed(missing):
        fd=os.open(created.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)


@contextmanager
def catalog_lock(path: Path):
    path = Path(path).resolve()
    key = str(path)
    with _registry_guard:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        held = getattr(_held, 'paths', None)
        if held is None:
            held = _held.paths = set()
        if key in held:
            yield
            return
        durable_directory(path.parent)
        lock_path = path.with_name(path.name + '.catalog.lock')
        with lock_path.open('a+b') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            held.add(key)
            try:
                yield
            finally:
                held.remove(key)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


def atomic_bytes(path: Path, blob: bytes):
    path = Path(path)
    durable_directory(path.parent)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '.', delete=False) as handle:
            temporary = Path(handle.name)
            os.chmod(temporary, 0o600)
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        # Persist the rename as well as the content before acknowledging success.
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_json(path: Path, value):
    atomic_bytes(path, json_bytes(value))
