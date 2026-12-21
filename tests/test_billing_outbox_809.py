"""Challenge the review boundary using real PDFs and the PDS send ledger, no live requests."""
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
import json
import pytest
from fastapi import HTTPException
from pypdf import PdfReader

from app.services import pds_moses_batch as board, pds_billing_outbox as outbox
from app.services import moses_email_transport as transport
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


@pytest.fixture
def ready(invoice,monkeypatch):
    req,job=invoice
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM','office@example.test')
    monkeypatch.setattr(transport,'ready',lambda *_:None)
    captured=[]
    def capture(msg,pdf,filename,*args,**kw):
        text=' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)
        captured.append((msg,filename,text,kw['idempotency_key']))
        return 'accepted-'+str(len(captured))
    monkeypatch.setattr(transport,'send_resend_attachment',capture)
    req.app.state.crm_store.list_contacts=lambda:[]
    people=req.app.state.crm_store.list_customers()
    req.app.state.crm_store.list_customers=lambda:people
    first=next(r for r in board.rows(req) if r['job_id']==job['id'])
    board.prepare(req,'invoice',job['id'],first['revision'])
    return req,job,people,captured


def review(req,job,**kw):
    row=next(r for r in board.rows(req) if r['job_id']==job['id'])
    return outbox.review(req,row['kind'],row['job_id'],row['number'],row['revision'],**kw)


def approve(req,review,approval=True):
    return outbox.approve(req,review['kind'],review['job_id'],review['number'],review['revision'],approval)


def test_working_invoice_sends_once_and_only_after_a_review(ready,monkeypatch):
    req,job,people,captured=ready
    monkeypatch.setattr(board,'qb_link',lambda *_:None)
    first=review(req,job)
    again=review(req,job)
    assert first==again and first['to']==['ap@example.test']
    assert not captured and not board.mail._load(board.mail._file(req))
    with pytest.raises(HTTPException):approve(req,first,False)
    assert not captured
    assert approve(req,first)['sent']
    with pytest.raises(HTTPException):approve(req,again)
    assert len(captured)==1 and captured[0][0]['to']=='ap@example.test'
    assert first['filename']==captured[0][1] and first['number'] in captured[0][2]
    assert len(req.app.state.documents_store.list_indexed_documents())==1


def test_old_job_board_send_does_not_reuse_a_superseded_ap_email(ready):
    req,job,people,captured=ready
    row=next(r for r in board.rows(req) if r['job_id']==job['id'])
    old=board.email_review(req,'invoice',job['id'],'',row['revision'])
    people[0]['invoice_email']='corrected@example.test'
    with pytest.raises(HTTPException,match='recipients'):
        board.send(req,'invoice',job['id'],old['number'],old['id'],old['fingerprint'])
    assert not captured


@pytest.mark.parametrize('change',['to','cc','terms','tax','form','pdf','scope','wrong_job','wrong_type',
                                   'wrong_number','duplicate','archived','portal','uploaded','user','platform','role','disabled'])
def test_one_changed_fact_stops_the_reviewed_email(ready,monkeypatch,change):
    req,job,people,captured=ready
    current=review(req,job)
    crm=people[0]
    store=req.app.state.documents_store
    if change=='to':crm['invoice_email']='new@example.test'
    if change=='cc':crm['invoice_cc']='new@example.test'
    if change=='terms':crm['payment_terms']='Net 90'
    if change=='tax':
        # Calendar edits omit tax fields. Reproduce an imported rate change on disk.
        path=req.app.state.calendar_store.path
        data=json.loads(path.read_text())
        next(j for j in data['jobs'] if j['id']==job['id'])['tax_rate']=7.9
        path.write_text(json.dumps(data))
    if change=='form':req.app.state.calendar_store.update_job(job['id'],{'description':'Changed work'})
    if change=='pdf':
        with (store.dir/current['filename']).open('ab') as f:f.write(b'\n%changed')
    if change=='scope':store.update_document(current['filename'],{'work':'Changed work'})
    if change=='wrong_job':current['job_id']='xxx'
    if change=='wrong_type':current['kind']='estimate'
    if change=='wrong_number':current['number']='JS01234'
    if change=='duplicate':people.append(dict(crm))
    if change=='archived':crm['active']=False
    if change=='portal':monkeypatch.setattr(board.customer_delivery,'read',lambda _: {crm['id']:{'invoice':True}})
    if change=='uploaded':
        stamp=board.upload_status(req,'invoice',current['number'])['version']
        board.record_upload(req,'invoice',current['number'],stamp,True)
    if change=='user':req.state.auth_user={'id':'other'}
    if change=='platform':req.session['active_platform']='sdc'
    if change=='role':req.state.auth_role='tech'
    if change=='disabled':monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','false')
    with pytest.raises(HTTPException):approve(req,current)
    assert not captured


