"""Keep edited terms visible while Desktop and the customer still have older copies."""
from datetime import datetime, timezone
import pytest
from fastapi import HTTPException

from app.routers import documents
from app.services import pds_desktop_invoice_terms as desktop, pds_invoice_tracker as tracker
from app.services import pds_receivable_terms as terms
from test_pds_conversation_615 import ctx
from test_pds_billing_board_725 import invoice


def original(req):
    return documents.create_invoice(req,documents.DocCreate(customer="Door Service Test",
        work="Replaced closer.", date="2026-12-12", terms="Due on Receipt"),None)["doc"]


def change(req, first, term):
    return documents.update_document(req,first['filename'],documents.DocCreate(
        customer=first["customer"],type="invoice",work=first['work'],date=first['date'],
        number=first['number'],terms=term,expected_updated_at=first['updated_at']),None)


@pytest.mark.parametrize("role,should_queue", [("office_admin",True),("office",False)])
def test_pds_edit_queues_only_an_admin_terms_change(invoice, monkeypatch,role,should_queue):
    req,_=invoice
    doc=original(req)
    calls=[]
    def queue(request,number,**kw):
        calls.append((number,kw))
        return dict(state="queued",message="Ready")
    monkeypatch.setattr(desktop,"queue",queue)
    req.state.auth_role=role
    response=change(req,doc,"Net 45")
    assert response["doc"]["due_date"]=="2027-01-26"
    assert response["terms_sync"]["state"]==("queued" if should_queue else "review")
    assert bool(calls)==should_queue
    if calls:
        number,args=calls[0]
        assert number==doc["number"] and args["before"]["terms"]=="Due on Receipt"
        assert args["expected_terms"]=="Net 45" and args["expected_due"]=="2027-01-26"
    change(req,response["doc"],"Net 45")
    assert len(calls)==int(should_queue)


def test_invoice_edit_preserves_local_success_when_link_cannot_be_verified(invoice,monkeypatch):
    req,_=invoice
    def refuse(*args,**kwargs):
        raise HTTPException(409,"Review the original invoice.")
    monkeypatch.setattr(desktop,'queue',refuse)
    response=change(req,original(req),"Net 30")
    assert response['terms_sync']==dict(state="review",message="Review the original invoice.")
    assert response['doc']['due_date']=='2027-01-11'
    received=change(req,response["doc"],'Progress billing')
    assert 'due_date' not in req.app.state.documents_store.get_document(received["doc"]["filename"])


def test_ar_uses_current_revision_until_both_copies_match(invoice):
    req,_=invoice
    doc=change(req,original(req),'Net 45')['doc']
    number=doc["number"]
    actions=[]
    now=datetime(2026,12,20,16,tzinfo=timezone.utc)
    header=dict(terms="Due on receipt",due="2026-12-12",balance="210.00",total="210.00",
                qb_number="194",as_of=now.isoformat())
    def send(due):
        actions.append(dict(completed_at=now.isoformat(),snapshot=dict(due_date=due,
                       to_recipients=["ap@example.test"])))
    def read():
        return tracker.evaluate(req,{},number,actions,{},now,{}, {number:dict(desktop_header=header)}, {})
    send(header['due'])
    r,day=read()
    assert r['terms']=='Net 45' and r['due']=='2027-01-26' and r['due_in']==37
    assert r['terms_mismatch'] and r['terms_review'] and r['reissue_required'] and not day
    with pytest.raises(HTTPException,match='reissue'):
        tracker.check_manual_reminder(r)
    header.update(terms='Net45',due=r['due'])
    assert read()[0]['reissue_required']
    send(header['due'])
    r,_=read()
    assert not r.get('terms_review') and r['due']==header['due']
    header.update(balance='0.00',due='2026-12-12')
    r,day=read()
    assert r['closed'] and not day


@pytest.mark.parametrize('state', ['issued','queued','stopped','review','synced'])
def test_queued_correction_is_not_a_confirmed_receipt(state):
    row=dict(terms='Net 30',due='2027-01-11',qb_number='445')
    terms.reconcile(row,dict(terms_sync=dict(state=state,terms='Net 30',due_date=row['due'])),False,False)
    assert bool(row.get('terms_review'))==(state!='synced')
    assert bool(row.get('terms_can_sync'))==(state in ('review','stopped'))
