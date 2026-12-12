"""Office review and field conversations use the source records with separate approvals."""
from datetime import date

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import moses_schedule_lookup as schedule, pds_inquiry_reading as reading
from app.services.pds_field_narrative import return_labor
from test_moses_daily_work_760 import say
from test_pds_conversation_615 import Conversation, ctx


def classify(subject, body, sender='Parts <vendor@example.test>'):
    return center.classify(center.Input(subject=subject,body=body,sender=sender),'')


@pytest.mark.parametrize('subject,body,kind',[
    ('Pickup notice','PO #2041 is ready in will call.','Will-call pickup'),
    ('Order is available for pickup','Your hardware is at the counter.','Will-call pickup'),
    ('Question','When will our order be ready for pickup?','Question'),
    ('PO #201','Are you able to provide tracking for this purchase order?','Purchase order correspondence'),
    ('Return visit','The door is still leaking after your repair.','Service concern'),
    ('Billing question','Why am I being charged for the last visit?','Invoice correspondence'),
    ('Ordering material','Please quote the parts before we issue a purchase order.','Estimate request'),
])
def test_queue_from_current_intent(subject,body,kind):
    assert classify(subject,body)['kind']==kind


def test_quoted_schedule_and_conditional_invoice_offer():
    staff='Alex Example <staff@prioritydoors.com>'
    head='From: Alex Example\nTo: Site <site@example.test>\nSubject: RE: Coating pricing\n'
    reply='Will do, thanks!\nAlex Example\n10 Staff Way\nFrom: Site <site@example.test>\n'
    row=classify('Fw: Coating lead time and pricing',head+reply+'Please confirm the dates once the finisher confirms.',staff)
    assert (row['kind'],row['address'],row['contact'])==('Work order correspondence','','site@example.test')
    assert 'finisher' in row['scope'] and not row['suggested_work']
    row=classify('Fw: Repair follow-up',head.replace('Alex Example\n',staff+'\n')+
        'We could send a technician back or waive the invoice if you prefer.','Alex Example <staff@prioritydoors.com>')
    assert row['kind']=='Invoice correspondence' and row['contact']=='site@example.test' and not row['suggested_work']


def test_original_images_and_chat_attachment_evidence(ctx):
    req,_=ctx
    body='Please review the attached.\nRegards,\n[cid:logo.png@desk]<https://parts.example.test>\nFrom: Earlier <prior@example.test>\n[cid:door.png@prior]<https://files.example.test/door>'
    logo=b'\x89PNG\r\n\x1a\nlogo'
    center.store(req,center.Input(subject='Field documents',sender='desk@example.test',body=body),'mail1',
                 [('logo.png',logo),('visit.txt',b'Rear door brush is dragging on the threshold.')],auto_route=True)
    row,=center.index(req)['items']
    assert reading.signature_image_names(body)=={'logo.png'}
    assert row['files'][0]['signature_image'] and len(row['files'])==2
    assert not any('logo.png' in w for w in row['warnings'])
    c=Conversation(req)
    say(c,'Search Moses Center for Field documents')
    for wording in ("What's in the attachments?",'Walk me through this request','Why did this go there?'):
        answer=say(c,wording)
        assert answer['read_only'] and 'Rear door brush' in answer['answer'] and 'logo.png' not in answer['answer']
    req.session.pop('pds_center_pin_user')
    with pytest.raises(HTTPException) as error:say(c,"What's in the attachments?")
    assert error.value.status_code==403


def test_technician_short_text_and_estimated_return_time(ctx,monkeypatch):
    req,job=ctx
    req.state.auth_user={'id':'u-d','name':'Drew Hill'}
    req.state.auth_role='tech'
    monkeypatch.setattr(schedule,'office_today',lambda:date(2026,11,30))
    convo=Conversation(req)
    for wording in ('Where to next?','Yo Moses, where am I headed next?','What’s left on my route?'):
        view=say(convo,wording)
        assert [v['id'] for v in view['schedule_card']['visits']]==[job['id']]
    assert return_labor('I spent two hours there. Figure on an hour for the return trip.')=='1 hour'
    assert return_labor('The last repair took an hour.')==''
    response=say(Conversation(req),'Hell yeah, Moses!')
    assert response['read_only'] and 'hell yeah' in response['answer'].casefold()


def test_spoken_queue_filters_and_pin(ctx):
    req,_=ctx
    center.store(req,center.Input(subject='Order ready for pickup',body='PO #2041 is ready for will call.',sender='shop@example.test'),'pickup',auto_route=True)
    center.store(req,center.Input(subject='Question',body='Do you handle interior doors?',sender='other@example.test'),'question',auto_route=True)
    c=Conversation(req)
    pick=say(c,'Show me pickup notices in the inbox')
    assert len(pick['navigation'])==1 and 'pickup' in pick['answer'].lower()
    assert '2041' in say(c,'Give me a quick rundown')['answer']
    assert not say(c,'Any customer POs?')['navigation']
    req.state.auth_role='tech'
    with pytest.raises(HTTPException):say(c,'Show me shipping updates in the inbox')


