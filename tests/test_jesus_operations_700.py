import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException

from app.services import jesus_series as series, jesus_delivery as delivery, jesus_pins as pins, jesus_terminal as terminal
from app.services import assistant_teaching as teaching
from app.routers.doorks_assistant import Message, saved_chat
from test_jesus_studio_697 import req


def response(data):
    return SimpleNamespace(raise_for_status=lambda:None,json=lambda:data)


def setup(req,monkeypatch):
    monkeypatch.setenv("JESUS_METRICOOL_TOKEN","mock")
    monkeypatch.setenv("JESUS_METRICOOL_USER_ID","4")
    monkeypatch.setenv("JESUS_METRICOOL_BRANDS",'{"atlas":"7"}')
    monkeypatch.setattr(series.httpx,"get",lambda *a,**kw:response([{"id":7}]))
    series.prepare(req,"atlas","Instagram","Mon, Wed","07:00","https://example.org/reel.mp4","Weekly demo")
    return req.state.assistant_review["approve"]


def test_closed_chat_worker_restart_pause(req,monkeypatch):
    cmd=setup(req,monkeypatch)
    posted=Mock(return_value=response({"data":{"id":181}}))
    monkeypatch.setattr(series.httpx,"post",posted)
    directory=req.app.state.data_dir
    now=datetime(2026,12,6,12,tzinfo=series.ZONE)
    series.process(directory,now)
    assert not posted.called
    series.control(req,cmd)
    series.process(directory,now);series.process(directory,now)
    assert posted.call_count==1
    assert posted.call_args.kwargs["json"]["publicationDate"]["dateTime"]=="2026-12-07T07:00:00"
    series.control(req,cmd.replace("Start","Pause"))
    series.process(directory,datetime(2026,12,8,12,tzinfo=series.ZONE))
    assert posted.call_count==1 and "paused" in series.control(req,"Show posting schedules")


def test_uncertain_receipt_stops_duplicate(req,monkeypatch):
    cmd=setup(req,monkeypatch)
    posted=Mock(side_effect=httpx.ReadTimeout("uncertain"))
    monkeypatch.setattr(series.httpx,"post",posted)
    series.control(req,cmd)
    for _ in range(2):series.process(req.app.state.data_dir,datetime(2026,12,6,12,tzinfo=series.ZONE))
    assert posted.call_count==1
    with pytest.raises(HTTPException):series.control(req,cmd)


def test_pins_deduplicate_and_isolate(req,monkeypatch):
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"atlas":"client/atlas"}')
    for _ in range(2):pins.pin(req,"atlas","Crew pairs split on move","Synthetic run 12","Move the visit")
    pins.pin(req,"atlas","Crew pairs lose visit order","Synthetic run 13","Keep second stop")
    rows=pins.read(pins.location(req,"atlas"));key=next(iter(rows))
    assert len(rows[key]["evidence"])==1 and "Related pins" in pins.summary(req,"atlas",key)
    assert "No matching" in pins.summary(req,"doorks")
    assert "client/atlas" in pins.proposal(req,"atlas",key)
    req.session["active_platform"]="pds"
    for fn in [lambda:pins.summary(req,"atlas"),lambda:series.control(req,"Show posting schedules"),lambda:delivery.progress(req,"latest")]:
        with pytest.raises(HTTPException):fn()


def test_review_and_release_pinned_revision_in_chat(req,monkeypatch):
    reference="a"*12;sha="b"*40;repo=teaching.REPO
    path=teaching.location(req,"sdc");path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps([dict(id=reference,kind="change",repo=repo,project="doorks",status="submitted")]))
    current=dict(number=4,html_url="https://example.org/pr",state="open",base={"ref":"main"},
                 head={"repo":{"full_name":repo},"ref":"atlas/review-22-1","sha":sha})
    calls=[]
    def github(repo,path,**kw):
        if kw:calls.append(kw);return {}
        if path=="/pulls/4":return current
        if path.startswith("/pulls?"):return [current]
        if "/jobs" in path:return {"jobs":[dict(name="Test proposed revision",conclusion="success",steps=[])]}
        return {"workflow_runs":[dict(display_title="Atlas review "+reference,id=22,run_attempt=1,html_url="https://example.org/run")]}
    monkeypatch.setattr(delivery,"github",github);monkeypatch.setattr(terminal,"github",github)
    def send(text,i):
        req.state=SimpleNamespace(auth_user={"id":"owner"},auth_role="office_admin")
        return saved_chat(Message(message=text,saved_thread="1"*32,saved_turn=str(i)*32),req)
    review=send("Review release latest",1)
    assert "Test proposed revision · success" in review["answer"] and not calls
    cmd=review["assistant_review"]["approve"]
    assert "Release submitted" in send(cmd,2)["answer"] and len(calls)==1
    assert calls[0]["payload"]["inputs"]=={"pr":"4","sha":sha}
    send(cmd,2)
    assert len(calls)==1


