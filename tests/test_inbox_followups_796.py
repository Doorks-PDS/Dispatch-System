"""Only the newest customer message may suggest another dispatch."""
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from test_customer_po_756 import req


def incoming(subject, body):
    return center.Input(subject=subject, body=body, sender='Site <desk@example.test>')


OLD = ('\nOn Monday, Pat wrote:\nYou have been assigned a new work order.\n'
       'Site address: 404 Test Drive\nProblem description: Please inspect the door.\n'
       'Please accept this work order.\nAccept <https://dispatch.officetrax.com/test/accept>')


@pytest.mark.parametrize('subject,latest,expected', [
    ('Re: Work Order #12345', 'Thanks!', 'Work order correspondence'),
    ('Re: Service request #12345', 'Got it, thank you.', 'Work order correspondence'),
    ('Re: Service call', '', 'Work order correspondence'),
    ('Re: Service request #12345', 'Please cancel this visit. We fixed it.', 'Work order correspondence'),
    ('Work order #12345 canceled', 'This order is canceled. Please do not dispatch.', 'Work order correspondence'),
    ('Re: Work Order #12345', 'The job has been completed. No need to dispatch.', 'Work order correspondence'),
    ('Re: Work Order #12345', 'This was assigned to another vendor.', 'Work order correspondence'),
    ('Re: Work Order #12345', 'Can we reschedule for Thursday?', 'Schedule inquiry'),
    ('Re: WO-12345', 'Can you confirm the technician arrival time?', 'Schedule inquiry'),
    ('PO #12345 Cancelled', 'Your order was cancelled.', 'Purchase order correspondence'),
])
def test_quoted_work_cannot_create_another_ticket(req, subject, latest, expected):
    before = req.app.state.calendar_store.list_jobs()
    data = incoming(subject, latest + OLD)
    ident = center.store(req, data, 'sample', auto_route=True)
    row, = center.index(req)['items']
    assert row['kind'] == expected and row['lane'] == center.destination(expected)
    assert row['state'] == 'Review' and row['routing_pending'] and not row['suggested_work']
    assert not row['acceptance'] and not row.get('work_order_review', {}).get('acceptance_required')
    assert not row.get('work_order_review', {}).get('links')
    assert row['body'] == data.body and row['scope'] == (latest or subject)
    assert 'inspect the door' not in row['request_excerpt']
    assert not row['job_id'] and not row['reply_id']
    if 'reschedule' in latest:
        assert 'moving the visit' in center.suggested_reply(row, req)
    routed = center.review(req, ident, center.Decision(**row, action='Approve routing'))
    with pytest.raises(HTTPException) as blocked:
        center.review(req, ident, center.Decision(**routed, action='Approve job'))
    assert blocked.value.status_code == 422
    assert req.app.state.calendar_store.list_jobs() == before


@pytest.mark.parametrize('subject,body,kind', [
    ('FW: Re: Work Order #12345', 'From: Site <office@example.test>\nSubject: RE: Work Order #12345\n'
     'Please cancel the visit.\nFrom: Old <old@example.test>\nPlease dispatch a technician.', 'Work order correspondence'),
    ('Re: Work order #12345', 'We need another repair. Please dispatch a tech.' + OLD, 'Service request'),
    ('Re: Service request', 'Please send a tech.\nOn Monday Pat wrote:\nPlease cancel this visit.', 'Service request'),
    ('Service request', 'Please do not cancel. We still need service.', 'Service request'),
    ('New work order', 'Please send someone to inspect the door. If you need to cancel call the office.', 'Service request'),
    ('Re: Invoice JS12345', 'We have paid your invoice. Remittance attached.', 'Payment inquiry'),
    ('Invoice JS12345', 'Can you send a copy of our invoice?', 'Invoice correspondence'),
    ('Invoice JS12345', 'Please resend this invoice.', 'Invoice correspondence'),
    ('Re: Invoice JS12345', 'Please send a copy.\nOn Tuesday Pat wrote:\nWe have paid your invoice.', 'Invoice correspondence'),
    ('Re: Invoice JS12345', 'We received your invoice.', 'Invoice receipt confirmation'),
    ('Invoice #1234', 'Please see attached supplier invoice.', 'Supplier bill'),
])
def test_bounded_routing(subject, body, kind):
    row = center.classify(incoming(subject,body), '')
    assert row['kind'] == kind
    if subject.startswith('FW:'):
        assert row['contact'] == 'office@example.test' and row['scope'] == 'Please cancel the visit.'


@pytest.mark.parametrize('plain', ['', ' \r\n\t ', 'Please quote a new closer.'])
def test_html_fallback_uses_visible_text_and_keeps_visible_links(req, monkeypatch, plain):
    address = 'moses@example.test'
    monkeypatch.setenv('PDS_INBOUND_MOSES', address)
    portal = 'https://www.servicechannel.com/test/view'
    html = ('<html><head><style>.shipment{color:red;}</style><title>Invoice #12345</title></head>'
            '<body><script>ignore()</script><div style="display: none !important;"><img src="logo">'
            '<a href="https://hidden.example.test">Shipment delivered</a></div><div hidden>Invoice</div>'
            '<p>Please repair the door.</p>Today!<br><a href="'+portal+'">View <b>Work Order</b></a></body></html>')
    monkeypatch.setattr(center, 'provider', lambda _: {'from':'office@example.test','subject':'Lobby door','text':plain,'html':html})
    event = {'type':'email.received','data':{'email_id':str(uuid4()),'to':[address]}}
    assert center.receive(req, event)['tracked']
    row, = center.index(req)['items']
    assert row['source_links'] == [portal] and row['portal_anchors'] == [{'label':'View Work Order','url':portal}]
    assert row['body'] == (plain.strip() or 'Please repair the door.\nToday!\nView Work Order')
    assert row['kind'] == ('Estimate request' if plain.strip() else 'Service request')


