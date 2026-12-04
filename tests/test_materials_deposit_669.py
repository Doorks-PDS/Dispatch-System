from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import pytest
from fastapi import HTTPException

from app.routers.documents import create_invoice, DocCreate, remaining_lines
from app.services import pds_desktop_masters as masters, pds_desktop_numbers as numbers
from app.services.moses_pds_document_email import _sync_sent_document_status
from app.services.pds_materials_deposit import draft, apply_payment
from test_pds_conversation_615 import ctx


def test_deposit_lifecycle(ctx, monkeypatch):
    req, job = ctx
    store = req.app.state.documents_store
    calendar = req.app.state.calendar_store
    job = calendar.update_job(job['id'], {'status': 'Quote'})
    lines = [dict(code=code, kind=kind, qty=2, rate=100, taxable=tax) for code, kind, tax in
             [('LOCK', 'part', True), ('FREIGHT', 'fee', False), ('LABOR', 'labor', False), ('TRIP', 'trip', False)]]
    source = dict(items=lines, tax_rate=7.75, customer=job['customer'], customer_id='crm1',
                  job_id=job['id'], job_number=job['job_number'], terms='100% material deposit')
    estimate = store.create_pdf('estimate',source)['number']
    preview = draft(req,estimate)
    assert preview['total']=='415.50' and preview['tax']=='15.50'
    with pytest.raises(HTTPException): draft(req,estimate,'stale')
    with ThreadPoolExecutor(4) as pool:
        receipts=list(pool.map(lambda _:draft(req,estimate,preview['digest']),range(4)))
    assert len({r['saved_number'] for r in receipts})==1
    number=receipts[0]['saved_number']
    doc=store.get_document(number+'.pdf')
    assert doc['items']==lines[:2] and doc['invoice_purpose']=='materials_deposit'
    assert estimate in doc['work'] and 'coordinate scheduling' in doc['work']
    assert calendar.get_job(job['id'])['status']==job['status']
    snap=dict(kind='invoice', invoice_purpose='materials_deposit', number=number,job_id=job['id'],job_number=job['job_number'])
    assert _sync_sent_document_status(req,snap)=='Quote Sent'
    assert remaining_lines(req,estimate)['items']==lines[2:]
    with pytest.raises(HTTPException):
        create_invoice(req,DocCreate(**source,source_estimate_number=estimate))
    monkeypatch.setattr(masters,'confirmed_ref',lambda *args:{'source_hash':numbers.source_hash('invoice',doc),'quickbooks_record_id':'txn'})
    row=dict(number=number,txn='txn',customer='crm1',balance='0.00',payments=[])
    for changes in ({},{'payments':[{'amount':'200.00'}]},{'customer':'other','payments':[{'amount':'415.50'}]}):
        apply_payment(req,{},dict(row,**changes))
        assert calendar.get_job(job['id'])['status']=='Quote Sent'
    row['payments']=[{'amount':'215.50'},{'amount':'200.00'}]
    apply_payment(req,{},row)
    assert calendar.get_job(job['id'])['status']=='Parts on Order'
    calendar.update_job(job['id'],{'status':'Scheduled'})
    apply_payment(req,{},row)
    assert _sync_sent_document_status(req,snap)=='Scheduled'
    assert create_invoice(req,DocCreate(**dict(source,items=lines[2:]),source_estimate_number=estimate))['ok']


def test_no_materials_and_other_terms(ctx):
    req,_=ctx
    store=req.app.state.documents_store
    for terms in ('Net 30','100% materials deposit'):
        s=store.create_pdf('estimate',{'terms':terms,'items':[{'code':'LABOR','kind':'part','qty':1,'rate':100}]})
        with pytest.raises(HTTPException):draft(req,s['number'])
