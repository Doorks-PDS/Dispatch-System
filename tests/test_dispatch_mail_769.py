"""Synthetic incoming mail, including multipart work orders and read-only office review."""
import json

import pytest

from app.routers import pds_moses_center as center
from app.services import pds_bill_reading, pds_work_order_review
from test_pds_conversation_615 import ctx


def incoming(subject, body):
    return center.Input(subject=subject, body=body, sender='Desk <office@example.test>')


@pytest.mark.parametrize('subject,body,kind,review', [
    ('Rear doors - service needed', 'Can you please schedule a service technician to inspect the rear doors? They are not latching. While onsite, please gather information for a replacement quote.', 'Service request','after_service'),
    ('Quote only', "Please do not send a technician. Can you give us an estimate for the repair?", 'Estimate request',''),
    ('Walk-through', 'We would like an appointment for a quote to repair the service door.', 'Estimate request','site_visit'),
    ('Maintenance pricing', 'Can you get me pricing for our 73 doors? We need an estimate before we proceed.', 'Estimate request',''),
    ('Quote request - phased remodel', 'Our company is bidding a phased remodel project. Please provide pricing for your trade scope-of-work. Division 08 includes three doors.', 'Large-scale bid',''),
    ('Your invoice from Example Auto is available online', 'The following bills are now available from Example Auto.\nInvoice Number Amount\n002312 148.79\nSelect the payment link for details.', 'Supplier bill',''),
    ('Payment question', 'How can we pay our invoice by card?', 'Payment inquiry',''),
    ('Thank you for your order WEB12341', 'Shipping address: 19 Sample St. Payment method on file. Tracking information will follow.', 'Order confirmation',''),
    ('Your training order has been received!', "Thank you for your order. We've received your order #9181 and it is being processed. Payment method: card.", 'Order confirmation',''),
    ('Thank you for your order WEB12341', 'Your order has shipped. Tracking number: 123456789.', 'Shipment',''),
    ('Work order #381', 'The operator is broken.\nFrom: Someone <someone@example.test>\nWe are bidding a construction project. Please price your trade scope.', 'Service request',''),
])
def test_current_request(subject,body,kind,review):
    row=center.classify(incoming(subject,body),'')
    assert (row['kind'],row['estimate_review'])==(kind,review)
    if kind=='Large-scale bid':assert 'Division 08' in row['scope']


@pytest.mark.parametrize('body', [
    'Invoice Number Amount\n0000199 148.79',
    'Invoice Number | Amount\n0000199|$148.79',
    'Invoice Number\nAmount\n0000199\n148.79',
])
def test_supplier_invoice_table(body):
    fields,conflicts=pds_bill_reading.fields('Account Number: 989898\n'+body+'\nCompany portal')
    assert (fields['bill_number'],fields['amount'],conflicts)==('0000199','148.79',[])


def test_ambiguous_bill_rows():
    fields,conflicts=pds_bill_reading.fields('Invoice Number Amount\n0000199 148.79\n0000202 148.79')
    assert {'bill_number','amount'} <= set(conflicts)
    assert not {'bill_number','amount'} & fields.keys()


def test_vendor_references_are_not_customer_pos():
    for sub,body,ref in [('Thank you for your order WEB922','Your items are processing.','WEB922'),
            ('Your order has been received!',"We've received your order #5321.",'5321'),
            ('Order Confirmation A-20132','PO #321; acknowledgement enclosed.','A-20132')]:
        row=center.classify(incoming(sub,body),'')
        assert (row['kind'],row['vendor_order_number'])==('Order confirmation',ref)
        assert row['po_number']!=ref


def test_separate_site_address_and_source_decisions():
    subject='Work order 3281'
    body=('Management company: Example Properties\n  *   Service Location:\nSample Store #038\n'
          '49 East Drive, SUITE 108\nExample City CA 92001\nOffice address: 200 Other Rd')
    decision=pds_work_order_review.inspect(subject,body,[{'excerpt':'You must accept the work order in the provider app.'}])
    assert (decision['account'],decision['site'],decision['address'],decision['acceptance_required'])==(
        'Example Properties','Sample Store #038','49 East Drive, SUITE 108, Example City CA 92001',True)
    ambiguous=pds_work_order_review.inspect(subject,body.replace('49 East Drive, SUITE 108','Contact the site manager'))
    assert not ambiguous.get('address')
    assert pds_work_order_review.inspect('Document attached','See attached.',[
        {'excerpt':'Please accept this purchase order using the original email.'}])['acceptance_required']


def test_resuggest_only_untouched_inquiries(ctx):
    req,_=ctx
    data=incoming('Your invoice from Sample is available online',
        'Invoice Number Amount\n0009881 112.46\nLaunch eInvoice')
    with center.database(req) as db:center.prepare_existing_inquiries(db)
    ids=[center.store(req,data,'source-'+str(n),auto_route=True) for n in range(4)]
    with center.database(req) as db:
        for ident,changes in zip(ids,[{}, {'owner':'Office Staff'}, {'job_id':'linked-job'}, {'history':[{'action':'Edited intake'}]}]):
            record=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
            record.update(kind='Payment inquiry', bill_number='', amount='', **changes)
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(record),ident))
        db.execute("DELETE FROM intake_updates WHERE name='pending-intake-v769'")
        center.prepare_existing_inquiries(db)
        center.prepare_existing_inquiries(db)
        rows=[json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0]) for ident in ids]
    assert (rows[0]['kind'],rows[0]['lane'],rows[0]['bill_number'],rows[0]['amount'])==('Supplier bill','Accounting','0009881','112.46')
    assert rows[0]['version']==2 and rows[0]['routing_pending'] and rows[0]['state']=='Review'
    assert all(r['kind']=='Payment inquiry' and r['version']==1 for r in rows[1:])
