from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.services import pds_native_receivables as ar, pds_invoice_tracker as tracker
from app.services import pds_desktop_references, pds_qbwc, moses_email_transport as transport


def test_imported_reminder_and_office_payment(tmp_path, monkeypatch):
    now=datetime.now(timezone.utc)
    today=now.astimezone(ar.PACIFIC).date()
    customer=dict(id='local1', company_name='Sample customer', invoice_email='billing@example.test')
    record=dict(username='desk',file='example.qbw',company='Company',verified_at='yes',origin='test')
    scope=ar.directory.company_scope(record)
    crm=SimpleNamespace(list_customers=lambda:[customer])
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path,crm_store=crm)),
                        state=SimpleNamespace(auth_user=dict(username='tester')))
    imported=dict(txn='remote1',customer_list_id='remote-customer',qb_number='123',total='75.00',balance='50.00',
                  invoice_date=str(today-timedelta(days=30)),due=str(today),as_of=now.isoformat(),customer='Sample customer')
    monkeypatch.setattr(ar,'tickets',lambda *_:[dict(imported)])
    monkeypatch.setattr(pds_desktop_references,'profile',lambda _:record)
    monkeypatch.setattr(pds_qbwc,'_origin',lambda:'test')
    with ar.directory.connection(req) as db:
        db.execute("INSERT INTO links VALUES(?,?,?,?,?,?)",(scope,'customers','local1','remote-customer','tester','today'))
    tracker.qb._save(pds_qbwc._path(req),dict(version=1,items=record))
    tracker.configure(req,record,True)
    row,=tracker.imported_rows(req,record)
    number=row['number']
    assert row['customer_id']=='local1' and not row['customer_enabled'] and row['due_in']==0
    tracker.customer_policy(req,'local1',True)
    tracker.mark_paid(req,number,True)
    assert tracker.imported_rows(req,record)[0]['closed']
    tracker.mark_paid(req,number,False)
    sent=[]
    monkeypatch.setattr(transport,'ready',lambda *_:None)
    def deliver(message,**kwargs):
        sent.append(message)
        return 'fixture'
    monkeypatch.setattr(transport,'send_resend',deliver)
    tracker.pause_invoice(req,number,True)
    tracker.send_imported_due(req,scope,number)
    assert not sent
    tracker.pause_invoice(req,number,False)
    tracker.send_imported_due(req,scope,number)
    tracker.send_imported_due(req,scope,number)
    assert len(sent)==1 and sent[0]['to']==['billing@example.test'] and '$50.00' in sent[0]['text']
    assert 'attached' not in sent[0]['text'] and 'QuickBooks invoice #123' in sent[0]['text']
    refreshed,=tracker.imported_rows(req,record)
    assert len(refreshed['payment_history'])==2 and refreshed['history'][0]['state']=='Accepted'
    imported['as_of']=(now-timedelta(days=2)).isoformat()
    with pytest.raises(HTTPException):
        tracker.check_imported_reminder(tracker.imported_rows(req,record)[0])
