"""Append-only, workspace-scoped revisions for administrator settings and hub layouts."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from fastapi import HTTPException


@contextmanager
def connection(req):
    path=Path(req.app.state.data_dir)/"workspace_revisions.sqlite3"
    db=sqlite3.connect(path,timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS changes (workspace TEXT, section TEXT, revision INTEGER, saved_at TEXT, actor TEXT, restored_from INTEGER, data TEXT, PRIMARY KEY(workspace,section,revision))")
            yield db
    finally:
        db.close()



def current(req,section,defaults):
    with connection(req) as db:
        row=db.execute("SELECT revision,data FROM changes WHERE workspace=? AND section=? ORDER BY revision DESC LIMIT 1",(req.session['active_platform'],section)).fetchone()
    return (row[0],json.loads(row[1])) if row else (0,defaults)


def history(req,section):
    with connection(req) as db:
        rows=db.execute("SELECT revision,saved_at,actor,restored_from FROM changes WHERE workspace=? AND section=? ORDER BY revision DESC",(req.session['active_platform'],section)).fetchall()
    return [dict(revision=r,saved_at=t,actor=a,restored_from=f) for r,t,a,f in rows]+[dict(revision=0,actor="Original defaults",saved_at="",restored_from=None)]


def store(req,section,expected,data,defaults,restore=None):
    workspace=req.session['active_platform']
    actor=req.state.auth_user
    with connection(req) as db:
        db.execute("BEGIN IMMEDIATE")
        latest=db.execute("SELECT COALESCE(MAX(revision),0) FROM changes WHERE workspace=? AND section=?",(workspace,section)).fetchone()[0]
        if latest!=expected:
            raise HTTPException(409,"Another admin saved changes. Reopen this page to see the latest revision.")
        if restore is not None:
            if restore==0:data=defaults
            else:
                row=db.execute("SELECT data FROM changes WHERE workspace=? AND section=? AND revision=?",(workspace,section,restore)).fetchone()
                if not row:raise HTTPException(404,"Revision unavailable.")
                data=json.loads(row[0])
        db.execute("INSERT INTO changes VALUES (?,?,?,?,?,?,?)",(workspace,section,latest+1,datetime.now(timezone.utc).isoformat(),actor.get("name") or actor.get("id"),restore,json.dumps(data)))
    return latest+1,data


def at(req,section,number,defaults):
    if number==0:
        return defaults
    with connection(req) as db:
        row=db.execute("SELECT data FROM changes WHERE workspace=? AND section=? AND revision=?",
                       (req.session["active_platform"],section,number)).fetchone()
    if row is None:
        raise HTTPException(404,"Revision unavailable.")
    return json.loads(row[0])
