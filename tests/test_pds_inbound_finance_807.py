"""Simulate provider-authenticated forwards through the PDS webhook and local ledgers."""
from itertools import product
import pytest

from app.routers import accounting_ledger as ledger, pds_purchase_orders as orders, receipts
from app.services import statement_review
from test_inbound_actions_798 import ctx, req, deliver
from test_sdc_atlas_inbox_772 import BILL
from test_pds_finance_intake_803 import FUEL


def forward(req,monkeypatch,title,body,cover=''):
    text=f'{cover}\n---------- Forwarded message ----------\nFrom: Example <purchasing@example.test>\nSubject: {title}\n\n{body}'
    return deliver(req,monkeypatch,'Fwd: '+title,text)


def setup_orders(req,rows):
    req.session['active_platform']='pds'
    orders._write(orders._paths(req)[0],rows)


def test_forward_to_payables_and_receipts(req,monkeypatch):
    entries=list(product(('PO # PO-{}','PO No.: {}','PO Number: {}','P.O. # {}','Purchase Order: {}','PO-{}'),
                         ('Ordered','Received','Shipped','Partially received'),range(3)))
    records=[dict(po_number='PO-'+str(10000+i),id='order-'+str(i),vendor='Valley Lumber',status=status)
             for i,(_,status,_) in enumerate(entries)]
    setup_orders(req,records)
    for i,(fmt,status,day) in enumerate(entries):
        number=fmt.format(10000+i)
        bill=BILL.replace('PO # PO-201',number).replace('VL-402',f'VL-{402+i}').replace('140.52',f'{140+i}.52')
        bill=bill.replace('12/02/2026',f'12/{day+1:02}/2026')
        first=forward(req,monkeypatch,'Supplier invoice',bill)
        assert first.get('auto_filing',{}).get('created'),(number,first)
        replay=forward(req,monkeypatch,'Supplier invoice',bill)
        assert not replay['auto_filing']['created'] and replay['bill_id']==first['bill_id']
    rows=ledger.load(ledger.path(req,'pds','bills'))
    assert len(rows)==len(entries) and {r['po_id'] for r in rows}=={r['id'] for r in records}
    assert sum(statement_review.cents(r['amount']) for r in rows)==sum(14052+100*i for i in range(len(entries)))
    for i,(fmt,status,day) in enumerate(entries):
        number=fmt.format(10000+i)
        fuel=FUEL.replace('Fuel Stop','Valley Lumber').replace('R-550',f'R-{550+i}').replace('42.25',f'{42+i}.25')
        evidence=fuel+'\n'+number
        first=forward(req,monkeypatch,'Fuel receipt',evidence)
        assert first.get('auto_filing',{}).get('created'),(number,first)
        replay=forward(req,monkeypatch,'Fuel receipt',evidence)
        assert not replay['auto_filing']['created'] and replay['expense_id']==first['expense_id']
        other=forward(req,monkeypatch,'Fuel receipt',fuel+f'\nPO # PO-{10000+(i+1)%len(entries)}')
        assert other['state']=='Review' and not other.get('auto_filing')
    expenses=receipts._load(receipts._paths(req)[1])
    assert len(expenses)==len(entries) and {r['po_id'] for r in expenses}=={r['id'] for r in records}
    assert sum(statement_review.cents(r['amount']) for r in expenses)==sum(4225+100*i for i in range(len(entries)))
    assert all(r['authorization_status']=='Pending Authorization' and r['employee']=='Test Driver' for r in expenses)
    assert not ledger.load(ledger.path(req,'pds','payments'))
    assert not ledger.load(ledger.path(req,'sdc','bills'))
    assert orders._read(orders._paths(req)[0],[])==records


