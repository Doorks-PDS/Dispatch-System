"""Real SQLite startup, lock and process regressions for the private PDF index."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.services import pds_technical_library as lib

# Reuse the existing real-PDF/HTTP fixture by its exact sibling file, without
# assuming that this project's tests directory is an importable Python package.
_spec = importlib.util.spec_from_file_location(
    "pds605_pdf_fixture", Path(__file__).with_name("test_pds_technical_library_602.py"))
_fixtures = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixtures)
setup = _fixtures.setup
pdf = _fixtures.pdf
upload = _fixtures.upload
request_for = _fixtures.request_for
ROOT = Path(__file__).resolve().parents[1]


def request_at(data):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(data_dir=str(data), pds_technical_seed=str(data / "absent-seed.zip"))),
        state=SimpleNamespace(auth_user={"id": "test", "name": "Test Staff"}, auth_role="office_admin"),
        session={"active_platform": "pds"})


def initialize(request):
    conn = lib._connection(request, True)
    conn.commit()
    conn.close()
    return Path(request.app.state.data_dir) / "pds_technical_library/library.sqlite3"


def test_writer_opens_under_existing_read_snapshot_without_mode_conversion(tmp_path, monkeypatch):
    """Old WAL conversion raises real SQLITE_BUSY here; no error is mocked."""
    req = request_at(tmp_path)
    path = initialize(req)
    actual_connect = sqlite3.connect
    reader = actual_connect(path)
    assert reader.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    reader.execute("INSERT INTO audit(at,actor,action,link_id,details) VALUES('before','staff','retained','','{}')")
    reader.commit()
    before = path.read_bytes()
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM audit").fetchall()

    class ShortWait(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            # Shorten only the test's real SQLite busy wait, not the locking
            # behavior. The production connection retains its 20-second bound.
            if sql.lower().startswith("pragma busy_timeout="):
                sql = "PRAGMA busy_timeout=100"
            return super().execute(sql, *args, **kwargs)

    def connect(*args, **kwargs):
        return actual_connect(*args, **{**kwargs, "factory": ShortWait})

    monkeypatch.setattr(lib.sqlite3, "connect", connect)
    writer = None
    try:
        writer = lib._connection(req, True)
        assert writer.in_transaction
        assert writer.execute("SELECT action FROM audit").fetchone()[0] == "retained"
    finally:
        if writer is not None:
            writer.rollback()
            writer.close()
        reader.rollback()
        reader.close()
    assert path.read_bytes() == before
    check = actual_connect(path)
    try:
        assert check.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        check.close()


def test_reader_never_observes_a_partially_initialized_new_index(tmp_path, monkeypatch):
    req = request_at(tmp_path)
    first_table = threading.Event()
    finish = threading.Event()
    actual_connect = sqlite3.connect

    class PausedCreation(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            cursor = super().execute(sql, *args, **kwargs)
            if sql.startswith(("CREATE TABLE documents", "CREATE TABLE IF NOT EXISTS documents")) and not first_table.is_set():
                first_table.set()
                assert finish.wait(10), "test did not release the first schema creator"
            return cursor

    def connect(*args, **kwargs):
        return actual_connect(*args, **{**kwargs, "factory": PausedCreation})

    def first_write():
        conn = lib._connection(req, True)
        try:
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(lib.sqlite3, "connect", connect)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first_write)
        try:
            assert first_table.wait(10)
            result = lib.listing(req)
            assert result["total"] == 0
            assert not (tmp_path / "pds_technical_library/library.sqlite3").exists()
        finally:
            finish.set()
        future.result(timeout=10)
    assert lib.listing(req)["total"] == 0
    assert not list((tmp_path / "pds_technical_library").glob(".index-init-*"))


@pytest.mark.parametrize("kind", ["corrupt", "unrelated", "partial"])
@pytest.mark.parametrize("write", [False, True])
def test_bad_existing_index_is_preserved_and_failed_connection_is_closed(setup, monkeypatch, kind, write):
    root = setup.data / "pds_technical_library"
    root.mkdir()
    path = root / "library.sqlite3"
    actual_connect = sqlite3.connect
    if kind == "corrupt":
        path.write_bytes(b"existing corrupt evidence must not be replaced")
    else:
        conn = actual_connect(path)
        if kind == "partial":
            conn.execute("CREATE TABLE documents(id TEXT PRIMARY KEY,metadata TEXT NOT NULL,pages TEXT NOT NULL)")
        else:
            conn.execute("CREATE TABLE unrelated(value TEXT)")
            conn.execute("INSERT INTO unrelated VALUES('preserve this record')")
        conn.commit()
        conn.close()
    before = path.read_bytes()
    connections = []

    class ObservedConnection(sqlite3.Connection):
        closed_in_owner_thread = False

        def close(self):
            super().close()
            self.closed_in_owner_thread = True

    def connect(*args, **kwargs):
        conn = actual_connect(*args, **{**kwargs, "factory": ObservedConnection})
        connections.append(conn)
        return conn

    monkeypatch.setattr(lib.sqlite3, "connect", connect)
    response = upload(setup, pdf("Must not overwrite existing index")) if write else setup.client.get(lib.API + "/documents")
    assert response.status_code == 503, response.text
    assert path.read_bytes() == before
    assert connections
    for conn in connections:
        # The HTTP worker owns this SQLite handle; check the completed native
        # close there, not a cross-thread SQL operation in the test client.
        assert conn.closed_in_owner_thread
    assert not list(root.glob(".index-init-*"))
    assert not (root / "blobs").exists()


def test_missing_index_read_has_no_filesystem_side_effects_and_existing_reads_are_readonly(tmp_path):
    root = tmp_path / "not-yet-created"
    req = request_at(root)
    assert lib.listing(req)["total"] == 0
    assert not root.exists()
    path = initialize(req)
    before = path.read_bytes()
    conn = lib._connection(req)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE should_not_exist(value TEXT)")
    finally:
        conn.close()
    assert path.read_bytes() == before


@pytest.mark.parametrize("corrupt_winner", [False, True])
def test_losing_initializer_keeps_the_existing_winner_and_cleans_its_candidate(tmp_path, monkeypatch, corrupt_winner):
    winner = initialize(request_at(tmp_path / "winner"))
    if corrupt_winner:
        winner.write_bytes(b"concurrent winner's corrupt file must be preserved")
    else:
        conn = sqlite3.connect(winner)
        conn.execute("INSERT INTO audit(at,actor,action,link_id,details) VALUES('before','staff','winner','','{}')")
        conn.commit()
        conn.close()
    before = winner.read_bytes()
    req = request_at(tmp_path / "target")
    target = Path(req.app.state.data_dir) / "pds_technical_library/library.sqlite3"
    actual_link = lib.os.link
    published = []

    def competing_link(source, destination):
        # A real atomic competing publication happens just before this attempt.
        actual_link(winner, destination)
        published.append(Path(source))
        return actual_link(source, destination)

    monkeypatch.setattr(lib.os, "link", competing_link)
    if corrupt_winner:
        with pytest.raises(HTTPException) as error:
            lib._connection(req, True)
        assert error.value.status_code == 503
    else:
        conn = lib._connection(req, True)
        try:
            assert conn.execute("SELECT action FROM audit").fetchone()[0] == "winner"
            conn.commit()
        finally:
            conn.close()
    assert published
    assert winner.read_bytes() == target.read_bytes() == before
    assert target.stat().st_ino == winner.stat().st_ino
    assert not list(target.parent.glob(".index-init-*"))


_PROCESS_UPLOAD = r'''
from pathlib import Path
import json,sys,time
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
from app.services import pds_technical_library as lib
root,raw_file,gate,ready=map(Path,sys.argv[2:6])
part_id=sys.argv[6]
request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=str(root),pds_technical_seed=str(root/'no-seed.zip'))),
 state=SimpleNamespace(auth_user={'id':'process','name':'Process test'},auth_role='office_admin'),session={'active_platform':'pds'})
ready.write_text('ready')
deadline=time.monotonic()+15
while not gate.exists():
 if time.monotonic()>deadline:raise RuntimeError('Parent did not release the process start gate')
 time.sleep(.01)
result=lib.upload(request,raw_file.read_bytes(),part_id=part_id,title='Concurrent process PDF',document_type='instruction_sheet',
 applicability='Test-only pending reference, no compatibility claim',models='',filename='process.pdf')
print(json.dumps({'id':result['document']['id'],'link_id':result['link_id'],'reused_document':result['reused_document'],'created_link':result['created_link']}))
'''


@pytest.mark.parametrize("same_part", [False, True])
def test_two_process_first_uploads_keep_one_original_and_exact_link_identity(setup, same_part):
    raw = pdf("Process-shared original")
    original = setup.data.parent / "process-source.pdf"
    original.write_bytes(raw)
    gate = setup.data.parent / "process-start"
    catalog_before = (setup.data / "parts_catalog.json").read_bytes()
    parts = ["part-vdax", "part-vdax" if same_part else "part-genie"]
    processes, ready = [], []
    try:
        for i, part in enumerate(parts):
            signal = setup.data.parent / ("process-ready-" + str(i))
            ready.append(signal)
            processes.append(subprocess.Popen(
                [sys.executable, "-c", _PROCESS_UPLOAD, str(ROOT), str(setup.data), str(original), str(gate), str(signal), part],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        deadline = time.monotonic() + 15
        while not all(path.exists() for path in ready):
            if any(process.poll() is not None for process in processes):
                raise AssertionError("Upload process exited before its start gate")
            assert time.monotonic() < deadline, "Upload processes did not become ready"
            time.sleep(.01)
        gate.write_text("start")
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stderr
            results.append(json.loads(stdout))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
    assert {row["id"] for row in results} == {hashlib.sha256(raw).hexdigest()}
    assert sorted(row["reused_document"] for row in results) == [False, True]
    expected_links = 1 if same_part else 2
    assert len({row["link_id"] for row in results}) == expected_links
    assert sum(row["created_link"] for row in results) == expected_links
    root = setup.data / "pds_technical_library"
    conn = sqlite3.connect(root / "library.sqlite3")
    try:
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == expected_links
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action='link_created'").fetchone()[0] == expected_links
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    blobs = list((root / "blobs").glob("*.pdf"))
    assert len(blobs) == 1 and blobs[0].read_bytes() == raw
    assert (setup.data / "parts_catalog.json").read_bytes() == catalog_before
    assert not list(root.glob(".index-init-*"))
