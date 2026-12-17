import pytest
from fastapi import HTTPException
from app.routers import atlas_campaigns as campaigns, pds_moses_center as center
from app.services import atlas_campaigns as desk, atlas_campaign_research as research, office_email_writing as writing
from app.services import pds_estimate_replies as replies, pds_intake_evidence as evidence, sdc_mail_intake as inbox
from test_campaign_inbox_793 import admin
from test_sdc_atlas_inbox_772 import req, make, PAID, review
from test_pds_conversation_615 import ctx

APPROVAL = ('Thank you for the update. Please move forward as proposed.\nPlease invoice against PO12345. '
            'Include the PO number on the invoice so it processes without delay.\n'
            'Let me know if you need anything else from me to get started.\nBest regards,\nCustomer')
SITE = "Re: PO 1234 | 500 Sample Dr | Priority - rear entrance closer"

def classify(subject,body,files=()):
    return center.classify(center.Input(subject=subject,body=body,sender='buyer@example.test'),'',files)

@pytest.mark.parametrize('text,accepted',[
    ('All set for will call',True), ('All set for will call.\nThanks!',True), ('All set for will call?',False),
    ('Not all set for will call',False), ('All set for will call if the part arrives',False)])
def test_pickup_confirmation(text,accepted):
    assert (classify('Re: PO-00023',text)['kind']=='Will-call pickup')==accepted

@pytest.mark.parametrize('suffix,accepted',[
    ('',True), ('\nFrom: Office\nPlease invoice against PO222.',True),
    ('\nPlease invoice against PO9000.',False), ('\nOnly if the price holds.',False)])
def test_approval_and_billing_instructions(suffix,accepted):
    result=classify('Re: Estimate RE00174',APPROVAL+suffix)
    assert (result['kind']=='Estimate approval')==accepted
    if accepted:
        assert replies.requested_billing_po(APPROVAL+suffix)=='PO12345'
        assert 'PO12345' in center.suggested_reply({**result,'subject':'Re: Estimate RE00174','body':APPROVAL,'sender':'buyer@example.test'})

@pytest.mark.parametrize('sender,files,expected',[
    ('buyer@example.test',['signed.pdf'],True),('buyer@example.test',[],False),
    ('office@prioritydoors.com',['signed.pdf'],False),('buyer@example.test',['logo.jpg'],False)])
def test_returned_signed_po(sender,files,expected):
    message='The fully executed copy is attached, thanks!'
    assert evidence.returned_customer_po(SITE,message,sender,files)==expected
    if expected: assert classify(SITE,message,files)['kind']=='Customer purchase order'

def test_portal_statement_notice():
    assert classify('Monthly Statement Notification','Your monthly statement for your account is now available.')['kind']=='Financial statement'
    assert classify('Payment question','Can I pay our invoice?')['kind']!='Financial statement'

@pytest.mark.parametrize('linked,existing',[(False,''),(True,''),(True,'PO12345'),(True,'PO9000')])
def test_record_billing_po_only_on_approved_work(ctx,linked,existing):
    request,_=ctx
    store=request.app.state.calendar_store
    job=store.create_job(dict(kind='dispatch',customer='Sample',date='2026-12-01',status='Quote Sent',po_number=existing)) if linked else {}
    doc=dict(number='RE00174',customer='Sample',work='Replace rear closer.',job_id=job.get('id',''))
    actor={'id':'office','name':'Office'}
    if existing=='PO9000':
        with pytest.raises(HTTPException,match='differs'):replies.work(request,doc,actor,apply=True,billing_po='PO12345')
        assert store.get_job(job['id'])['po_number']==existing
        return
    plan=replies.work(request,doc,actor,billing_po='PO12345')
    assert plan['billing_po']=='PO12345'
    saved=replies.work(request,doc,actor,apply=True,description='Replace rear closer.',billing_po='PO12345')
    assert store.get_job(saved['id'])['po_number']=='PO12345'

def test_demo_persists_without_contacting_company(tmp_path,monkeypatch):
    req=admin(tmp_path)
    lead=dict(company='Sample Door Shop',fit='Repairs commercial doors',source='https://example.test',email='info@example.test')
    monkeypatch.setattr(research,'search',lambda *_:[lead])
    ident=research.run(tmp_path,research.save_brief(tmp_path,'Door companies','Manual'))['id']
    calls=[]
    def generate(workspace,instructions,facts,fields):
        calls.append(fields)
        if 'walkthrough' in fields:return dict(walkthrough='Show the two visits to replace a closer.',question='How do you track parts?')
        return dict(subject='Example',body='The Sample Door Shop endorses this.')
    monkeypatch.setattr(writing,'generate',generate)
    first=campaigns.prepare_demo(req,ident,0)
    assert first['generated'] and first['offer']=='Door service software'
    assert campaigns.prepare_demo(req,ident,0)==first and len(calls)==1
    summary=desk.summary(tmp_path)
    assert summary['reports'][0]['demos']['0']==first and not summary['drafts']
    with pytest.raises(HTTPException,match='unavailable'):campaigns.prepare_demo(req,ident,-1)
    with pytest.raises(HTTPException,match='unavailable'):campaigns.prepare_demo(req,'missing',0)
    result=campaigns.compose(req,campaigns.WritingBrief(offer=first['offer'],report_id=ident))
    assert not result['generated'] and lead['company'] not in result['body']
    req.session['active_platform']='pds'
    route=next(r for r in campaigns.router.routes if r.endpoint is campaigns.prepare_demo)
    guard=next(d.call for d in route.dependant.dependencies if d.call is campaigns._atlas_marketing_guard)
    with pytest.raises(HTTPException):guard(req)

