import pytest
from fastapi import HTTPException
from app.services import moses_pds_document_email as delivery, pds_mail_routing as routing
from app.services.document_approvals_store import DocumentApprovalsStore
from app.services.pds_visit_slot import open_work_bucket
from app.routers import pds_moses_center as center
from test_pds_conversation_615 import ctx


def received(req, number, sender, body='Approved'):
    source=sender+body+number
    message=center.Input(subject='Re: Estimate #'+number+' - Sample',sender=sender,body=body)
    ident=center.store(req,message,source,auto_route=True)
    row=next(r for r in center.index(req)['items'] if r['id']==ident)
    return center.review(req,ident,center.Decision(**{**row,'action':'Approve routing'}))


@pytest.mark.parametrize('linked',[True,False])
def test_review_signed_estimate_reply_before_open_work(ctx,monkeypatch,linked):
    req,_=ctx
    state=req.app.state
    state.document_approvals_store=DocumentApprovalsStore(state.data_dir)
    req.state.auth_user['email']='office@example.test'
    req.state.auth_role='office_admin'
    job=state.calendar_store.create_job(dict(kind='dispatch',status='Quote Sent',customer='Sample',date='2026-12-01',address='10 Sample St',email='buyer@example.test')) if linked else {}
    doc=state.documents_store.create_pdf('estimate',dict(customer='Sample',address='10 Sample St',job_id=job.get('id',''),work='Replace the door closer.'))
    num=doc['number']
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setenv('MOSES_EMAIL_PROVIDER','resend')
    monkeypatch.setenv('RESEND_API_KEY','re_test_only')
    monkeypatch.setattr('app.services.moses_email_transport.send_resend_attachment',lambda *_args,**_kwargs:'fake-id')
    proposal=delivery.propose(req,'estimate',num,{'to':'buyer@example.test'})['proposal']
    assert proposal['from']==proposal['reply_to']==routing.MOSES
    assert set(proposal['cc_recipients'])=={'estimates@prioritydoors.com','office@example.test'}
    assert 'Approved '+num in proposal['text']
    assert delivery.decide(req,proposal['id'],True)['sent']
    row=received(req,num,'buyer@example.test')
    assert row['kind']=='Estimate approval' and row['lane']=='Estimates'
    plan=center.preview_estimate_approval(req,row['id'])
    count=len(state.calendar_store.list_jobs())
    assert not state.document_approvals_store.get_all()['items']
    payload=center.ApprovalReview(version=row['version'],fingerprint=plan['fingerprint'])
    approved=center.record_estimate_approval(req,row['id'],payload)
    saved=state.calendar_store.get_job(approved['job_id'])
    assert saved['approved'] and open_work_bucket(saved)=='dispatch'
    if linked:assert saved['id']==job['id']
    assert state.document_approvals_store.get_all()['items']['estimate:'+num]['approved']
    with pytest.raises(HTTPException):center.record_estimate_approval(req,row['id'],payload)
    assert len(state.calendar_store.list_jobs())==count+int(not linked)
    bad=received(req,num,'different@example.test')
    with pytest.raises(HTTPException,match='recipient'):center.preview_estimate_approval(req,bad['id'])
    another=received(req,num,'buyer@example.test','Please proceed')
    (state.documents_store.dir/doc['filename']).write_bytes(b'%PDF-edited')
    with pytest.raises(HTTPException,match='revision'):center.preview_estimate_approval(req,another['id'])


@pytest.mark.parametrize('text',[
    'Not approved','Approved if you can deliver tomorrow','Approved\nThanks, but only for the first line.',
    'I have a question.\nFrom: Office\nTo approve this estimate, reply “Approved RE00100”.',
    'Approved RE00101','Please revise the price.'])
def test_replies_requiring_clarification(text):
    item=center.classify(center.Input(subject='Re: Estimate #RE00100',sender='buyer@example.test',body=text),'')
    assert item['kind']!='Estimate approval'


def test_invoice_and_po_reply_routing():
    for subject,dest in [('Re: Invoice #JS00052','Invoices'),('Re: Purchase Order 100','Purchase orders')]:
        r=center.classify(center.Input(subject=subject,sender='buyer@example.test',body='When is this due?'),'')
        assert center.destination(r['kind'])==dest
