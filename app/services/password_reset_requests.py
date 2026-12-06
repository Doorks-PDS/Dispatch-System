"""Staff requests for admin-assisted password resets. Requests never change credentials."""
import hashlib
from pathlib import Path
import sqlite3
import time
from contextlib import contextmanager


@contextmanager
def database(request):
    path=Path(request.app.state.data_dir)/"staff_password_requests.sqlite3"
    path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=10)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS requests (user_id TEXT PRIMARY KEY, requested INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS traffic (client TEXT PRIMARY KEY, started INTEGER, count INTEGER)")
        yield db
        db.commit()
    finally:
        db.close()


def request_help(request,username):
    now=int(time.time())
    client=hashlib.sha256(str(getattr(request.client,"host","unknown")).encode()).hexdigest()
    with database(request) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM traffic WHERE started<?",(now-900,))
        db.execute("INSERT INTO traffic VALUES (?,?,1) ON CONFLICT(client) DO UPDATE SET count=count+1",(client,now))
        count=db.execute("SELECT count FROM traffic WHERE client=?",(client,)).fetchone()[0]
        if count<=10:
            user=request.app.state.users_store.get_by_username(username.strip())
            if user and user.get("active",True):
                db.execute("INSERT OR IGNORE INTO requests VALUES (?,?)",(user["id"],now))
    return {"message":"If this is an active staff account, the office admin will see your reset request."}


def pending(request):
    with database(request) as db:
        return [{"user_id":key,"requested":when} for key,when in db.execute("SELECT user_id,requested FROM requests ORDER BY requested")]


def resolve(request,uid):
    with database(request) as db:
        db.execute("DELETE FROM requests WHERE user_id=?",(uid,))
