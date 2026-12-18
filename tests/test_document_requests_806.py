"""Newest-message boundaries for invoice, estimate and account corrections."""
from types import SimpleNamespace
import pytest
from app.services import document_requests as changes, customer_updates, customer_request_parse as profile
from app.services import pds_estimate_revision as revision, sdc_mail_intake as atlas
from app.routers import pds_moses_center as moses
from test_customer_updates_805 import OWNER, office
from test_document_resolve_806 import desk
from test_workflows_795 import APPROVAL
from test_pds_conversation_615 import ctx

ADDRESS='42 Example Way, Suite 5, Irvine, CA 92618'
DEFAULT='Please update our default billing address to '+ADDRESS+'.'
INVOICE='Re: Invoice JS10004'


@pytest.mark.parametrize('prefix',[
    'Please update our default billing address to ',
    'Going forward, please use this bill-to address: ',
    'Can you correct our billing address on file to ',
    'From now on please use the billing address ',
    'Hello, please change the bill-to on our account to ',
])
def test_future_billing_only(prefix):
    body=prefix+ADDRESS+'.'
    assert changes.intent('New address',body) is None
    assert profile.parse('New address',body)==dict(field='billing_address',value=ADDRESS,previous='')
    assert not profile.parse(INVOICE,body)
    assert changes.intent(INVOICE,body)['reason']


def test_default_requires_an_explicit_office_decision(office):
    stores, before, receive=office
    req,p,ident=receive(DEFAULT)
    # A numbered invoice in the subject must prevent an account-level write.
    assert not customer_updates.preview(req,p,ident)
    if p=='pds':
        import json
        with moses.database(req) as db:
            row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
            row['subject']='Account details'
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    else:
        with atlas.database(req) as db:
            db.execute('UPDATE tickets SET subject=? WHERE id=?',('Account details',ident))
    proposal=customer_updates.preview(req,p,ident)
    assert proposal['label']=='Default bill-to address'
    assert stores.customers()==[before]
    change=customer_updates.approve(req,p,ident,proposal['token'])
    assert change['applied'] and ADDRESS in change['draft']
    assert stores.customers()==[dict(before,billing_address=ADDRESS)]
    assert customer_updates.approve(req,p,ident,proposal['token'])['applied']


@pytest.mark.parametrize('template',[
    'Please change the bill-to to {}.',
    'We used the wrong bill-to. Please change it to {}.',
    'Fix the billing address for this invoice only to {}.',
    'Can you update the bill to address on invoice JS10004 to {}?',
    'Please correct the billing address to {} for this invoice only.',
    'Billing address should read {}.',
    'Please change the invoice address to {}.\nThank you,\nCasey',
    'Please update our bill-to address to {}.\nOn August 9, the office wrote:\nPlease use an older address.',
])
def test_single_invoice(template):
    body=template.format(ADDRESS)
    info=changes.intent(INVOICE,body)
    assert info['value']==ADDRESS and not info['reason']
    assert info['number']=='JS10004' and info['field']=='billing_address'
    assert not profile.parse(INVOICE,body)


@pytest.mark.parametrize('message',[
    'Change the invoice address to 42 Example Road.',
    'Do not change our default billing address to '+ADDRESS,
    'Update the service address to '+ADDRESS,
    'Please update our billing address or shipping address to '+ADDRESS,
    'Please change the address on this invoice.',
    'Please correct the bill-to for JS10008 to '+ADDRESS,
    'Please change the bill-to to '+ADDRESS+' and add PO 8888',
    'Please use this billing address if approved: '+ADDRESS,
    'Update the billing address to '+ADDRESS+'\nThanks,\nBut do not change it yet.',
    'Update our default billing address and our terms to '+ADDRESS,
    'Please update all future invoices, bill-to '+ADDRESS,
    'Please change the billing address to Example Street, CA 92345.',
    'Add PO #A-11 or PO #B-44.',
    'Add PO #T-509 and resend the invoice.',
    'Include PO #A-11 instead of A-89.',
    'Change PO #M-901 + credit fee.',
    'Please include PO #A-9 and wire transfer details.',
    'Please change the default billing address to '+ADDRESS+' for this one time only.',
    'Change our default billing address to '+ADDRESS+' and send everything to different@other.test.',
])
def test_ambiguous_or_unsafe(message):
    info=changes.intent(INVOICE,message)
    assert not info or info['reason']
    assert not profile.parse('New account',message)


@pytest.mark.parametrize('text',[
    'Thanks for the update.', 'Any update?', 'Can I get a schedule update?', 'Our appointment changed.',
    'Please create a new estimate for two pivots.', 'No changes please.', 'Approved as is.',
    'Thanks for your update.\nOn Tuesday the office wrote:\nDouble the hinges',
    'Can you give me an update on the proposal?', APPROVAL,
])
def test_not_line_revisions(text):
    assert not changes.intent('Re: Estimate RE00806',text)


@pytest.mark.parametrize('text',['Approved, but add one closer.', 'Remove two if there is room.',
        'We approve.\nThanks,\nPS: remove one hinge.', 'Maybe increase the quantity to 3.',
        'Please add four hinges. '+'Long notes '*130+'Do not proceed.'])
def test_ambiguous_estimate(text):
    assert changes.intent('Re: Estimate RE00806',text)['reason']


def test_real_router_does_not_accept_change_as_approval(ctx):
    req,_=ctx
    for n,command in enumerate(('Approved, but add one pivot.', 'Please double the pivots.', 'Remove the top closer.')):
        subject=f'Re: Estimate RE0{8100+n}'
        ident=moses.store(req,moses.Input(sender=OWNER,subject=subject,body=command),f'revision-{n}',auto_route=True)
        record=next(r for r in moses.index(req)['items'] if r['id']==ident)
        assert record['kind']=='Estimate correspondence' and record['state']=='Review'
        assert 'approval' not in moses.suggested_reply(record,req).lower()
        assert atlas.draft(subject,command,OWNER,'')[1]=='Inquiry'


def test_multi_turn_document_selection(desk):
    first=changes.chat(desk.req,SimpleNamespace(message='Update '+desk.number+' bill-to to '+ADDRESS))
    assert first['navigation'][0]['target']=='document_change'
    prior=[dict(role='assistant',content=first['answer'])]
    more=changes.chat(desk.req,SimpleNamespace(message='Actually, include PO F-302',history=prior))
    assert desk.number in more['navigation'][0]['command']
    assert not changes.chat(desk.req,SimpleNamespace(message='Yes',history=prior))
    assert not changes.chat(desk.req,SimpleNamespace(message='Add PO F-303',history=prior+[dict(role='assistant',content='Other topic')]))


def test_synthetic_document_variants():
    for i in range(120):
        subject=f"Re: Invoice {('JS' if i%2 else 'INV-')}{11000+i}"
        old='\nOn Friday the office wrote:\nPlease add PO #X-090'
        action=['Add','Include','Please list','Please put','Please reference'][i%5]
        request=f'{action} PO #Q-{520+i} on this invoice.'
        info=changes.intent(subject,request+old)
        assert info['value']==f'Q-{520+i}' and not info['reason']
        assert changes.intent(subject,request+' Also include PO #A-080.'+old)['reason']
        estimate=f"Re: Estimate {('RE' if i%2 else 'EST-')}{11000+i}"
        request=['Double','Triple','Remove one','Add two'][i%4]+f' pivot-{i+100}.'
        info=changes.intent(estimate,request+old)
        assert revision.plan(info['instruction'])['operations']
        assert changes.intent(estimate,request+' But only if it fits.')['reason']
