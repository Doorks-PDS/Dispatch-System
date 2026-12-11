from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.services import pds_business_mail as mail, moses_business_mail as spoken
from app.services.pds_conversation_tasks import intent
from app.routers import doorks_assistant as chat
from test_pds_conversation_615 import ctx, Conversation


@pytest.fixture
def office(ctx,monkeypatch):
    r,_ = ctx
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM','noreply@example.test')
    monkeypatch.setenv('PDS_GENERAL_REPLY_TO','reception@example.test')
    monkeypatch.setenv('MOSES_EMAIL_PROVIDER','resend')
    monkeypatch.setenv('RESEND_API_KEY','re_fake_test_only')
    s=r.app.state
    suppliers=s.data_dir/'pds_suppliers'
    suppliers.mkdir(exist_ok=True)
    (suppliers/'records.json').write_text(json.dumps([dict(name='SecLock',id='s1',email='quotes@example.test')]))
    s.users_store=SimpleNamespace(list_users=lambda:[dict(id='j',name='Jason Office',email='jason@example.test',role='office_admin')])
    s.crm_store=SimpleNamespace(list_customers=lambda:[dict(company_name='Acme',email='front@example.test')],
                                list_contacts=lambda:[dict(name='Sam Fox',company_name='Acme',email='sam@example.test')])
    outgoing=[]
    def deliver(req,timeout):
        assert req.get_header('Idempotency-key').startswith('pds-business-')
        outgoing.append(json.loads(req.data.decode()))
        result=BytesIO(b'{"id":"test-accepted"}')
        result.status=200
        return result
    monkeypatch.setattr(mail.transport,'urlopen',deliver)
    return r,outgoing


def turn(c,text):
    result=chat.chat(c.payload(text),c.r)
    c.version=result.get('task_version',c.version)
    return result


def test_rfq_cross_channel_history_and_approval(office):
    r,out=office
    c=Conversation(r)
    review=turn(c,'Ask SecLock for a quote on two 311 closers and CC Jason.')
    row=mail.load(r,review['business_email_id'])
    assert set(row['cc'])=={'jason@example.test','estimates@prioritydoors.com','invoice@prioritydoors.com','reception@prioritydoors.com'} and row['to']==['quotes@example.test']
    assert 'two 311 closers' in row['body'] and review['task_decision']['approve']=='Yes, send email'
    assert 'jason' not in row['body'].rsplit('\n\n',1)[0].lower() and not out
    lookup=turn(Conversation(r),'Did I already email SecLock for pricing?')
    assert 'unsent' in lookup['answer'] and lookup['business_email_matches'][0]['id']==row['id']
    approval=c.payload('yes')
    with ThreadPoolExecutor(3) as pool:
        results=list(pool.map(lambda _: chat.chat(approval,r),range(3)))
    assert all('submitted' in result['answer'].lower() for result in results)
    assert len(out)==1 and out[0]['text']==row['body']
    assert out[0]['reply_to']=='moses@prioritydoors.com'
    received=turn(Conversation(r),'Did I already ask SecLock for pricing?')
    assert 'Submitted to Resend' in received['answer']
    assert not turn(Conversation(r),'Did I already email CRL for pricing?').get('business_email_matches')


def test_actual_payload_and_attachment_and_replay(office):
    r,out=office
    key=uuid4().hex
    f=mail.files.save(r,key,'takeoff.pdf',b'%PDF-1.4\ntest\n%%EOF')
    row=mail.save(r,key,mail.Draft(to='one@example.test; two@example.test',cc='ONE@example.test; three@example.test;four@example.test',subject='Drawings',body='Review the attached takeoff.',attachment_ids=[f['id']]))
    with ThreadPoolExecutor(3) as pool:
        rows=list(pool.map(lambda _:mail.submit(r,key,row['version']),range(3)))
    assert len(out)==1 and all(x['status']=='submitted' for x in rows)
    assert out[0]['from']=='moses@prioritydoors.com' and out[0]['to']==['one@example.test','two@example.test'] and out[0]['cc']==['three@example.test','four@example.test','estimates@prioritydoors.com','invoice@prioritydoors.com','reception@prioritydoors.com']
    assert out[0]['attachments'][0]['filename']=='takeoff.pdf'


def test_cross_account_stale_edits_and_provider_failure(office,monkeypatch):
    r,out=office
    c=Conversation(r)
    review=turn(c,'Draft an email to Sam Fox saying the drawings are ready.')
    ident=review['business_email_id']
    row=mail.load(r,ident)
    assert row['to']==['sam@example.test']
    changed=mail.save(r,ident,mail.Draft(version=row['version'],to='front@example.test',subject='Revised',body='Please call the office.'))
    assert 'changed outside chat' in turn(c,'yes')['answer'] and not out
    with pytest.raises(HTTPException,match='latest draft'):mail.submit(r,ident,row['version'])
    r.state.auth_user['id']='other'
    assert not mail.history(r)
    with pytest.raises(HTTPException,match='unavailable'):mail.load(r,ident)
    r.state.auth_user['id']='u-j'
    r.session['active_platform']='sdc'
    with pytest.raises(HTTPException):mail.submit(r,ident,changed['version'])
    r.session['active_platform']='pds'
    r.state.auth_role='tech'
    with pytest.raises(HTTPException):mail.directory(r)
    r.state.auth_role='office_admin'
    def uncertain(*a,**k):raise TimeoutError()
    monkeypatch.setattr(mail.transport,'urlopen',uncertain)
    with pytest.raises(HTTPException,match='uncertain'):mail.submit(r,ident,changed['version'])
    with pytest.raises(HTTPException,match='awaiting provider review'):mail.submit(r,ident,changed['version'])


