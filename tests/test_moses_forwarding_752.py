from datetime import datetime
import json

from app.routers import pds_moses_center as center
from test_moses_center_741 import ctx, decide


def office(req):
    req.session['pds_center_pin_user']=[str(req.state.auth_user['id']),'office_admin']
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'


def test_forwarded_order_attachment_requires_approval(ctx):
    from io import BytesIO
    from reportlab.pdfgen.canvas import Canvas
    req,_=ctx
    office(req)
    pdf=BytesIO()
    page=Canvas(pdf)
    for n in range(6):
        page.drawString(100,750,'Terms for invoice and payment')
        page.showPage()
    for i,line in enumerate(['Work order #WO-1009','Customer: Example Dining','Service address: 101 Main St',
                             'Requested work: Repair the front entry','Site contact: Sam','PO: A-409']):
        page.drawString(100,750-20*i,line)
    page.save()
    msg=center.Input(sender='Dispatcher <office@example.test>',subject='FW: Work order',body='From: Facilities <service@customer.example>\nSubject: Work order')
    ident=center.store(req,msg,'forwarded-sample',[('order.pdf',pdf.getvalue())],auto_route=True)
    row,=center.index(req)['items']
    assert row['id']==ident and row['routing_pending'] and not row['job_id']
    assert (row['kind'],row['customer'],row['contact'],row['scope'])==('Service request','Example Dining','service@customer.example','Repair the front entry')
    job=decide(req,decide(req,row,'Approve routing'),'Approve job')
    saved=req.app.state.calendar_store.get_job(job['job_id'])
    assert saved['po_number']=='A-409' and 'WO-1009' in saved['office_notes'] and saved['attachments']


def test_confirmation_without_tracking(ctx):
    req,_=ctx
    office(req)
    req.session['accounting_pin_user']=req.state.auth_user['id']
    path=req.app.state.data_dir/'pds_purchase_orders'
    path.mkdir(exist_ok=True)
    file=path/'records.json'
    original=json.dumps([dict(id='test-po',po_number='00008',vendor='Example',status='Ordered',tracking_number='previous')])
    file.write_text(original)
    msg=center.Input(sender='supplier@example.test',subject='Order confirmation',body='PO 00008')
    ident=center.store(req,msg,'confirmation',auto_route=True)
    row=decide(req,center.index(req)['items'][0],'Approve routing')
    saved=center.record_tracking(req,ident,center.TrackingReview(version=row['version'],order_id='test-po'))
    assert saved['po_number']=='00008' and saved['state']=='Approved' and file.read_text()==original


def test_morning_counts_zero_once_daily(ctx,monkeypatch):
    req,_=ctx
    office(req)
    class Clock(datetime):
        hour_value=7
        @classmethod
        def now(cls,tz=None):return datetime(2026,12,11,cls.hour_value,tzinfo=tz)
    monkeypatch.setattr(center,'datetime',Clock)
    assert center.morning_review(req)=={'show':False}
    Clock.hour_value=8
    assert center.morning_review(req)=={'show':True,'inquiries':0,'awaiting_review':0,'queues':dict.fromkeys(('Inquiries','Reception','Accounting','Parts & shipping','Spam'),0),'details':{},'replies':0}
    assert center.morning_review(req)=={'show':False}


def test_assigned_tech_can_submit_revision_once(ctx,monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app.routers import doorks_assistant as assistant
    req,job=ctx
    req.state.auth_role='tech'
    req.state.auth_user={'id':'u-d','name':'Drew Hill'}
    doc=dict(type='estimate',filename='fixture.pdf',number='RE00752',job_id=job['id'],customer='Example Co')
    monkeypatch.setattr(req.app.state.documents_store,'list_documents',lambda:[doc])
    payload=assistant.FieldEstimateRequest(filename=doc['filename'],instruction='Swap the closer for C300.')
    first=assistant.request_estimate_revision(payload,req)
    assert assistant.request_estimate_revision(payload,req)==first
    req.state.auth_user={'id':'unassigned','name':'Other'}
    with pytest.raises(HTTPException) as error:assistant.request_estimate_revision(payload,req)
    assert error.value.status_code==403
    office(req)
    row,=center.index(req)['items']
    assert row['revision_filename']==doc['filename'] and row['scope']==payload.instruction and row['state']=='Review'
