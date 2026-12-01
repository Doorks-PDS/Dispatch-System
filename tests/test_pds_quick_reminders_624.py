from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routers.pds_schedule_notifications import router
from app.services import pds_crew_reminders as crew
from test_pds_office_workflows_617 import setup


DAY = "2026-12-01"
BASE = "/pds-schedule-notifications/staff/"
QUICK = "Pick up the <closer> at the shop."
VISIT = {"job_id":"a", "visit_id":"primary"}


@pytest.fixture
def office(tmp_path, monkeypatch):
    req, jobs, _ = setup(tmp_path)
    jobs[0].update(assigned_employee_ids=["Drew","Jason"], crew_note="Use the east gate.",
                   technician_notes={"Drew":"Call dispatch.","Jason":"Check the loading dock."})
    app=FastAPI()
    for name,value in vars(req.app.state).items():
        setattr(app.state,name,value)
    @app.middleware("http")
    async def identity(request, next_handler):
        request.state.auth_role=request.headers.get("role", "office")
        request.state.auth_user=req.state.auth_user
        request.scope["session"]={"active_platform":"pds"}
        return await next_handler(request)
    app.include_router(router)
    monkeypatch.setattr(crew,"channel_ready",lambda *args:"")
    submitted=[]
    monkeypatch.setattr(crew,"submit",lambda *args: submitted.append(args) or "test-receipt")
    return TestClient(app), req, jobs, submitted


@pytest.mark.parametrize("ids", [["Drew"],["Jason"],["Drew","Jason"]])
@pytest.mark.parametrize("channels", [["email"],["sms"],["email","sms"]])
def test_delivery_matrix(office,ids,channels):
    client,req,jobs,sent=office
    saved=deepcopy(jobs)
    payload=dict(day=DAY,channels=channels,recipient_ids=ids,quick_message=QUICK,**VISIT)
    preview=client.post(BASE+"reminder-preview",json=payload).json()
    assert not sent
    assert set(p["id"] for p in preview["recipients"])=={"Jason","Drew"}
    rows=preview["results"]
    assert {(r["person_id"],r["channel"]) for r in rows}=={(i,c) for i in ids for c in channels}
    send=client.post(BASE+"remind",json=dict(payload,fingerprint=preview["fingerprint"]))
    assert send.status_code==200 and all(r["status"]=="Submitted" for r in send.json()["results"])
    people=crew.contacts(req)
    assert len(sent)==len(ids)*len(channels)
    for channel,destination,day,body in sent:
        ident=next(i for i,p in people.items() if p[channel]==destination)
        row=next(r for r in rows if r["person_id"]==ident and r["channel"]==channel)
        text=body["text"] if channel=="email" else body
        assert text==row["text"] and QUICK in text and "Use the east gate." in text
        assert ("Check the loading dock." in text)==(ident=="Jason")
        assert ("Call dispatch." in text)==(ident=="Drew")
        if channel=="email":
            assert "&lt;closer&gt;" in body["html"] and "<closer>" not in body["html"]
            assert text.index(QUICK)<text.index("Use the east gate.")
    assert jobs==saved


def test_one_off_is_not_repeated_or_broadcast_and_retry_is_idempotent(office):
    client,req,jobs,sent=office
    payload=dict(day=DAY,channels=["email"],recipient_ids=["Drew"],quick_message=QUICK)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _:client.post(BASE+"remind",json=payload),range(2)))
    assert len(sent)==1
    client.post(BASE+"remind",json={**payload,"quick_message":"Bring two instead."})
    client.post(BASE+"remind",json=payload)
    assert len(sent)==2
    result=client.post(BASE+"remind",json={"day":DAY,"channels":["email"]}).json()
    assert {r["employee"]:r["status"] for r in result["results"]}=={"Drew":"Already submitted","Jason":"Submitted"}
    assert QUICK not in sent[-1][3]["text"]
    jobs[0]["crew_note"]="New gate"
    assert client.post(BASE+"remind",json={**payload,"quick_message":""}).json()["results"][0]["status"]=="Submitted"
    assert "New gate" in sent[-1][3]["text"] and QUICK not in sent[-1][3]["text"]


def test_no_cross_visit_send_and_expired_preview(office):
    client,req,jobs,sent=office
    jobs[0]["assigned_employee_ids"]=["Drew"]
    payload=dict(day=DAY,channels=["email"],quick_message=QUICK,**VISIT)
    assert client.post(BASE+"remind",json=payload).status_code==422
    assert client.post(BASE+"remind",json={**payload,"recipient_ids":[]}).status_code==422
    for wrong in ["Jason","not-staff","dispatch@example.test"]:
        assert client.post(BASE+"remind",json={**payload,"recipient_ids":[wrong]}).status_code==409
    assert client.post(BASE+"reminder-preview",json=payload,headers={"role":"tech"}).status_code==403
    scoped={**payload,"recipient_ids":["Drew"]}
    token=client.post(BASE+"reminder-preview",json=scoped).json()["fingerprint"]
    jobs[0]["crew_note"]="Changed"
    assert client.post(BASE+"remind",json={**scoped,"fingerprint":token}).status_code==409
    jobs[0]["assignment_tentative"]=True
    assert client.post(BASE+"remind",json=scoped).status_code==409
    assert not sent


def test_secondary_visit_and_blocked_sms(office,monkeypatch):
    client,req,jobs,sent=office
    jobs[0]["schedule_visits"]=[{"id":"return","date":"2026-12-02","employee_ids":["Jason"],"time":"","order":"2",
                                "crew_note":"Return via alley"}]
    payload=dict(day="2026-12-02",job_id="a",visit_id="return",channels=["email","sms"],quick_message=QUICK,recipient_ids=["Jason"])
    monkeypatch.setattr(crew,"channel_ready",lambda _,c,d:"Text opt-in required" if c=="sms" else "")
    result=client.post(BASE+"remind",json=payload).json()
    assert {r["channel"]:r["status"] for r in result["results"]}=={"email":"Submitted","sms":"Text opt-in required"}
    assert len(sent)==1 and "Return via alley" in sent[0][3]["text"] and "Use the east gate." not in sent[0][3]["text"]
