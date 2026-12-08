import pytest
from fastapi import HTTPException

from app.services import pds_moses_batch as board
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def test_remove_only_current_set_aside_working_copy(invoice):
    request,job=invoice
    ident=job["id"]
    row=lambda:next(r for r in board.rows(request) if r["job_id"]==ident and r["kind"]=="invoice")
    packet=board.prepare(request,"invoice",ident,row()["revision"])
    with pytest.raises(HTTPException):board.change_draft(request,"invoice",ident,row()["revision"],"remove")
    original=row()["revision"]
    board.change_draft(request,"invoice",ident,original,"defer")
    with pytest.raises(HTTPException):board.change_draft(request,"invoice",ident,original,"remove")
    board.change_draft(request,"invoice",ident,row()["revision"],"remove")
    assert row()["bucket"]=="To prepare" and not board.rows(request,True)
    archived=list((board.packet_path(request,ident,"invoice").parent/"removed").glob("*.json"))
    assert len(archived)==1 and board.read_packet(archived[0])["save_key"]==packet["save_key"]
    assert request.app.state.calendar_store.get_job(ident)["completion_forms"]
    assert not request.app.state.documents_store.list_indexed_documents()
    assert board.prepare(request,"invoice",ident,row()["revision"])["save_key"]!=packet["save_key"]


def test_explicit_estimate_conversion_checks_identity_revision_and_preserves_prices(invoice):
    request,job=invoice
    store=request.app.state.documents_store
    def estimate(ident,number):
        return store.create_pdf("estimate",dict(job_id=ident,job_number=job["job_number"],customer=job["customer"],
            number=number,work="Proposal Includes - Rear entry repair",terms="Net 30",tax_rate=7.75,
            items=[dict(description="Door service",qty=3,rate=78,kind="labor",taxable=False)]))
    foreign=estimate("another-job","RE00730")
    source=estimate(job["id"],"RE00731")
    def row():return next(r for r in board.rows(request) if r["kind"]=="invoice")
    def convert(number,revision):return board.prepare(request,"invoice",job["id"],revision,number)
    with pytest.raises(HTTPException):convert(foreign["number"],row()["revision"])
    old=row()["revision"]
    index=store._load()
    next(doc for doc in index["items"] if doc["number"]==source["number"])["items"][0]["rate"]=83
    store._save(index)
    with pytest.raises(HTTPException):convert(source["number"],old)
    editor=convert(source["number"],row()["revision"])["editor"]
    assert editor["source_estimate_number"]==source["number"] and len(editor["items"])==1
    assert (editor["items"][0]["qty"],editor["items"][0]["rate"],editor["terms"])==(3,83,"Net 30")
    assert len(store.list_indexed_documents())==2
    index=store._load()
    next(doc for doc in index["items"] if doc["number"]==source["number"])["items"][0]["qty"]=4
    store._save(index)
    assert not row()["email_ready"] and any("source estimate changed" in v for v in row()["issues"])