def test_atlas_duplicate_visible_before_opening(req):
    first=make(req,PAID,'Your receipt')
    review(req,first,'file',paid=True)
    second=make(req,PAID,'Your receipt')
    row=next(r for r in inbox.listing(req)['items'] if r['id']==second)
    assert row['expense_match_count']==1
    assert row['state']=='Review' and not row['filed_in']


@pytest.mark.parametrize('subject,body,prior,expected,files',[
    ('Re: PO-00023','All set for will call','Purchase order correspondence','Will-call pickup',[]),
    (SITE,'The fully executed copy is attached, thanks!', 'Purchase order correspondence','Customer purchase order',['signed.pdf']),
    ('Re: Estimate RE00174','Hi Moses,\n\n'+APPROVAL,'Estimate correspondence','Estimate approval',[]),
    ('Monthly Statement Notification','Your monthly statement for your account is now available.',
     'Payment inquiry','Financial statement',[]),
])
def test_refresh_filed_suggestions_once_without_reopening_or_touching_links(ctx,subject,body,prior,expected,files):
    import json
    request,_=ctx
    with center.database(request) as db:
        center.prepare_existing_inquiries(db,request)
        db.execute("DELETE FROM intake_updates WHERE name='office-followups-7951'")
        base=dict(subject=subject,body=body,sender='buyer@example.test',kind=prior,
                  lane=center.destination(prior),routing_pending=True,version=2,thread_key='thread',
                  state='Review',inbox_folder='Reviewed',history=[dict(action='Moved to Reviewed')],
                  files=[dict(id='original',name=name,excerpt='') for name in files])
        variants=[{},dict(state='Resolved',history=[dict(action='Resolve')]),dict(inbox_folder='Inbox',history=[]),
                  dict(owner='Staff'),dict(job_id='job'),dict(reply_id='reply'),dict(bill_id='bill'),
                  dict(expense_id='expense'),dict(intake_reviewed=True),dict(inbox_folder='Trash'),
                  dict(history=[dict(action='Save review')]),dict(signature_review=True)]
        before={}
        for n,changes in enumerate(variants):
            ident=str(n)
            row={**base,**changes,'id':ident}
            db.execute('INSERT INTO cases VALUES(?,?,?)',(ident,'old-'+ident,json.dumps(row)))
            before[ident]=row
        center.prepare_existing_inquiries(db,request)
        center.prepare_existing_inquiries(db,request)
        for ident,raw in db.execute('SELECT id,data FROM cases'):
            row=json.loads(raw)
            if int(ident)>=3:
                assert row==before[ident]
                continue
            assert row['version']==3 and row['kind']==expected and row['lane']==center.destination(expected)
            for key in ('state','history','files','inbox_folder','subject','body','sender','thread_key'):
                assert row[key]==before[ident][key]
            if expected=='Estimate approval':
                assert row['po_number']=='PO12345' and not row['routing_pending']
            if expected=='Customer purchase order':
                assert row['address']=='500 Sample Dr' and row['scope']=='rear entrance closer'
                assert not row['routing_pending']


@pytest.mark.parametrize('verified,attempt', [
    ('We’ll check availability.','Your appointment is set.'),
    ('We’ll check with dispatch.','The technician is on the way.'),
    ('We’ll check with dispatch.','We will dispatch someone this afternoon.'),
    ('We’ll check on the part.','The part has been ordered.'),
    ('We’ll follow up.','We’ll follow up next week.'),
    ('We’ll follow up.','Go to www.example.com to proceed.'),
    ('The visit is not confirmed.','The visit is confirmed.'),
    ('Your order is in transit.','We have your order.'),
    ('We will reference PO12345.','We will reference PO23456.'),
])
def test_rewrite_keeps_verified_status_timing_and_po(monkeypatch,verified,attempt):
    monkeypatch.setattr(writing,'generate',lambda *_:dict(body=attempt))
    source=dict(subject='Order update',body='Please confirm.',sender='buyer@example.test')
    assert writing.reply_copy('pds',source,verified)==dict(body=verified,generated=False)


@pytest.mark.parametrize('greeting',['Hi Moses,\n\n','Hello team,\r\n','Good morning,\n','Hi,\n'])
@pytest.mark.parametrize('condition',['','\nOnly if the price holds.','\nPlease hold.'])
def test_greeting_before_customer_decision(greeting,condition):
    message=greeting+APPROVAL.replace('on the invoice','on the\ninvoice').replace('anything else','anything\nelse')+condition
    result=classify('Re: Estimate #RE00174 - Sample',message)
    assert (result['kind']=='Estimate approval')== (not condition)
    if not condition:
        assert result['po_number']=='PO12345'


@pytest.mark.parametrize('number,expected',[('PO-00023','PO-00023'),('1234','PO 1234')])
def test_purchase_order_excerpt_shows_one_prefix(number,expected):
    row=dict(subject='Re: Purchase Order',sender='office@example.test',kind='Will-call pickup',
             body='All set for will call.',po_number=number)
    assert center.reading.case_view(row)['request_excerpt']=='Will-call pickup · '+expected
