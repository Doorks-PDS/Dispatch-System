import base64
from datetime import datetime
import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center
from app.services import pds_business_mail as mail
from test_moses_center_741 import row,decide
from test_pds_business_mail_630 import office
from test_pds_conversation_615 import ctx


def test_approved_lead_estimate_and_provider_receipt(office,monkeypatch):
    req,out=office
    from app.services.crm_store import CRMStore
    req.app.state.crm_store=CRMStore(req.app.state.project_root)
    req.state.auth_user['email']='reviewer@example.test'
    ticket=row(req,subject='Glass door quote',body='Please quote the closer at 25 Test Road.',sender='mario@example.test')
    ticket=decide(req,ticket,'Approve lead',kind=ticket['kind'],customer='Sample',address='25 Test Road')
    ticket=decide(req,ticket,'Draft reply')
    draft=mail.load(req,ticket['reply_id'])
    store=req.app.state.documents_store
    other=store.create_pdf('estimate',dict(customer='Other'))
    doc=store.create_pdf('estimate',dict(job_id=ticket['job_id'],customer='Sample'))
    def attach(file,version):
        return center.attach_estimate(req,ticket['id'],center.AttachEstimate(version=version,filename=file))
    with pytest.raises(HTTPException,match='linked'):attach(other['filename'],draft['version'])
    draft=attach(doc['filename'],draft['version'])
    class Morning(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,12,11,8,0,tzinfo=tz)
    monkeypatch.setattr(center,'datetime',Morning)
    assert center.morning_review(req)['replies']==1
    path=store.dir/doc['filename']
    path.write_bytes(path.read_bytes()+b'\n')
    with pytest.raises(HTTPException,match='changed'):mail.submit(req,draft['id'],draft['version'])
    draft=attach(doc['filename'],draft['version'])
    assert not out
    for _ in range(2):
        assert mail.submit(req,draft['id'],draft['version'])['status']=='submitted'
    sent,=out
    assert set(sent['cc'])=={'reviewer@example.test','estimates@prioritydoors.com','reception@prioritydoors.com'} and sent['to']==['mario@example.test']
    assert sent['reply_to']=='moses@prioritydoors.com' and doc['number'] in sent['text']
    assert base64.b64decode(sent['attachments'][0]['content'])==path.read_bytes()
    from app.services import moses_pds_document_email as delivery
    receipt, = delivery.history(req,'estimate',doc['number'])
    assert receipt['sent'] and receipt['provider_message_id'] and receipt['job_id']==ticket['job_id']
    assert req.app.state.calendar_store.get_job(ticket['job_id'])['status']=='Quote Sent'
