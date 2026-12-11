import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from reportlab.pdfgen.canvas import Canvas

from app.routers import pds_moses_center as center
from app.services import pds_bill_reading, pds_center_chat
from test_moses_center_741 import decide
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize('subject,body,kind,queue', [
    ('Service update','When will your technician arrive for job 1126-77?', 'Schedule inquiry','Reception'),
    ('Re: Invoice JS00101','How can we pay by ACH?','Payment inquiry','Accounting'),
    ('Re: Invoice JS00101','Could you correct the billing address?','Invoice correspondence','Invoices'),
    ('Re: PO #00125','Can you confirm the hinge finish?','Purchase order correspondence','Purchase orders'),
    ('Request for quotation','Please quote a replacement door.','Estimate request','Estimates'),
    ('Shipment confirmation','PO 00125 shipped today.','Shipment','Parts & shipping'),
    ('Automatic reply: Invoice JS00101','Your invoice has been received and is being processed.','Invoice receipt confirmation','Invoices'),
])
def test_inquiries_then_office_routing(ctx, subject,body,kind,queue):
    req,_=ctx
    ident=center.manual(req,center.Input(subject=subject,body=body,sender='fixture@example.test'))['id']
    row=next(r for r in center.index(req)['items'] if r['id']==ident)
    assert (row['routing_pending'],row['kind'],row['lane'])==(True,kind,queue)
    filed=decide(req,row,'Approve routing')
    assert not filed['routing_pending'] and filed['lane']==queue and not filed['job_id']


def test_pdf_bill_prefill_and_approved_payable(ctx):
    req,_=ctx
    pdf=BytesIO()
    doc=Canvas(pdf)
    for i,line in enumerate(['Supplier Invoice No. VX-907', 'Vendor order # SO-501', 'Purchase Order: PO-00093',
                             'Invoice date: 12/08/2026', 'Due date: 01/07/2027', 'Subtotal: $90.00','Invoice total: $100.00']):
        doc.drawString(48,745-i*20,line)
    doc.save()
    case=center.Input(sender='fixture@example.test',subject='Supplier invoice VX-907',body='Please see the attached invoice.')
    ident=center.store(req,case,'sample-bill',[('invoice.pdf',pdf.getvalue())],auto_route=True)
    row,=center.index(req)['items']
    keys=('po_number','vendor_order_number','bill_number','amount','bill_date','due_date')
    assert tuple(row[k] for k in keys)==('PO-00093','SO-501','VX-907','100.00','2026-12-08','2027-01-07')
    orders=req.app.state.data_dir/'pds_purchase_orders'
    orders.mkdir(exist_ok=True)
    (orders/'records.json').write_text(json.dumps([dict(id='order93',po_number='PO-00093',vendor='Example Supply',status='Ordered')]))
    req.session['accounting_pin_user']=req.state.auth_user['id']
    row=decide(req,row,'Approve routing')
    approval=center.BillReview(**{**row,'version':row['version'],'order_id':'order93','file_id':row['files'][0]['id']})
    billed=center.record_bill(req,ident,approval)
    assert billed['bill_id'] and all(billed[k]==row[k] for k in keys)
    with pytest.raises(HTTPException) as duplicate:center.record_bill(req,ident,approval)
    assert duplicate.value.status_code==409


def test_conflicting_bill_does_not_choose_a_total():
    fields,conflicts=pds_bill_reading.fields('Invoice total: $100.00\nInvoice total: $200.00\nPurchase order #54321')
    assert conflicts==['amount'] and fields=={'po_number':'54321'}


def test_inquiry_and_chat_find_ticket_without_assigning(ctx):
    req,_=ctx
    case=center.Input(sender='customer@example.test',subject='ETA for job 1126-77',body='When will the technician arrive?')
    ident=center.manual(req,case)['id']
    job,=center.related_jobs(req,ident)['items']
    assert job['job_number']=='1126-77' and job['reason']=='Job number'
    def ask(message,turn):
        payload=SimpleNamespace(message=message,job_context=None,task_context=SimpleNamespace(thread='center-chat',turn=turn))
        return pds_center_chat.handle(req,payload)
    assert ask('Search Moses Center for 1126-77','1')['read_only']
    result=ask('When is this visit scheduled?','2')
    assert job['address'] in result['answer'] and any(n.get('job_id')==job['id'] for n in result['navigation'])
    assert not center.index(req)['items'][0]['job_id']


def test_supplier_pdf_column_headings():
    values,conflicts=pds_bill_reading.fields('PO Number       Sales Order #       Invoice No.\n\n44321           SO-890              IW-215\nBalance Due: $340')
    assert not conflicts
    assert values==dict(po_number='44321',vendor_order_number='SO-890',bill_number='IW-215',amount='340.00')


@pytest.mark.parametrize('form,work,advice,expected',[
    ('recommendation','The brush sweep blocks the fire exit.','','The brush sweep blocks the fire exit.'),
    ('recommendation','Sweep obstructs the opening.','Recommend adjusting the sweep.','Sweep obstructs the opening.\n\nRecommend adjusting the sweep.'),
    ('recommendation','','','Technician dictated a field observation.'),
    ('completion','Adjusted the sweep.','Monitor the hinges.','Adjusted the sweep.'),
])
def test_field_narrative(form,work,advice,expected):
    from app.routers.moses import form_narrative
    assert form_narrative(form,{'work_performed':work,'recommendations':advice},'Technician dictated a field observation.')==expected


def test_proposal_explains_the_visit_and_the_authorized_scope():
    from app.routers.documents import generate_description_from_data
    form=dict(form_kind='recommendation', door_location='Rear fire exit',recommendations=(
        'Arrived on site. The technician found the bottom sweep was rubbing on the ground and recommended replacing it.'))
    draft=generate_description_from_data({'completion_forms':[form]})
    assert 'The bottom sweep was rubbing on the ground.' in draft
    assert 'proposing to replace the bottom sweep.' in draft
    assert 'Arrived on site' not in draft
    form['recommendations']='The technician found the brush sweep was obstructing the rear exit. Furnish and install 1x new brush sweep.'
    draft=generate_description_from_data({'completion_forms':[form]})
    assert draft.index('obstructing')<draft.index('furnish and install 1x new brush sweep')
    form['recommendations']=''
    form['tech_notes']='The bottom sweep was rubbing on the ground.'
    assert 'replace' not in generate_description_from_data({'completion_forms':[form]}).lower()
