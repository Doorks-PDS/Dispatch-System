"""Only office roles can create proposals and review historical technician drafts.

Never performs network calls or edits production data.
"""
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import moses_pds_document_email as delivery
from app.routers import documents


def context(tmp_path, role='tech', kind='estimate'):
    folder=tmp_path/'documents'; folder.mkdir()
    number='RE00077' if kind=='estimate' else 'JS00077'
    (folder/(number+'.pdf')).write_bytes(b'%PDF-1.5\nreview-only sample')
    doc={'type':kind,'number':number,'filename':number+'.pdf','job_id':'job-A',
         'job_number':'1126-77','customer':'Review Test Company'}
    job={'id':'job-A','job_number':'1126-77','customer':'Review Test Company',
         'status':'Quote' if kind=='estimate' else 'Complete','contact_email':'customer@example.com'}
    class Jobs:
        def list_jobs(self):return [job]
        def get_job(self,id):return job if id==job['id'] else None
        def update_job(self,id,updates):job.update(updates);return job
    req=SimpleNamespace(state=SimpleNamespace(auth_role=role,auth_user={'id':role}),
        session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(
            data_dir=tmp_path,documents_store=SimpleNamespace(dir=folder,list_documents=lambda:[doc]),
            calendar_store=Jobs(),require_key=lambda key, request=None:req.state.auth_role)))
    return req,job,doc


def mail_identity(*args):
    return {'issues':[],'from':'NoReply@prioritydoors.com',
            'reply_to':'Estimates@prioritydoors.com','cc':''}


def historical_review(request, kind, number, recipients=None):
    """Seed an existing technician request in the saved ledger using a valid PDF snapshot."""
    proposal=delivery.propose(request,kind,number,recipients)['proposal']
    path=delivery._file(request)
    rows=delivery._load(path)
    prior=next(r for r in rows if r['id']==proposal['id'])
    prior.update(requested_role='tech',requested_by='tech')
    delivery._save(path,rows)
    return delivery._public(prior)


@pytest.mark.parametrize('role', ['tech','lead','hybrid'])
@pytest.mark.parametrize('kind', ['estimate','invoice'])
def test_field_cannot_preview_prepare_or_approve_financial_email(tmp_path, monkeypatch, role, kind):
    req,job,doc=context(tmp_path,role=role,kind=kind)
    monkeypatch.setattr(delivery,'identity',mail_identity)
    number=doc['number']
    before=dict(job)
    for action in (delivery.preview,delivery.propose,delivery.history):
        with pytest.raises(HTTPException) as exc:
            action(req,kind,number)
        assert exc.value.status_code==403
    assert not delivery._file(req).exists()
    for doc_type, action in (('purchase_order','create'), (kind,'create'), (kind,'edit')):
        with pytest.raises(HTTPException) as exc:
            documents._document_permission(req, None, doc_type, action)
        assert exc.value.status_code==403
    assert job == before


@pytest.mark.parametrize('role', ['tech','lead','hybrid'])
def test_historical_tech_drafts_cannot_be_read_or_approved_by_field(tmp_path,monkeypatch,role):
    req,job,doc=context(tmp_path,role='office')
    monkeypatch.setattr(delivery,'identity',mail_identity)
    proposal=historical_review(req,'estimate',doc['number'])
    assert proposal['requested_role']=='tech' and proposal['requires_office_review']
    assert proposal['ready_label']=='Quote Ready'
    assert delivery.propose(req,'estimate',doc['number'])['proposal']['id']==proposal['id']
    before=delivery._file(req).read_bytes()
    req.state.auth_role=role
    req.state.auth_user={'id':role}
    for action,args in ((delivery.review_queue,()),(delivery.decide,(proposal['id'],True)),
                        (delivery.decide,(proposal['id'],False))):
        with pytest.raises(HTTPException) as exc:
            action(req,*args)
        assert exc.value.status_code==403
    assert delivery._file(req).read_bytes()==before and job['status']=='Quote'


def test_office_review_and_send_via_existing_resend(tmp_path,monkeypatch):
    from app.services import moses_email_transport
    req,job,doc=context(tmp_path,role="office_admin")
    monkeypatch.setattr(delivery,'identity',mail_identity)
    pid=historical_review(req,'estimate',doc['number'])['id']
    req.state.auth_role='office';req.state.auth_user={'id':'office'}
    queue=delivery.review_queue(req)
    assert queue['count']==1 and queue['items'][0]['number']==doc['number']
    seen=[]
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setattr(moses_email_transport,'ready',lambda sender:seen.append(('ready',sender)))
    monkeypatch.setattr(moses_email_transport,'send_resend_attachment',lambda *a,**kw:seen.append(('send',a[0]['to'])) or 'resend-1')
    result=delivery.decide(req,pid,True)
    assert result['state']=='sent' and result['sent']
    assert seen[1]==('send','customer@example.com')
    assert job['status']=='Quote'
    assert delivery.review_queue(req)['count']==0


def test_edit_after_review_makes_request_stale_no_send(tmp_path,monkeypatch):
    from app.services import moses_email_transport
    req,job,doc=context(tmp_path,role='office',kind='invoice')
    monkeypatch.setattr(delivery,'identity',mail_identity)
    pid=historical_review(req,'invoice',doc['number'])['id']
    assert delivery.review_queue is not None
    req.state.auth_role='office_admin';req.state.auth_user={'id':'admin'}
    assert delivery.review_queue(req)['items'][0]['ready_label']=='Invoice Ready'
    (req.app.state.documents_store.dir/(doc['number']+'.pdf')).write_bytes(b'%PDF-1.6\nchanged')
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setattr(moses_email_transport,'send_resend_attachment',lambda *a,**kw:pytest.fail('Must not send a modified PDF'))
    with pytest.raises(HTTPException) as exc:delivery.decide(req,pid,True)
    assert exc.value.status_code==409
    assert job['status']=='Complete'


def test_ui_has_ready_for_review_not_technician_po():
    root=Path(__file__).resolve().parents[1]
    js=(root/'static/app.js').read_text()
    center=(root/'static/moses_action_center.js').read_text()
    assert 'Submit for Office Review' in js
    assert 'if(preview.send_enabled===false && preview.requires_office_review !== true)' in js
    assert "if (technicianReview)" in js
    assert "'__REVIEW__'" in js
    assert "['review','Ready for Review']" in js
    assert 'moses-open-pds-document-review' in center
    assert 'Tech' not in center or 'purchase order' not in center.lower()
