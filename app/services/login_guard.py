"""Persistent login throttling. Shared SQLite volume required across application workers."""
from contextlib import contextmanager
import hashlib
import sqlite3
import time
from pathlib import Path
from fastapi import HTTPException
from app.services.file_transaction import file_transaction

WINDOW=900
LIMIT=3
ADMIN_UNLOCK=253402300799

@contextmanager
def _db(request):
    base=Path(str(request.app.state.data_dir))
    base.mkdir(parents=True,exist_ok=True)
    path=base/'login_guard.sqlite3'
    db=sqlite3.connect(str(path),timeout=15,isolation_level=None)
    try:
        db.execute('PRAGMA busy_timeout=15000')
        # SQLite can raise SQLITE_BUSY during concurrent first-time WAL upgrades.
        with file_transaction(path):
            if db.execute('PRAGMA journal_mode').fetchone()[0]!='wal':
                db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS login_failures (key TEXT PRIMARY KEY, attempts INTEGER NOT NULL, first_at INTEGER NOT NULL, locked_until INTEGER NOT NULL DEFAULT 0)')
        with db:
            yield db
    finally:
        db.close()

def _keys(request, identity, stage):
    # Do not trust arbitrary X-Forwarded-For; only the proxy-derived client host.
    ip=str(getattr(getattr(request,'client',None),'host','unknown'))
    name=str(identity or '').strip().casefold()
    values=['ip:'+ip, 'account:'+name] if stage=='password' else ['pin-ip:'+ip, 'pin-account:'+name]
    return [hashlib.sha256((stage+'|'+v).encode()).hexdigest() for v in values]

def check(request,identity,stage='password'):
    now=int(time.time())
    with _db(request) as db:
        for key in _keys(request,identity,stage):
            row=db.execute('SELECT locked_until FROM login_failures WHERE key=?',(key,)).fetchone()
            if row and row[0]==ADMIN_UNLOCK:
                raise HTTPException(429, "This sign-in is locked. Ask an office admin to unlock the account.")
            if row and row[0]>now:
                raise HTTPException(status_code=429,detail='Too many login attempts. Try again in 15 minutes or contact the office.',headers={'Retry-After':str(row[0]-now)})

def failure(request,identity,stage='password'):
    now=int(time.time())
    permanent = False
    if stage in {"password","pin"}:
        store = request.app.state.users_store
        account = store.get_by_username(identity) if stage=="password" else store.get_by_id(identity)
        permanent = bool(account and account.get("role") != "office_admin")
    with _db(request) as db:
        db.execute('BEGIN IMMEDIATE')
        for index,key in enumerate(_keys(request,identity,stage)):
            row=db.execute('SELECT attempts,first_at,locked_until FROM login_failures WHERE key=?',(key,)).fetchone()
            if row and row[2] > now:
                continue
            count=(row[0]+1 if row and now-row[1]<WINDOW else 1)
            first=(row[1] if row and now-row[1]<WINDOW else now)
            threshold = LIMIT if index==1 else 15
            until = (ADMIN_UNLOCK if permanent and index==1 else now+WINDOW) if count>=threshold else 0
            db.execute('INSERT INTO login_failures(key,attempts,first_at,locked_until) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET attempts=excluded.attempts,first_at=excluded.first_at,locked_until=excluded.locked_until',(key,count,first,until))

def success(request,identity,stage='password'):
    # Clear account-specific failures only; keep IP failures to discourage account spraying.
    keys=_keys(request,identity,stage)
    with _db(request) as db:
        db.execute('DELETE FROM login_failures WHERE key=?',(keys[1],))

def unlock(request,identity):
    with _db(request) as db:
        for stage in ('password','pin','accounting','office-report'):
            db.execute('DELETE FROM login_failures WHERE key=?',(_keys(request,identity,stage)[1],))

def password_policy(password):
    if len(password)<12 or len(password)>128 or not password.strip():
        raise HTTPException(status_code=400,detail='New passwords must contain 12–128 characters.')
