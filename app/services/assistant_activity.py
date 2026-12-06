"""Short-lived, per-user activity for a single chat request, shared across workers."""
from contextlib import contextmanager, closing
from contextvars import ContextVar
import hashlib
import logging
from pathlib import Path
import re
import sqlite3
import time

current=ContextVar("assistant_activity",default=None)
log=logging.getLogger(__name__)


def identity(request,turn):
    user=getattr(request.state,"auth_user",None)
    if not isinstance(user,dict) or not user.get("id") or not re.fullmatch(r"[a-f0-9-]{32,36}",turn):
        return None
    owner=str(user["id"])+"|"+request.session.get("active_platform","")+"|"+turn
    return Path(request.app.state.data_dir)/"assistant_activity.sqlite",hashlib.sha256(owner.encode()).hexdigest()


def report(label):
    ctx=current.get()
    if not ctx:
        return
    path,key=ctx
    try:
        with closing(sqlite3.connect(path,timeout=.25)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS activity (id TEXT PRIMARY KEY,label TEXT,t INTEGER)")
            db.execute("DELETE FROM activity WHERE t < ?",(int(time.time())-900,))
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?)",(key,label,int(time.time())))
    except (sqlite3.Error,OSError):
        log.debug("Chat activity unavailable",exc_info=True)


@contextmanager
def tracking(request,turn):
    token=current.set(identity(request,turn) if turn else None)
    try:
        report("Reading your request")
        yield
    finally:
        current.reset(token)


def read(request,turn):
    ctx=identity(request,turn)
    if ctx and ctx[0].exists():
        try:
            with closing(sqlite3.connect(ctx[0],timeout=.25)) as db:
                row=db.execute("SELECT label FROM activity WHERE id=? AND t>=?",(ctx[1],int(time.time())-900)).fetchone()
                if row:return row[0]
        except sqlite3.Error:
            pass
    return ""


async def run_with_activity(runner,agent,turns,options):
    result=runner.run_streamed(agent,turns,**options)
    async for event in result.stream_events():
        data=getattr(event,"data",None)
        if getattr(data,"type","")=="response.web_search_call.in_progress":
            report("Searching the web")
        elif getattr(event,"name","")=="tool_called":
            raw=getattr(getattr(event,"item",None),"raw_item",None)
            name=getattr(raw,"name","")
            if name and re.fullmatch(r"[a-z_]{1,80}",name):
                report("Using "+name.replace("_"," "))
        elif getattr(event,"name","")=="tool_output":
            report("Reviewing the tool result")
    return result
