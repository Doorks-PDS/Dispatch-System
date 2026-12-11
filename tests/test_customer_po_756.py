from types import SimpleNamespace
from io import BytesIO
import pytest
from fastapi import HTTPException
from reportlab.pdfgen.canvas import Canvas
from app.routers import pds_moses_center as center
from app.services.calendar_store import CalendarStore


@pytest.fixture
def req(tmp_path):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path,calendar_store=CalendarStore(tmp_path))),
        state=SimpleNamespace(auth_user={'id':'office','name':'Office'},auth_role='office_admin'),session={'active_platform':'pds','pds_center_pin_user':['office','office_admin']})


def ticket(req):
    pdf=BytesIO()
    c=Canvas(pdf);c.drawString(72,700,'Purchase Order # EX-8100');c.save()
    msg=center.Input(subject='FW: Authorization for the door repair',body='Please proceed with your estimate.\nJobsite: 123 Test Road',sender='office@example.test')
    key=center.store(req,msg,'fixture',[('PO.pdf',pdf.getvalue())],auto_route=True)
    row,=center.index(req)['items']
    assert row['kind']=='Customer purchase order' and row['po_number']=='EX-8100'
    return center.review(req,key,center.Decision(**{**row,'customer':'Example Customer','action':'Approve routing'}))


@pytest.mark.parametrize('existing',[True,False])
def test_customer_po_approval(req,existing):
    row=ticket(req)
    store=req.app.state.calendar_store
    job=store.create_job({'date':'2026-12-11','customer':'Example Customer','address':'123 Test Road','job_number':'1226-11','status':'Scheduled','estimate_number':'RE00011'}) if existing else None
    if existing:
        for query in ['1226-11','example road','RE00011']:
            assert center.search_po_jobs(req,query)['items'][0]['id']==job['id']
        store.update_job(job['id'],{'po_number':'KEEP'})
        with pytest.raises(HTTPException,match='KEEP'):
            center.approve_customer_po(req,row['id'],center.CustomerPO(version=row['version'],job_id=job['id'],po_number=row['po_number']))
        store.update_job(job['id'],{'po_number':''})
    payload=center.CustomerPO(version=row['version'],po_number=row['po_number'],job_id=job['id'] if job else '')
    approved=center.approve_customer_po(req,row['id'],payload)
    saved,=store.list_jobs()
    assert saved['id']==approved['job_id'] and saved['po_number']=='EX-8100' and saved['customer_po_confirmed']
    assert len(saved['attachments'])==1 and approved['state']=='Approved'
    if existing:
        assert saved['status']==job['status'] and saved['date']==job['date'] and saved['estimate_number']=='RE00011'
    with pytest.raises(HTTPException):center.approve_customer_po(req,row['id'],payload)
    assert len(store.list_jobs())==1


@pytest.mark.parametrize('subject,expected',[('Shipping confirmation for PO #8100','Shipment'),('Order confirmation for PO #8100','Order confirmation'),('Payment status for PO #8100','Payment inquiry'),('Invoice #100 for PO #8100','Supplier bill'),('Can you quote this door?','Estimate request')])
def test_other_mail(subject,expected):
    data=center.Input(lane='Accounting' if expected=='Supplier bill' else 'Reception',subject=subject,sender='office@example.test',body='Please see attached.')
    assert center.classify(data,'')['kind']==expected
