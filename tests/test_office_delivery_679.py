import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import moses_pds_document_email as mail
from app.services import pds_crew_reminders as crew
from test_crew_mail_646 import office, DAY
from test_moses_document_email_format_608 import make_context


@pytest.mark.parametrize("kind", ["estimate", "invoice"])
def test_standalone_review_and_send(make_context,kind):
    ctx=make_context(kind)
    ctx.doc.update(job_id='',job_number='',service_address='100 Example Road')
    preview=mail.preview(ctx.request,kind,ctx.number)
    assert preview['to_recipients']==[] and preview['site_address']=='100 Example Road'
    with pytest.raises(HTTPException):
        mail.propose(ctx.request,kind,ctx.number)
    review=mail.propose(ctx.request,kind,ctx.number,{'to':'billing@example.test'})
    result=mail.decide(ctx.request,review['proposal']['id'],True)
    assert result['sent'] and result['status_sync']=='not_applicable'
    assert ctx.writes==[] and len(ctx.calls)==1
    message=json.loads(ctx.calls[0].data)
    assert message['to']==['billing@example.test'] and message['attachments'][0]['filename']==ctx.pdf.name
    with pytest.raises(HTTPException) as repeated:
        mail.decide(ctx.request,review['proposal']['id'],True)
    assert repeated.value.status_code==409
    assert len(ctx.calls)==1


def test_stale_link_is_not_a_standalone_document(make_context):
    ctx=make_context()
    ctx.doc.update(job_id='missing',job_number='')
    with pytest.raises(HTTPException) as error:
        mail.preview(ctx.request,ctx.kind,ctx.number)
    assert error.value.status_code==409 and not ctx.calls


def test_personal_notes_in_one_batch(office):
    people=[p['id'] for p in office.employees[:2]]
    office.jobs[0].update(assigned_employee_ids=people)
    common=dict(day=DAY,channels=['email'],recipient_ids=people,quick_message='Bring badges',
                personal_notes={people[0]:'Pick up hinges',people[1]:'Meet the manager'})
    preview=crew.run(office.req,**common,preview=True)
    with pytest.raises(HTTPException):
        crew.run(office.req,**dict(common,personal_notes={people[1]:'Changed'}),send=True,expected=preview['fingerprint'])
    options=dict(send=True,expected=preview['fingerprint'],approved_deliveries=[[p,'email'] for p in people])
    crew.run(office.req,**common,**options)
    for message in office.envelopes:
        original=people.index(next(p for p in people if message['to'][0]==p.lower()+'@example.test'))
        for key in ('html','text'):
            assert 'Bring badges' in message[key]
            assert ('Pick up hinges' in message[key])==(original==0)
            assert ('Meet the manager' in message[key])==(original==1)
    crew.run(office.req,**common,**options)
    assert len(office.envelopes)==2
    with pytest.raises(HTTPException):
        crew.run(office.req,**dict(common,recipient_ids=people[:1]),preview=True)

def test_standalone_technician_review_stays_with_its_customer(make_context, monkeypatch):
    from test_moses_569_technician_review import historical_review
    ctx = make_context('invoice', 'office')
    ctx.doc.update(job_id='', job_number='', customer_id='own')
    accounts = [
        dict(id='own', company_name=ctx.doc['customer'], invoice_email='ap@example.test'),
        dict(id='other', company_name='Other Site', email='other@example.test'),
    ]
    ctx.request.app.state.crm_store = SimpleNamespace(list_customers=lambda: accounts, list_contacts=lambda: [])
    monkeypatch.setattr(mail, '_staff_contact_choices', lambda request: [dict(email='officecopy@example.test')])
    assert mail.preview(ctx.request, 'invoice', ctx.number)['to_recipients'] == ['ap@example.test']
    proposal = historical_review(ctx.request, 'invoice', ctx.number, {'cc': ''})
    assert proposal['to_recipients'] == ['ap@example.test']
    ctx.request.state.auth_role = 'tech'
    with pytest.raises(HTTPException) as wrong_account:
        mail.propose(ctx.request, 'invoice', ctx.number, {'to': 'other@example.test', 'cc': ''})
    assert wrong_account.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        mail.decide(ctx.request, proposal['id'], True)
    assert denied.value.status_code == 403 and not ctx.calls
    ctx.request.state.auth_role = 'office'
    assert [row['id'] for row in mail.review_queue(ctx.request)['items']] == [proposal['id']]
    result = mail.decide(ctx.request, proposal['id'], True)
    assert result['sent'] and not ctx.writes


def test_other_workspace_cannot_supply_a_standalone_document(make_context):
    ctx = make_context()
    ctx.doc.update(job_id='', job_number='', platform='sdc')
    with pytest.raises(HTTPException) as error:
        mail.preview(ctx.request, ctx.kind, ctx.number)
    assert error.value.status_code == 409 and not ctx.calls