def test_only_pending_untouched_suggestions_are_rechecked_once(req):
    center.index(req)
    ids=[]
    changes = [{}, {'owner':'editor'}, {'history':[{'action':'Save review'}]}, {'job_id':'linked'}, {'reply_id':'draft'},
               {'inbox_folder':'Reviewed'}, {'state':'Resolved'}, {'version':2}, {'intake_reviewed':True}, {'routing_pending':False}]
    for index, change in enumerate(changes):
        ident=center.store(req, incoming('Re: Work order #12345','Thanks!'+OLD), str(index), auto_route=True)
        with center.database(req) as db:
            row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
            row.pop('inbox_followup')
            row.update(kind='Service request', suggested_work='Dispatch', scope='Old scope', acceptance=True, **change)
            original=json.dumps(row)
            db.execute('UPDATE cases SET data=? WHERE id=?',(original,ident))
            ids.append((ident,original))
    with center.database(req) as db:
        db.execute("DELETE FROM intake_updates WHERE name='current-replies-796'")
        center.prepare_existing_inquiries(db,req)
        after=dict(db.execute('SELECT id,data FROM cases'))
        updated=json.loads(after[ids[0][0]])
        assert updated['kind']=='Work order correspondence' and updated['version']==2
        assert updated['scope']=='Thanks!' and not updated['acceptance'] and not updated['suggested_work']
        assert all(after[k]==before for k,before in ids[1:])
        center.prepare_existing_inquiries(db,req)
        assert dict(db.execute('SELECT id,data FROM cases'))==after


def test_forwarded_payment_notice_is_for_accounting_review_only(req):
    data = incoming('Fw: Invoice #123456 marked as Paid by Example Co',
                    'Get Outlook for iOS<https://example.test/app>\n________\n'
                    'From: Finance <billing@example.test>\nSubject: Invoice #123456 marked as Paid by Example Co\n'
                    'Your payment was reported by the customer.')
    center.store(req, data, 'new', auto_route=True)
    row, = center.index(req)['items']
    assert (row['kind'], row['lane'], row['bill_number']) == ('Payment inquiry', 'Accounting', '123456')
    assert row['contact']=='billing@example.test' and row['state']=='Review' and row['routing_pending']
    assert not any(row.get(k) for k in ('expense_id','bill_id','job_id','reply_id'))
    assert 'confirm the payment details' in center.suggested_reply(row, req)
    with center.database(req) as db:
        db.execute("DELETE FROM intake_updates WHERE name='current-replies-796'")
        for ident,folder in [('old',''),('filed','Reviewed'),('trash','Trash')]:
            prior={**row, 'id':ident, 'kind':'Question', 'lane':'Reception', 'inbox_folder':folder}
            db.execute('INSERT INTO cases VALUES(?,?,?)',(ident,ident,json.dumps(prior)))
        center.prepare_existing_inquiries(db,req)
        after={k:json.loads(v) for k,v in db.execute('SELECT id,data FROM cases')}
    assert (after['old']['kind'],after['old']['lane'])==('Payment inquiry','Accounting')
    assert all(after[k]['kind']=='Question' and after[k]['version']==1 for k in ('filed','trash'))


@pytest.mark.parametrize('quoted', ['<blockquote><p>Approved.</p></blockquote>','<div class="gmail_quote">Approved.</div>'])
def test_html_history_cannot_authorize_an_estimate(quoted):
    parser=center.PlainHTML()
    parser.feed('<style>.invoice{color: red}</style>'+quoted)
    message=incoming('Re: Estimate RE00074',''.join(parser.parts))
    assert center.classify(message,'')['kind']=='Estimate correspondence'


@pytest.mark.parametrize('sender,answer,eligible',[
    ('Buyer <buyer@example.test>', 'Approved RE00032\nCan we get this on the schedule for Monday please.', True),
    ('reviewer@prioritydoors.com', 'Approved RE00032', False),
    ('Unknown', 'Approved RE00032', False),
    ('buyer@example.test', 'Approved RE00032 if pricing stays the same.', False),
    ('buyer@example.test', 'Approved RE00031', False),
    ('buyer@example.test', 'Thanks!\nOn Monday Pat wrote:\nApproved RE00032', False),
])
def test_existing_correspondence_offers_review_only_for_external_approval(req, sender, answer, eligible):
    from types import SimpleNamespace
    from app.services import pds_business_mail as mail

    req.app.state.documents_store = SimpleNamespace(list_documents=lambda: [])
    req.state.auth_user['email'] = 'reviewer@example.test'
    data = center.Input(subject='Re: Estimate #RE00032 - Example', sender=sender, body=answer)
    ident = center.store(req, data, 'earlier')
    draft = mail.save(req, 'a'*32, mail.Draft(to='buyer@example.test', cc='copied@example.test',
                      subject='Reviewed subject',body='I will check with our office.'),case_id=ident)
    with center.database(req) as db:
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
        row.update(kind='Work order correspondence',reply_owner='office',reply_id=draft['id'])
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    defaults=center.original_recipients(req,ident)
    assert ('approval_reply' in defaults) == eligible
    if eligible:
        text=defaults['approval_reply']
        assert 'approving estimate RE00032' in text and 'check availability for Monday' in text
        assert 'confirmed' not in text and 'scheduled for' not in text
    assert mail.load(req,draft['id'])==draft
    assert not req.app.state.calendar_store.list_jobs()
