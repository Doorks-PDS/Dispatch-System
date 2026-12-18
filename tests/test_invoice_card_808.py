"""Numbered invoice handoff from the shared board never delivers a message."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import moses_action_center as routes
from app.services import pds_invoice_card as card, pds_moses_batch as board
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def current(req,job):
    return next(r for r in board.rows(req,saved=True) if r["job_id"]==job["id"] and r["kind"]=="invoice")


def prepare(req,job):
    row=next(r for r in board.rows(req) if r["job_id"]==job["id"])
    board.prepare(req,"invoice",job["id"],row["revision"])
    return current(req,job)


def edit_packet(req, job, issue, **fields):
    path=board.packet_path(req,job["id"],"invoice")
    packet=json.loads(path.read_text())
    packet["editor"].update(fields)
    packet["issues"]=[issue] if issue else []
    path.write_text(json.dumps(packet))
    return current(req,job)


def stage(req, row, confirm=False):
    args=routes.BoardStage(revision=row["revision"],verified_lines=confirm)
    return routes.stage_ticket("invoice",row["job_id"],args,req)


def test_card_and_saved_pdf_amounts_match(invoice, monkeypatch):
    req,job=invoice
    monkeypatch.setattr(board.mail,"decide",lambda *a: pytest.fail("Staging sent mail"))
    draft=prepare(req,job)
    line=dict(code="P-7",description="Bronze pivot",kind="part",taxable=True,qty=2,rate=31.15,catalog_part_id="pivot")
    labor=dict(code="LABOR",description="Labor",qty=1.5,kind="labor",rate=190,taxable=False)
    values=dict(terms="Net 45",date="2026-12-10",tax_rate=8.125,address="32 Example Rd, Billing, CA 90000",
                service_address="5 Main St, Unit A, Sample City, CA 90805",items=[line,labor])
    changed=edit_packet(req,job,"Confirm reported part and quantity · P-7",**values)
    expected=dict(terms="Net 45",due_date="2027-01-24",city="Sample City",tax_rate=8.125,
                  tax="5.06",amount="352.36",exemption="")
    assert changed["invoice_summary"]==expected
    assert changed["verify_lines"] and not changed["can_stage"]
    with pytest.raises(HTTPException):stage(req,draft)
    with pytest.raises(HTTPException):stage(req,changed)
    assert not req.app.state.documents_store.list_indexed_documents()
    staged=stage(req,changed,True)
    with pytest.raises(HTTPException):stage(req,changed,True)
    after=current(req,job)
    assert after["number"]==staged["number"] and not after["issues"] and after["invoice_summary"]==expected
    receipt=board.read_packet(board.packet_path(req,job["id"],"invoice"))
    assert receipt["confirmed_lines"]==changed["issues"] and receipt["reviewed_by"]==req.state.auth_user["id"]
    doc,=req.app.state.documents_store.list_indexed_documents()
    assert doc["number"]==staged["number"] and doc["due_date"]==expected["due_date"] and doc["items"]==values["items"]


@pytest.mark.parametrize("bad", [
    dict(terms=""),dict(tax_rate=None),dict(tax_rate=-1),dict(tax_rate=100.1),dict(tax_rate=False),
    dict(tax_rate=8,tax_exemption="tribal"),dict(tax_rate="not a rate"),dict(work=""),
    dict(tax_rate=0,tax_exemption="unknown"),dict(terms=["Net 30"]),
    dict(items=[]),dict(items=[dict(description="Part",qty=1,rate=None)]),
    dict(items=[dict(description="Part",qty=True,rate=1)]),dict(items=[dict(description="Part",qty=1e300,rate=1e300)]),
])
def test_invalid_lines_tax_or_terms_require_edit(invoice,bad):
    req,job=invoice
    prepare(req,job)
    row=edit_packet(req,job,None,**bad)
    assert row["issues"] and not row["can_stage"] and not row["verify_lines"],row
    for check in (True,False):
        with pytest.raises(HTTPException):stage(req,row,check)
    assert not req.app.state.documents_store.list_indexed_documents()


@pytest.mark.parametrize("issue",[
    "Confirm reported part and quantity · UNKNOWN",
    "Confirm one $25 miscellaneous parts charge for the small supplies. · screws",
    "Check quantities and enter the actual material charge. · fasteners",
    "Reported hours differ", "Supplier pricing · pending", "Missing time or technician", "Unknown alert"
])
def test_card_can_never_dismiss_other_reviews(invoice,issue):
    req,job=invoice
    prepare(req,job)
    row=edit_packet(req,job,issue)
    assert not row["verify_lines"] and not row["can_stage"]
    with pytest.raises(HTTPException):stage(req,row,True)
    assert not req.app.state.documents_store.list_indexed_documents()


def test_account_terms_change_needs_new_review(invoice):
    req,job=invoice
    account=req.app.state.crm_store.list_customers()[0]
    req.app.state.crm_store.list_customers=lambda:[account]
    draft=prepare(req,job)
    account["payment_terms"]="Net 60"
    with pytest.raises(HTTPException):stage(req,draft)
    row=current(req,job)
    assert not row["can_stage"] and row["invoice_summary"]["terms"]==draft["invoice_summary"]["terms"]
    assert any("terms changed" in msg for msg in row["issues"])
    board.save(req,"invoice",job["id"],row["revision"],dict(terms="Net 60"),True)
    updated=current(req,job)
    assert updated["can_stage"] and updated["invoice_summary"]["terms"]=="Net 60"
    stage(req,updated)


def test_changed_job_tax_needs_new_review(invoice):
    req,job=invoice
    draft=prepare(req,job)
    # Simulate a newly imported job rate. The normal calendar editor omits accounting fields.
    calendar=req.app.state.calendar_store.path
    data=json.loads(calendar.read_text())
    target=next(entry for entry in data["jobs"] if entry["id"]==job["id"])
    target["tax_rate"]=8.25
    calendar.write_text(json.dumps(data))
    with pytest.raises(HTTPException):stage(req,draft)
    row=current(req,job)
    assert not row["can_stage"] and any("sales tax changed" in issue for issue in row["issues"])
    board.save(req,"invoice",job["id"],row["revision"],dict(tax_rate=8.25),True)
    updated=current(req,job)
    assert updated["can_stage"] and updated["invoice_summary"]["tax_rate"]==8.25
    stage(req,updated)


@pytest.mark.parametrize("field",["tech","hybrid","lead","sdc"])
def test_no_field_or_wrong_workspace_access(invoice,field):
    req,job=invoice
    row=prepare(req,job)
    if field=="sdc":req.session["active_platform"]=field
    else:req.state.auth_role=field
    for action in [lambda:current(req,job),lambda:stage(req,row)]:
        with pytest.raises(HTTPException) as error:action()
        assert error.value.status_code==403
    assert not req.app.state.documents_store.list_indexed_documents()


def test_duplicate_clicks_create_one_invoice(invoice):
    req,job=invoice
    row=prepare(req,job)
    assert row["invoice_summary"]["tax"]=="0.00" and row["invoice_summary"]["terms"]=="Net 30"
    def try_stage(_):
        try:return stage(req,row)["number"]
        except HTTPException as exc:
            assert exc.status_code==409
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts=list(pool.map(try_stage,range(2)))
    number,=[item for item in attempts if item]
    doc,=req.app.state.documents_store.list_indexed_documents()
    assert doc["number"]==number


def test_confirmation_must_be_explicit_boolean():
    for value in ("true","yes",1):
        with pytest.raises(ValidationError):routes.BoardStage(revision="f"*64,verified_lines=value)


def test_exemption_and_custom_terms():
    for status in ("government","tribal"):
        summary=card.summary(dict(tax_rate=0,tax_exemption=status,terms="Custom",items=[dict(rate=40,qty=2)]))
        assert summary["amount"]=="80.00" and summary["tax"]=="0.00" and summary["exemption"]==status
        assert not summary["due_date"]
