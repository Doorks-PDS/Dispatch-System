import json
import pytest
from fastapi import HTTPException
from app.services import pds_moses_batch as board
from app.services.pds_field_visits import field_visits, narrative_visits
from app.services.pds_invoice_description import invoice_description
from app.services.pds_lead_customer import account_candidate
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def report(start,end,who='Staff A',**other):
    return dict(date="2026-12-01",technician_name=who,time_in=start,time_out=end,**other)


def test_continuous_visit_distinct_labor_windows_and_real_returns():
    forms=[report(a,b,who) for a,b in [("09:00","11:00"),("11:00","12:00")] for who in ["Staff A","Staff B"]]
    assert len(field_visits(forms))==2 and len(narrative_visits(forms))==1
    for other in [report("13:00","14:00"),report("12:00","13:00","Different tech"),
                  report("12:00","13:00",visit_id="explicit"),dict(report("12:00","13:00"),date="2026-12-02")]:
        assert len(narrative_visits(forms+[other]))==2


def test_warranty_handoff_recovers_old_blank_draft_without_writing_on_read(invoice):
    req,job=invoice
    store=req.app.state.calendar_store
    current=store.get_job(job["id"])
    form=current["completion_forms"][0]
    note="Met the site contact and went over the issue. The customer will have the original vendor return under warranty."
    store.update_completion_form(job["id"],form["id"],{"tech_notes":note})
    path=board.packet_path(req,job["id"],"invoice")
    row=next(r for r in board.rows(req) if r["job_id"]==job["id"])
    board.prepare(req,"invoice",job["id"],row["revision"])
    packet=board.read_packet(path)
    packet["editor"]["work"]=""
    packet["issues"]=["Select another form or enter the completed work.","Enter the customer description."]
    path.write_text(json.dumps(packet))
    initial=path.read_bytes()
    row=next(r for r in board.rows(req,True) if r["job_id"]==job["id"])
    assert "warranty" in row["scope"] and "repaired" not in row["scope"] and path.read_bytes()==initial
    board.change_draft(req,"invoice",job["id"],row["revision"],"defer")
    with pytest.raises(HTTPException):board.change_draft(req,"invoice",job["id"],row["revision"],"resume")
    row=next(r for r in board.rows(req) if r["job_id"]==job["id"])
    assert row["bucket"]=="Set aside" and not row["email_ready"]
    board.change_draft(req,"invoice",job["id"],row["revision"],"resume")
    assert store.get_job(job["id"])["completion_forms"][0]["tech_notes"]==note


def test_billing_identity_requires_one_exact_name_or_explicit_id():
    rows=[dict(id="1",company_name="Example Company"),dict(id="2",company_name="Example Company West")]
    assert account_candidate({"customer":"  Example   Company "},rows)=="1"
    assert not account_candidate({"customer":"Example"},rows)
    assert not account_candidate({"customer":"Example Company"},rows+[dict(id="3",company_name="example company")])
    assert account_candidate({"customer":"Example Company","customer_id":"2"},rows)=="2"