@pytest.mark.parametrize('kind,note,command',[
    ('sales_lead','recommendations','recommendation'),('dispatch','tech_notes','completion')
])
def test_field_form_keeps_observation_alongside_labelled_parts(ctx,kind,note,command):
    from app.services.moses_conversation_work import completion
    req,job=ctx
    job={**job,'kind':kind}
    task={'fields':{},'kind':'form'}
    parts='parts required' if kind=='sales_lead' else 'parts used'
    message=f'Start my {command} form: got there and found the rear sweep dragging, {parts}: one brush sweep.'
    completion(req,task,message,job,False)
    assert 'rear sweep dragging' in task['fields'][note].lower()
    assert 'form' not in task['fields'][note] and parts not in task['fields'][note]
    assert 'brush sweep' in task['fields'][parts.replace(' ','_')]


def test_supplier_status_conditional_pricing_and_estimating_visit():
    shipment=classify('FW: Shipment Notification - PO # 372 - Order # 8512',
        '''Help: https://ship.example.test/status?id=12
SOLD TO / SHIP TO
Ship Date / Shipment Status
12/10/26 COMPLETE''')
    assert (shipment['kind'],shipment['po_number'],shipment['vendor_order_number'])==('Shipment','372','8512')
    conditional=classify('Re: Estimate RE00055','The board approved the bid with a not-to-exceed limit. Please advise updated pricing. We can then give written approval to proceed.')
    assert (conditional['kind'],conditional['estimate_review'])==('Estimate correspondence','supplier_reprice')
    visit=classify('Door estimate','We would like to request an appointment for a quote on seven exit doors.')
    assert (visit['kind'],visit['estimate_review'])==('Estimate request','site_visit')


def test_decision_packet_separates_issuer_site_scope_and_requested_nte(ctx):
    from app.services import pds_inquiry_jobs
    req,job=ctx
    body=('From: Dispatcher <desk@example.test>\nPlease increase the NTE to $450. We can return if approved.\n'
          'From: Facilities <dispatch@example.test>\nClick the links below to accept or decline the work order.\n'
          'Management company: Sample Management\nService location: Sample Shop #24 17 Station Road\n'
          'NTE: 350.00 USD\nDescription of Work: Rear exit does not latch.\nSpecial instructions: Check in with the manager.\n'
          'Accept<https://orders.officetrax.com/test/accept>\nDecline<https://orders.officetrax.com/test/decline>\n')
    center.store(req,center.Input(sender='staff@example.test',subject='FW: Work Order WO-221198',body=body),'fm',auto_route=True)
    row,=center.index(req)['items']
    order=row['work_order_review']
    assert (order['nte'],order['requested_nte'])==('350.00','450.00')
    assert (row['customer'],order['site'],row['address'])==('Sample Management','Sample Shop #24','17 Station Road')
    assert row['acceptance'] and order['instructions']=='Check in with the manager.' and order['scope']=='Rear exit does not latch.'
    assert set(order['links'])=={'accept','decline'}
    assert row['state']=='Review' and row['routing_pending'] and not row['job_id']
    req.app.state.calendar_store.update_job(job['id'],{'description':'Work Order WO-221198, rear exit','status':'Complete'})
    jobs=pds_inquiry_jobs.matches(req,row)
    assert jobs[0]['completed_reference'] and jobs[0]['reason']=='Customer work order'
    chat=Conversation(req)
    say(chat,'Search Moses Center for WO-221198')
    ans=say(chat,'Give me a quick rundown')
    assert '350.00' in ans['answer'] and '450.00' in ans['answer'] and ans['read_only']


def test_provider_login_and_html_links_do_not_confuse_tracking_or_opt_out():
    from app.services.pds_work_order_review import inspect
    from app.routers.pds_moses_center import PlainHTML
    parser=PlainHTML()
    parser.feed('<a href="https://www.servicechannel.com/test/view"><strong>View Work Order</strong></a>')
    body='Accept <https://servicechannel.com.unrelated.example/accept>\nDecline <https://user@www.servicechannel.com/test>\nNTE\n1000.00\nLocation Details\nAddress\n17 Example Street\nExample City, CA 92000'
    packet=inspect('Pending acceptance: Work Order WO-1000',body,anchors=parser.anchors)
    assert packet['acceptance_required'] and packet['links']=={'portal':'https://www.servicechannel.com/test/view'}
    assert packet['address']=='17 Example Street, Example City, CA 92000'
    assert inspect('Pending Acceptance - Supplier Assigned Work Order WO-742','Customer Name: Sample Store\n* Site Address: 13 Local Street\n* Not to Exceed Amount: $ 460.00\nAffiliate Connect App https://affiliateconnect.truesource.com')['nte']=='460.00'
    assert inspect('Work order','This work order was accepted.\nSite address: 55 Local Street\nAccept or decline')['acceptance_required'] is False
    assert inspect('Work order','NTE: 100.00\nNTE: 110.00')['nte_conflict']
    assert not inspect('Confirmation of invoice receipt','Accepted for processing.\nClick to view invoice.')


def test_html_decisions_and_conflicting_pdf_caps():
    from app.services.pds_work_order_review import inspect
    anchors=[{'label':a,'url':'https://dispatch.officetrax.com/test/'+a.lower()} for a in ('Accept','Decline')]
    source=inspect('New work order','Use the buttons below.',anchors=anchors)
    assert source['acceptance_required'] and set(source['links'])=={'accept','decline'}
    source=inspect('New work order','NTE: 200.00',[{'excerpt':'Not to Exceed Amount: $300.00'}])
    assert source['nte_conflict'] and 'nte' not in source