def test_names_are_never_guessed_and_attachments_are_reviewed(office):
    r,out=office;c=Conversation(r)
    first=turn(c,'Email SecLock and CC Jamie asking for pricing on two 311 closers.')
    assert not first.get('task_decision') and 'Jamie' in first['answer']
    resolved=turn(c,'jamie@example.test')
    assert 'jamie@example.test' in resolved['answer'] and 'two 311 closers' in resolved['answer']
    canceled=turn(c,'no');assert not canceled.get('active_task') and not out
    req=turn(c,'Email SecLock saying please review the attached drawing.')
    assert 'Attach the file' in req['answer'] and not req.get('task_decision')
    file=mail.files.save(r,c.thread,'drawing.pdf',b'%PDF-1.4\n%%EOF')
    payload=c.payload('Here is the drawing');payload.task_context.attachment_id=file['id']
    review=chat.chat(payload,r)
    assert 'drawing.pdf' in review['answer'] and review['task_decision'] and not out


@pytest.mark.parametrize(('words','kind'),[
    ('Request a quote from SecLock for six storefront frames.','business_email'),
    ('Prepare a supplier quote request to CRL for new glass.','business_email'),
    ('Ask CRL to quote two glass panels.','business_email'),
    ('Can you get me a quote from SecLock for two closers?','business_email'),
    ('Draft an email to Jason saying the package came in.','business_email'),
    ('Which jobs need supplier quotes?','supplier_quotes'),
    ('Send estimate RE00075 to the customer.','send'),
    ('Email Tri-City tomorrow that they are the first job.','update'),
    ('Move this job to Friday.','move')])
def test_workflow_routing(words,kind):
    assert intent(words)==kind


def test_directory_drafts_without_recipient_and_ownership(office):
    r,out=office;c=Conversation(r)
    assert {x['kind'] for x in mail.directory(r)}=={'Staff','Supplier','Contact','Customer'}
    incomplete=turn(c,'Draft an email')
    assert incomplete.get('business_email_id') and not incomplete.get('task_decision')
    assert 'What should the email say' in turn(c,'Acme')['answer']
    assert 'front@example.test' in turn(c,'We will send the drawings on Friday.')['answer']
    otherfile=mail.files.save(r,c.thread,'takeoff.pdf',b'%PDF-1.4\n%%EOF')
    r.state.auth_user['id']='someone-else'
    with pytest.raises(HTTPException):mail.save(r,uuid4().hex,mail.Draft(attachment_ids=[otherfile['id']]))
    assert not out


def test_supplier_followup_is_draft_and_team_search_reads_old_rfq(office):
    r,out=office
    req=turn(Conversation(r),'Follow up with SecLock about the storefront takeoff.')
    row=mail.load(r,req['business_email_id'])
    assert 'an update on the storefront takeoff' in row['body'] and 'takeoff' in row['subject'] and not out
    folder=r.app.state.data_dir/'pds_supplier_quotes';folder.mkdir(exist_ok=True)
    (folder/'requests.json').write_text(json.dumps([dict(supplier_name='SecLock',description='Old takeoff',status='awaiting_supplier',delivery_status='accepted_by_provider')]))
    answer=turn(Conversation(r),'Did we already ask SecLock for pricing?')['answer']
    assert 'Shared supplier quote log' in answer and 'Submitted to Resend · SecLock · Old takeoff' in answer and 'Draft · unsent' in answer


def test_cc_me_uses_active_login_address(office):
    r,_=office
    r.state.auth_user['id']='j'
    review=turn(Conversation(r),'Ask SecLock to quote two brackets and CC me.')
    assert 'CC: jason@example.test' in review['answer']


def test_named_email_and_add_copy_keep_previous_address(office):
    r,out=office;c=Conversation(r)
    first=turn(c,'Could you send SecLock an email asking them for pricing on two frames and CC Jason.')
    row=mail.load(r,first['business_email_id'])
    assert row['to']==['quotes@example.test'] and 'two frames' in row['body'] and set(row['cc'])=={'jason@example.test','estimates@prioritydoors.com','invoice@prioritydoors.com','reception@prioritydoors.com'}
    changed=turn(c,'Also add Sam Fox to CC')
    assert 'jason@example.test, sam@example.test' in changed['answer'] and not out


def test_general_email_can_mention_a_date_or_invoice(office):
    r,out=office
    for text in ('Email Sam Fox saying the drawings will be ready tomorrow.', 'Email Sam Fox saying the invoice was received.'):
        response=turn(Conversation(r),text)
        assert response['business_email_id'] and 'sam@example.test' in response['answer']
    assert not out
