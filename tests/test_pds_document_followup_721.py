"""Only an accepted email from the current Complete/Quote period can offer a handoff."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.services import moses_email_transport, moses_pds_document_email as mail
from app.services.calendar_store import CalendarStore
from app.services.pds_quote_followup import pending_documents
from test_moses_569_technician_review import context, mail_identity


def setup_dispatch(tmp_path, monkeypatch, kind):
    request, fixture, document = context(tmp_path, role="office_admin", kind=kind)
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path/"calendar-data"))
    calendar = CalendarStore(tmp_path)
    request.app.state.calendar_store = calendar
    job = calendar.create_job({"status":"Dispatch", "kind":"dispatch", "date":"2026-01-15",
                               "job_number":fixture["job_number"], "customer":fixture["customer"],
                               "email":"office@example.test", "contact_email":"office@example.test"})
    calendar.update_job(job["id"], {"invoice_email":"office@example.test"})
    document["job_id"] = job["id"]
    monkeypatch.setattr(mail, "identity", mail_identity)
    monkeypatch.setenv("MOSES_PDS_DOCUMENT_SEND_ENABLED", "true")
    monkeypatch.setattr(moses_email_transport, "ready", lambda *_: None)
    monkeypatch.setattr(moses_email_transport, "send_resend_attachment", lambda *args, **kwargs:"fixture-mail")
    return request, calendar, job["id"], document


def accept_handoff(store, job_id, sent_kind):
    from app.services.pds_quote_followup import combined_cycle
    job = store.update_job(job_id, {"status": "Complete/Quote"})
    return store.choose_document_followup(job_id, job["job_number"], combined_cycle(job),
                                          "test-sent-" + sent_kind, sent_kind, {})


def send(request, kind, document):
    proposal = mail.propose(request, kind, document["number"], {"to":"office@example.test","cc":""})["proposal"]
    return mail.decide(request, proposal["id"], True)


@pytest.mark.parametrize("kind,next_status,remaining", [("estimate","Complete","invoice"),("invoice","Quote","estimate")])
@pytest.mark.parametrize("choice", ["accept", "decline", "change_before_click"])
def test_optional_handoff_after_email(tmp_path, monkeypatch, kind, next_status, remaining, choice):
    req, store, ident, doc = setup_dispatch(tmp_path,monkeypatch,kind)
    store.update_job(ident, {"status":"Complete/Quote"})
    doc["created_at"] = datetime.now(timezone.utc).isoformat()
    result = send(req,kind,doc)
    assert result["sent"] and result["job_status"] == "Complete/Quote"
    assert not pending_documents(store.get_job(ident))
    offer = result["followup_offer"]["id"]
    if choice == "change_before_click":
        store.update_job(ident, {"status":"Dispatch"})
        store.update_job(ident, {"status":"Complete/Quote"})
        with pytest.raises(HTTPException) as exc:
            mail.choose_followup(req,offer,True)
        assert exc.value.status_code == 409
        assert not pending_documents(store.get_job(ident))
    elif choice == "decline":
        assert mail.choose_followup(req,offer,False)["job_status"] is None
        assert store.get_job(ident)["status"] == "Complete/Quote"
        assert not pending_documents(store.get_job(ident))
    else:
        assert mail.choose_followup(req,offer,True)["job_status"] == next_status
        assert mail.choose_followup(req,offer,True)["job_status"] == next_status
        assert pending_documents(store.get_job(ident)) == (remaining,)
        store.update_job(ident, {"status":"Dispatch"})
        assert not pending_documents(store.get_job(ident))


@pytest.mark.parametrize("sequence", ["before", "left", "reentered", "plain_complete", "plain_done"])
def test_other_status_or_earlier_document_never_offers_followup(tmp_path,monkeypatch,sequence):
    req, store, ident, doc = setup_dispatch(tmp_path,monkeypatch,"invoice")
    if sequence in ("left","reentered"):
        store.update_job(ident, {"status":"Complete/Quote"})
    elif sequence in ("plain_complete","plain_done"):
        store.update_job(ident, {"status":"Complete" if sequence=="plain_complete" else "Done"})
    doc["created_at"] = datetime.now(timezone.utc).isoformat()
    if sequence in ("left","reentered"):
        store.update_job(ident, {"status":"Dispatch"})
    if sequence in ("before","reentered"):
        store.update_job(ident, {"status":"Complete/Quote"})
    result = send(req,"invoice",doc)
    assert result["sent"] and "followup_offer" not in result
    if sequence=="left":
        assert store.get_job(ident)["status"]=="Dispatch"
    assert not pending_documents(store.get_job(ident))