def test_wrong_metricool_brand(req,monkeypatch):
    setup(req,monkeypatch)
    monkeypatch.setattr(series.httpx,"get",lambda *a,**kw:response([{"id":9}]))
    with pytest.raises(HTTPException):series.verify("atlas")


def test_verified_connection_persists_without_plaintext(req,monkeypatch):
    from cryptography.fernet import Fernet
    from app.services import jesus_connections as conn
    monkeypatch.setenv("JESUS_CONNECTION_ENCRYPTION_KEY",Fernet.generate_key().decode())
    monkeypatch.setattr(conn.httpx,"get",lambda *a,**kw:response([{"blogId":7}]))
    conn.connect(req,"atlas","4","7","private-example")
    path=conn.path_for(req.app.state.data_dir)
    assert "private-example" not in path.read_text()
    assert series.connection("atlas",req.app.state.data_dir)==({"userId":"4","blogId":"7"},{"X-Mc-Auth":"private-example"})
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):conn.connect(req,"atlas","4","7","secret")


def test_daily_intake_dedup_and_trials(req,monkeypatch):
    from app.services import jesus_radar as radar, assistant_coaching as coaching
    now=datetime(2026,12,6,tzinfo=series.ZONE)
    fetch=Mock(side_effect=lambda name,url:[("New retrieval evaluation",url if name.endswith("release notes") else "https://arxiv.org/abs/example","2026-12-05")])
    monkeypatch.setattr(radar,"fetch",fetch)
    radar.refresh(req.app.state.data_dir,now);radar.refresh(req.app.state.data_dir,now)
    assert fetch.call_count==len(radar.SOURCES)
    assert "retrieval evaluation" in radar.overview(req,"retrieval")
    entries=pins.read(radar.path(req.app.state.data_dir))["entries"]
    radar.start_trial(req,"doorks",next(iter(entries)))
    key=next(iter(pins.read(pins.location(req,"doorks"))))
    for i in range(5):
        result=radar.trial(req,"doorks",key,f"fixture {i}",False,True,f"local test {i}")
    assert "Recommend a reviewed change" in result
    assert any(r.get("command","").startswith("Prepare pin") for r in coaching.suggestions(req))
    with pytest.raises(HTTPException):
        radar.trial(req,"doorks",key,"fixture 2",True,False,"different result")
    assert "Investigate" in radar.trial(req,"doorks",key,"fixture 6",True,False,"regression receipt")
    assert not any(r.get("command") for r in coaching.suggestions(req))


def test_intake_retries_a_failed_source_next_day(req,monkeypatch):
    from app.services import jesus_radar as radar
    from datetime import timedelta
    mock=Mock(side_effect=httpx.ReadTimeout("offline"))
    monkeypatch.setattr(radar,"fetch",mock)
    now=datetime(2026,12,6,tzinfo=series.ZONE)
    radar.refresh(req.app.state.data_dir,now)
    assert "unavailable" in radar.overview(req)
    mock.side_effect=None;mock.return_value=[("Coding","https://arxiv.org/abs/example","")]
    radar.refresh(req.app.state.data_dir,now+timedelta(hours=3))
    assert mock.call_count==len(radar.SOURCES)
    radar.refresh(req.app.state.data_dir,now+timedelta(days=1))
    assert all(c["status"]=="checked" for c in pins.read(radar.path(req.app.state.data_dir))["sources"].values())