@pytest.mark.parametrize('address',['','wrong','one@example.test\nBcc: two@example.test'])
def test_missing_or_bad_billing_email_never_uses_technician_or_general_contact(ready,address):
    req,job,people,captured=ready
    people[0]['invoice_email']=address
    with pytest.raises(HTTPException):review(req,job)
    assert not captured and not req.app.state.documents_store.list_indexed_documents()


def test_unknown_transport_status_is_not_retried(ready,monkeypatch):
    req,job,people,captured=ready
    def unknown(*args,**kwargs):
        captured.append('ambiguous')
        raise TimeoutError()
    monkeypatch.setattr(transport,'send_resend_attachment',unknown)
    current=review(req,job)
    assert approve(req,current)['state']=='uncertain'
    with pytest.raises(HTTPException):approve(req,current)
    with pytest.raises(HTTPException):review(req,job)
    assert captured==['ambiguous']


def test_repeated_approval_collision_only_accepts_one_message(ready):
    req,job,people,captured=ready
    current=review(req,job)
    def submit(_):
        try:return approve(req,current)['sent']
        except HTTPException:return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(submit,[0,1]))==1
    assert len(captured)==1


def test_ap_changes_between_proposal_and_provider_lock(ready,monkeypatch):
    req,job,people,captured=ready
    current=review(req,job)
    decide=outbox.mail.decide
    def during_approval(*args,**kwargs):
        people[0]['invoice_email']='revised@example.test'
        return decide(*args,**kwargs)
    monkeypatch.setattr(outbox.mail,'decide',during_approval)
    with pytest.raises(HTTPException):approve(req,current)
    assert not captured


def test_unnumbered_estimate_uses_quote_contact_never_the_invoice_mailbox(ready):
    req,job,people,captured=ready
    store=req.app.state.calendar_store
    name='Estimate example'
    people.append(dict(id='buyer',company_name=name,email='buyer@example.test',invoice_email='invoices@example.test'))
    lead=store.create_job(dict(customer=name,date='2026-12-07',kind='dispatch',address='44 Example Drive'))
    jid=lead['id']
    store.update_job(jid,dict(customer_id='buyer',status='Quote'))
    def row():
        return next(r for r in board.rows(req) if r['job_id']==jid and r['kind']=='estimate')
    board.prepare(req,'estimate',jid,row()['revision'])
    with pytest.raises(HTTPException):review(req,lead)
    board.save(req,'estimate',jid,row()['revision'],dict(work='Proposal Includes - Adjust pivot.',tax_rate=8.25,
               terms='Net 30',completed_by='Office QA',items=[dict(code='LAB',description='Labor',
               qty=1,rate=100,kind='labor',taxable=False)]),True)
    current=review(req,lead)
    assert current['to']==['buyer@example.test'] and not captured
    assert approve(req,current)['sent']
    assert len(captured)==1 and captured[0][0]['to']=='buyer@example.test'
    assert current['filename'].startswith('RE') and current['filename']==captured[0][1]
