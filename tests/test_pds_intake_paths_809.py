"""Exercise office entry, signed deliveries and stale or conflicting links in separate stores."""
import asyncio
import io
import json

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile, FormData

from app.routers import pds_moses_center as center, pds_purchase_orders as orders, accounting_ledger as ledger, receipts
from app.services import pds_ticket_mail
from test_inbound_actions_798 import deliver, req, ctx
from test_pds_finance_intake_803 import FUEL, PAYMENT, PAYMENT_ROW
from test_mail_finance_776 import CSV, BILL


def case(request, ident):
    with center.database(request) as db:
        return json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])


def enter(req, subject, body, files=None, sender="Demo <desk@example.test>"):
    data=dict(subject=subject,body=body,sender=sender,lane='Reception')
    if files is None:
        result=center.manual(req,center.Input(**data))
    else:
        req.form=lambda **kw:Form(FormData([*data.items(),*[('files', UploadFile(io.BytesIO(raw),filename=name)) for name,raw in files]]))
        result=asyncio.run(center.upload_manual(req))
    return case(req,result['id'])


class Form:
    def __init__(self,data):self.data=data
    async def __aenter__(self):return self.data
    async def __aexit__(self,*args):await self.data.close()


@pytest.fixture
def desk(req):
    req.session['active_platform']='pds'
    job=req.app.state.calendar_store.list_jobs()[0]
    order=dict(id='demo',po_number='PO-00201',vendor='Valley Lumber',job_id=job['id'],status='Ordered',total='42.25')
    orders._write(orders._paths(req)[0],[order])
    return req,job,order


@pytest.mark.parametrize('path', ['manual','multipart','forwarded'])
@pytest.mark.parametrize('number', ['PO-00201','201'])
def test_confirmation_matches_across_entry_points(desk,monkeypatch,path,number):
    req,job,order=desk
    subject='Supplier order confirmation'
    body=f'Vendor: Valley Lumber\nThank you for your order.\nCustomer PO # {number}'
    row=(deliver(req,monkeypatch,subject,body) if path=='forwarded' else
         enter(req,subject,body,[] if path=='multipart' else None))
    assert row.get('order_id')=='demo', (row['kind'],row.get('auto_reason'))
    assert not row['routing_pending'] and pds_ticket_mail.Sources(req).links(row)=={job['id']:'Purchase order'}
    assert orders._read(orders._paths(req)[0],[])==[order]


@pytest.mark.parametrize('source', ['manual','multipart','forwarded'])
def test_one_receipt_one_po_one_job(desk,monkeypatch,source):
    req,job,order=desk
    subject='Fuel receipt'
    body=FUEL.replace('Fuel Stop','Valley Lumber')+'\nPO # 201'
    for _ in range(2):
        row=(deliver(req,monkeypatch,subject,body) if source=='forwarded' else
             enter(req,subject,body,[] if source=='multipart' else None))
        assert row.get('expense_id'), (row['kind'],row.get('auto_reason'))
        assert pds_ticket_mail.Sources(req).links(row)=={job['id']:'Receipt'}
    saved,=receipts._load(receipts._paths(req)[1])
    assert (saved['po_id'],saved['job_id'],saved['authorization_status'])==('demo',job['id'],'Pending Authorization')


def test_manual_paid_evidence_never_adds_a_payment(desk):
    req,job,order=desk
    path=ledger.path(req,'pds','payments')
    first=enter(req,'Payment confirmation',PAYMENT)
    assert first['state']=='Review' and not path.exists()
    ledger.write(path,[PAYMENT_ROW])
    before=path.read_bytes()
    second=enter(req,'Payment confirmation',PAYMENT)
    assert second.get('payment_id')=='test' and not second['auto_filing']['created']
    assert path.read_bytes()==before


def test_manual_statement_is_filed_once(desk):
    req,_,_=desk
    rows=[enter(req,'Account activity','Attached.',[('activity.csv',CSV)]) for _ in range(2)]
    assert all(r.get('statement_id') for r in rows)
    assert rows[0]['statement_id']==rows[1]['statement_id']


def test_manual_bill_is_linked_to_order_but_never_marks_it_received(desk):
    req,job,order=desk
    row=enter(req,'Supplier invoice',BILL)
    assert row.get('bill_id'), (row['kind'],row.get('auto_reason'))
    saved,=ledger.load(ledger.path(req,'pds','bills'))
    assert saved['po_id']==order['id'] and saved['po_number']==order['po_number']
    assert pds_ticket_mail.Sources(req).links(row)=={job['id']:'Supplier bill'}
    assert orders._read(orders._paths(req)[0],[])==[order]


@pytest.mark.parametrize('text',['Please check this before posting.', 'Do not file.', 'Reply example',
                                 'Wrong PO', 'Is this charge correct?', 'Second PO # 101', 'PO # 201 and 999',
                                 'P/O #:\u00a0\n\u00a0759',
                                 'Are these charges ours?', 'Could someone please verify this total',
                                 'We were charged twice', 'Amount paid: $52.00'])
def test_no_receipt_for_disputes_and_competing_evidence(desk,text):
    req,_,order=desk
    facts=FUEL.replace('Fuel Stop','Valley Lumber')
    body=f'{text}\n{facts}\nPO # PO-00201'
    row=enter(req,'Fuel receipt',body)
    assert not row.get('auto_filing') and row['state']=='Review'
    assert not receipts._load(receipts._paths(req)[1])


@pytest.mark.parametrize('role,workspace',[('tech','pds'),('office','pds'),('office_admin','sdc')])
def test_no_office_intake_privilege(desk,role,workspace):
    req,_,_=desk
    req.state.auth_role=role
    req.session['active_platform']=workspace
    with pytest.raises(HTTPException) as err:
        enter(req,'Supplier invoice',BILL)
    assert err.value.status_code==403
    assert not ledger.load(ledger.path(req,'pds','bills'))


@pytest.mark.parametrize('kind', ['bill','receipt'])
def test_finance_with_po_in_the_next_table_cell(desk,kind):
    req,job,order=desk
    ref='P/O #:\u00a0\r\n\u00a0201'
    if kind=='bill':
        row=enter(req,'Supplier invoice',BILL.replace('PO # PO-201',ref))
        assert row.get('bill_id')
        saved,=ledger.load(ledger.path(req,'pds','bills'))
    else:
        row=enter(req,'Fuel receipt',FUEL.replace('Fuel Stop','Valley Lumber')+'\n'+ref)
        assert row.get('expense_id')
        saved,=receipts._load(receipts._paths(req)[1])
    assert saved['po_id']==order['id']
