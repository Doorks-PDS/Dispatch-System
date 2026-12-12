"""Office decisions from inbound mail remain reviewable and source-backed."""
import pytest

from app.routers import pds_moses_center as center
from app.services import pds_inquiry_reading as reading, pds_work_order_review as review
from app.services.pds_center_chat import inquiry_brief
from app.services.pricing_store import DEFAULTS
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize('cap,scope,expected,crew', [
    ('350','Adjust the sweep','$50 below',False),
    ('399.99','Check a closer','$0.01 below',False),
    ('400','Check a closer','Covers the first-hour',False),
    ('430','Repair the roll-up door','$30 short',True),
    ('460','Repair the grille gate','Covers the first-hour',True),
    ('450','A rolling grille will not close','$10 short',True),
    ('465','Schedule two technicians','Covers the first-hour',True),
    ('0','Inspect the exit','$400 below',False),
    ('','Inspect the exit','unavailable',False),
])
def test_source_limit(cap,scope,expected,crew):
    result=review.visit_review({'nte':cap,'requested_nte':'900'},scope,DEFAULTS)
    assert result['minimum']=='$400' and expected in result['comparison']
    assert result['breakdown']=='$190 trip + $20 fuel + $190 first hour'
    assert bool(result['crew_note'])==crew
    if crew:assert '$460' in result['crew_note']


def test_pricing_and_disputed_limits():
    rate={**DEFAULTS,'trip':202,'crew_labor':279}
    result=review.visit_review({'nte_conflict':True,'nte':'900'},'Inspect the roll-up',rate)
    assert result['minimum']=='$412' and '$501' in result['crew_note']
    assert result['needs_review'] and 'Confirm the authorized NTE' in result['comparison']


@pytest.mark.parametrize('source',['NTE $350','Authorized NTE: $350.00','Not to exceed amount is $350'])
def test_inline_cap(source):
    result=review.inspect('Work order #551',source+'\nPlease raise the NTE to $400.')
    assert (result['nte'],result['requested_nte'])==('350.00','400.00')


@pytest.mark.parametrize('caption',['Accept / Decline','Accept or reject work order','Respond to this dispatch'])
def test_one_combined_html_survey(caption):
    parser=center.PlainHTML()
    parser.feed('<a href="https://www.servicechannel.com/survey/example">'+caption+'</a>')
    order=review.inspect('Work order #330','Review your assigned order.',anchors=parser.anchors)
    assert order['acceptance_required'] and order['links']=={'review':'https://www.servicechannel.com/survey/example'}


def test_document_only_intake_and_selected_chat(ctx):
    from test_moses_daily_work_760 import say
    from test_pds_conversation_615 import Conversation
    req,_=ctx
    center.store(req,center.Input(subject='Vendor onboarding',sender='buyer@example.test',body='Please see attached.'),
        'onboarding',files=[('requirements.txt',b'Please provide your current certificate of insurance and W-9.')],auto_route=True)
    row,=center.index(req)['items']
    assert row['kind']=='Document request' and 'certificate of insurance and W-9' in center.suggested_reply(row,req)
    center.store(req,center.Input(subject='Work order WO-6551',sender='desk@example.test',body='NTE $350\nDescription of work: Rolling gate repair.'),
        'dispatch',auto_route=True)
    chat=Conversation(req)
    say(chat,'Search Moses Center for WO-6551')
    answer=say(chat,'Does their limit cover the visit?')
    assert '$50 below' in answer['answer'] and answer['read_only']


@pytest.mark.parametrize('subject,body,expected', [
    ('Vendor paperwork','Could you send us an updated COI and a W-9?', ['certificate of insurance','W-9']),
    ('W-9 request','For our vendor files, please.', ['W-9']),
    ('Certificate of insurance needed','Please list the owner as certificate holder.', ['certificate of insurance']),
    ('Paperwork','Can we get your insurance certificate?', ['certificate of insurance']),
    ('Our invoice','Please find attached our W-9.', []),
    ('Invoice #123','We already have your COI.', []),
    ('Re: Service','Do not send another W9.', []),
    ('Order update','Please review the delivery details. COI on file.', []),
])
def test_paperwork_intent(subject,body,expected):
    assert reading.requested_documents(subject,body)==expected


@pytest.mark.parametrize('subject,body,kind,lane', [
    ('FW: Vendor update','Could you send your W-9 and certificate of insurance?', 'Document request','Reception'),
    ('Visit','What is the status of our visit?', 'Schedule inquiry','Reception'),
    ('Rear door','Please send a technician to repair this door.', 'Service request','Reception'),
    ('Getting a price','Can you provide a quote for a new closer?', 'Estimate request','Estimates'),
    ('Payment question','How can we pay by credit card?', 'Payment inquiry','Accounting'),
    ('RE: Invoice JS00101','Before we can pay, please email your current W-9.', 'Document request','Reception'),
    ('Invoice','Supplier invoice # A150\nInvoice total: $121.45', 'Supplier bill','Accounting'),
    ('Order status','PO #100. Your order is ready for will call.', 'Will-call pickup','Parts & shipping'),
    ('Shipping confirmation','Your order has shipped. Tracking number: 123456789', 'Shipment','Parts & shipping'),
    ('Thank you for your order WEB991','Tracking will follow.', 'Order confirmation','Parts & shipping'),
    ('Invitation to bid','Construction plans attached. COI required for successful bidders.', 'Large-scale bid','Large-scale bids'),
    ('PO #343','Our attached purchase order for this job. Please send your COI before arriving.', 'Customer purchase order','Purchase orders'),
    ('Rear entrance','Please send a technician to repair the exit. Please also provide your W-9.', 'Service request','Reception'),
])
def test_forward_routing(subject,body,kind,lane):
    fields=center.classify(center.Input(subject=subject,sender='sender@example.test',body=body),'')
    assert (fields['kind'],center.destination(fields['kind']))==(kind,lane)


def test_read_only_visit_view_and_chat(ctx):
    req,_=ctx
    data=center.Input(subject='Work order 472',sender='desk@example.test',body='NTE: 350\nDescription of work: Inspect the roll-up door.')
    center.store(req,data,'work-order-guidance',auto_route=True)
    row,=center.index(req)['items']
    assert row['state']=='Review' and not row['job_id']
    assert row['work_order_review']['nte']=='350.00' and 'requested_nte' not in row['work_order_review']
    assert '$50 below' in inquiry_brief(row) and '$460' in inquiry_brief(row)


def test_document_reply_uses_requested_forms_without_promising_attachments(ctx):
    req,_=ctx
    center.store(req,center.Input(subject='Vendor setup',sender='desk@example.test',
        body='Please provide an updated W-9 and COI.'),'paperwork',auto_route=True)
    row,=center.index(req)['items']
    assert row['requested_documents']==['certificate of insurance','W-9'] and row['routing_pending']
    draft=center.suggested_reply(row,req)
    assert 'certificate of insurance and W-9' in draft and 'attached' not in draft and not row['reply_id']
