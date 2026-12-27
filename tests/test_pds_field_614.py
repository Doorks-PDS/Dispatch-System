"""Verify the staff voice boundary, job-card sources and office sick-call lifecycle."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import doorks_assistant, moses, moses_voice, timeoff
from app.services import pds_sick_leave
from app.services.timeoff_store import TimeOffStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pds_sick_leave, "office_today", lambda: date(2026, 11, 30))
    app = FastAPI()
    for router in (doorks_assistant.router, moses.router, timeoff.router):
        app.include_router(router)
    app.state.staff = [{"id": "d1", "name": "Drew Lane", "role": "tech"},
                       {"id": "k1", "name": "Kim Lo", "role": "lead"}]
    app.state.employees_store = SimpleNamespace(list=lambda: app.state.staff)
    app.state.users_store = SimpleNamespace(list_users=lambda: [dict(row, active=True) for row in app.state.staff])
    app.state.timeoff_store = TimeOffStore(tmp_path)

    @app.middleware("http")
    async def session(request, call_next):
        request.scope["session"] = {"active_platform": request.headers.get("platform", "pds")}
        role = request.headers.get("role", "office")
        request.state.auth_user = {"id": "tester", "role": role} if role != "anonymous" else None
        request.state.auth_role = role
        return await call_next(request)

    return TestClient(app)


def test_chat_prepares_same_record_used_by_calendar(client):
    reply = client.post("/doorks-assistant/chat", json={"message": "Moses, Drew is out today, sick. He's going to be off today."}).json()
    draft = reply["sick_call"]
    assert draft == {"employee_id": "d1", "start_date": "2026-11-30", "end_date": "2026-11-30"}
    assert client.get("/timeoff").json()["items"] == []
    created = client.post("/timeoff/out-sick", json=draft).json()
    assert created["created"] and created["item"]["approved_by"] == "tester"
    with ThreadPoolExecutor(max_workers=3) as workers:
        responses = list(workers.map(lambda _: client.post("/timeoff/out-sick", json=draft).json(), range(6)))
    assert all(row["item"]["id"] == created["item"]["id"] and not row["created"] for row in responses)
    assert client.get("/timeoff?status=approved").json()["items"] == [created["item"]]
    assert not created["item"].get("use_pto")


def test_ordinary_and_sick_writes_can_race(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    store = TimeOffStore(tmp_path)
    def save(index):
        if index % 2:
            return TimeOffStore(tmp_path).record_sick("d1", "Drew", "2026-12-01", "2026-12-02", "office")
        return store.create_item({"employee_name": "Kim", "notes": str(index)})
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(save, range(24)))
    rows = store.list_items()
    assert len(rows) == 13 and sum(r["status"] == "approved" for r in rows) == 1


def test_ambiguous_speaker_dates_and_existing_leave(client):
    client.app.state.staff.append({"id": "d2", "name": "Drew Lee", "role": "tech"})
    def review(text):
        return client.post("/doorks-assistant/chat", json={"message": text}).json()["sick_call"]
    assert review("Drew called in sick today")["employee_id"] == ""
    draft = review("Drew Lee is out sick tomorrow for two days.")
    assert draft == {"employee_id": "d2", "start_date": "2026-12-01", "end_date": "2026-12-02"}
    assert not review("Drew Lee is sick next Tuesday")["start_date"]
    assert client.post("/timeoff/out-sick", json=draft).status_code == 200
    assert client.post("/timeoff/out-sick", json={**draft, "start_date":"2026-12-02"}).status_code == 409
    assert client.post("/timeoff/out-sick", json={**draft, "employee_id":"missing"}).status_code == 409
    assert client.post("/timeoff/out-sick", json={**draft, "end_date":"2026-11-01"}).status_code == 400


@pytest.mark.parametrize("headers,code", [({"role":"anonymous"},401), ({"role":"tech"},403),
                                          ({"role":"lead"},403), ({"platform":"sdc","role":"office_admin"},403)])
def test_cannot_record_another_employee(client, headers, code):
    draft = {"employee_id":"d1", "start_date":"2026-11-30", "end_date":"2026-11-30"}
    assert client.get("/timeoff/out-sick", headers=headers).status_code == code
    assert client.post("/timeoff/out-sick", json=draft, headers=headers).status_code == code


def test_chat_cards_come_from_actual_job_results(client, monkeypatch):
    client.app.state.calendar_store = SimpleNamespace(list_jobs=lambda: [
        {"id":"one", "job_number":"1126-01", "customer":"Acme", "office_notes":"private"},
        {"id":"two", "job_number":"1126-02", "customer":"Other"}])
    def model(payload, request, platform):
        doorks_assistant._execute_pds_tool(request, "search_pds_jobs", {"query":"Acme"})
        return {"workspace":"pds", "answer":"I found Acme's ticket.", "matches":[]}
    monkeypatch.setattr(doorks_assistant, "_chat_answer", model)
    response = client.post("/doorks-assistant/chat", headers={"role":"office_admin"}, json={"message":"Find Acme"}).json()
    assert [r["id"] for r in response["matches"]] == ["one"]
    assert "private" not in str(response)
    monkeypatch.setattr(doorks_assistant, "_chat_answer", lambda *args: {"answer":"See job #1126-02 and job #9999-99."})
    for role in ("office","lead","tech","hybrid"):
        body = client.post("/doorks-assistant/chat", headers={"role":role}, json={"message":"Find ticket"}).json()
        assert [r["id"] for r in body.get("matches", [])] == (["two"] if role == "office" else [])


def test_voice_transcribes_audio_without_credentials_in_client(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY","unit-test-only")
    monkeypatch.delenv("MOSES_TRANSCRIPTION_MODEL", raising=False)
    calls = []
    def provider(req):
        assert req.headers["Authorization"] == "Bearer unit-test-only"
        assert req.url.path == "/v1/audio/transcriptions" and b"clip bytes" in req.content
        calls.append(req.content)
        if len(calls) == 1:
            return httpx.Response(404, json={"error":{"code":"model_not_found"}})
        return httpx.Response(200, json={"text":" Replaced one closer. "})
    real = httpx.AsyncClient
    monkeypatch.setattr(moses_voice.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(provider), **kw))
    result = client.post("/moses/transcribe", content=b"clip bytes", headers={"role":"tech","content-type":"audio/webm;codecs=opus"})
    assert result.json() == {"text":"Replaced one closer."}
    assert b"gpt-transcribe" in calls[0] and b"gpt-4o-mini-transcribe" in calls[1]


def test_voice_rejects_wrong_scope_empty_large_and_bad_format(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY","unit-test-only")
    monkeypatch.setattr(moses_voice, "MAX_AUDIO_BYTES", 8)
    for headers, blob, code in [({"role":"anonymous"},b"a",401), ({"platform":"sdc","role":"tech"},b"a",403),
                                ({"content-type":"text/plain"},b"a",415), ({},b"",400), ({},b"x"*9,413)]:
        assert client.post("/moses/transcribe", content=blob,headers={"content-type":"audio/mp4",**headers}).status_code == code