@pytest.mark.parametrize('kind',['Supplier invoice','Fuel receipt'])
def test_conflicting_forwards_never_booked(req,monkeypatch,kind):
    is_bill=kind.startswith('Supplier')
    raw=BILL if is_bill else FUEL+'\nPO # PO-201'
    vendor='Valley Lumber' if is_bill else 'Fuel Stop'
    setup_orders(req,[dict(id='order',po_number='PO-201',status='Received',vendor=vendor)])
    ambiguous=['Merchant: Other Company','Supplier: Different Vendor','Payment scheduled','This is personal',
               'Already filed','This is void','Please review','Do not enter','Total: $99.23',
               'Invoice total: $1,34.99','PO No.: 999','Vendor: Incorrect shop','Grand total: $32.45']
    if is_bill:
        ambiguous+=['Receipt # R-555','Invoice date: 02/31/2026','Due date: 02/30/2027','Invoice # Y-213']
    else:
        ambiguous+=['Employee: Someone Else','Transaction date: 2026-12-05','Receipt # Z-511',
                    'Receipt date: 2026-12-20','Card ending 8901','Amount paid: $22.14']
    for phrase,position in product(ambiguous,('first','last','cover')):
        body={'first':phrase+'\n'+raw,'last':raw+'\n'+phrase,'cover':raw}[position]
        row=forward(req,monkeypatch,kind,body,phrase if position=='cover' else '')
        assert row['state']=='Review' and not row.get('auto_filing'),(phrase,position,row)
    assert not ledger.load(ledger.path(req,'pds','bills'))
    assert not ledger.load(ledger.path(req,'pds','payments'))
    assert not receipts._load(receipts._paths(req)[1])


def test_receipt_repeat_cannot_claim_new_link_or_card(req,monkeypatch):
    setup_orders(req,[dict(id='p',po_number='PO-301',status='Ordered',vendor='Fuel Stop')])
    title='Fuel receipt'
    first=forward(req,monkeypatch,title,FUEL)
    assert first['auto_filing']['created']
    saved=receipts._load(receipts._paths(req)[1])
    for change in (FUEL+'\nPO-301',FUEL.replace('Visa','Discover'),FUEL.replace('Test Driver','Other Driver'),
                   FUEL.replace('1324','7777')):
        result=forward(req,monkeypatch,title,change)
        assert result.get('auto_reason') and result['state']=='Review' and not result.get('expense_id')
    assert receipts._load(receipts._paths(req)[1])==saved


def test_readable_supplier_pdf_conflicts_and_replay(req):
    from io import BytesIO
    from reportlab.pdfgen.canvas import Canvas
    from test_mail_finance_776 import submit

    def invoice(body):
        page=BytesIO()
        pdf=Canvas(page,invariant=True)
        for i,line in enumerate(body.splitlines()):
            pdf.drawString(55,760-24*i,line)
        pdf.save()
        return [('bill.pdf',page.getvalue())]
    setup_orders(req,[dict(id='p',po_number='PO-201',status='Received',vendor='Valley Lumber')])
    for i in range(12):
        body=BILL.replace('VL-402',f'VL-{999+i}').replace('PO # PO-201','PO-201')
        for note in ('Merchant: Incorrect Vendor','Payment scheduled','Invoice # Y-213','Due date: 01/02/2027'):
            held=submit(req,'pds',note,'Supplier invoice',invoice(body))
            assert held['state']=='Review' and not held.get('bill_id'),held
        first=submit(req,'pds','Attached.','Supplier invoice',invoice(body))
        assert first['state']=='Approved' and first['auto_filing']['created'],first
        copy=submit(req,'pds','Please see attached.','Supplier invoice',invoice(body))
        assert copy['bill_id']==first['bill_id'] and not copy['auto_filing']['created']
        changed=submit(req,'pds','Attached.','Supplier invoice',invoice(body.replace('01/01/2027','01/02/2027')))
        assert changed['state']=='Review' and 'due date' in changed.get('auto_reason','').lower(),changed
    bills=ledger.load(ledger.path(req,'pds','bills'))
    assert len(bills)==12 and all(b['po_id']=='p' for b in bills)
