from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from app.routers import atlas_campaigns as campaign, pds_moses_center as center
from app.services import atlas_campaign_research as research, atlas_campaigns as desk, office_email_writing as writing
from test_moses_center_741 import row, decide
from test_pds_conversation_615 import ctx


def admin(tmp_path):
    return NS(app=NS(state=NS(data_dir=tmp_path)),session={'active_platform':'sdc'},
              state=NS(auth_user={'id':'owner'},auth_role='office_admin'))


def test_research_to_draft_does_not_enroll_or_send(tmp_path,monkeypatch):
    req = admin(tmp_path)
    result = dict(company='Example Door Co.',fit='Commercial closer repairs',email='sales@example.test',source='https://example.test/contact')
    monkeypatch.setattr(research,'search',lambda query,previous:[result])
    brief = research.save_brief(tmp_path,'Independent door contractors in California','Manual')
    report = research.run(tmp_path,brief)
    def draft(workspace, instructions, facts, fields):
        assert workspace == 'sdc' and 'door-service workflow' in facts['facts']
        assert facts['market_examples'] == [{'company':result['company'],'fit':result['fit']}]
        assert result['email'] not in str(facts) and facts['direction']=='Use a closer replacement.'
        return dict(subject='A door repair from call to invoice',body='Follow the parts and labor from the service ticket into billing.')
    monkeypatch.setattr(writing,'generate',draft)
    payload = campaign.WritingBrief(offer='Door service software',direction='Use a closer replacement.',report_id=report['id'])
    copy = campaign.compose(req,payload)
    assert copy['generated'] and copy['body'].endswith('/custom#door-service') and not desk.summary(tmp_path)['drafts']
    with pytest.raises(HTTPException) as missing:
        campaign.compose(req,payload.model_copy(update={'report_id':'wrong'}))
    assert missing.value.status_code==404


def test_writing_settings_restore_and_stale_update(tmp_path):
    req=admin(tmp_path)
    first=campaign.writing_settings(req)
    change=campaign.WritingSettings(revision=0,offer='Business integrations',voice='One concrete example.')
    saved=campaign.update_writing(req,change)
    assert saved['revision']==1 and saved['settings']['voice']==change.voice
    with pytest.raises(HTTPException) as stale:
        campaign.update_writing(req,change)
    assert stale.value.status_code==409
    restored=campaign.restore_writing(req,campaign.RestoreSettings(revision=1,restore=0))
    assert restored['settings']==first['settings'] and restored['revision']==2


@pytest.mark.parametrize('phrase',['Find door companies in Riverside','Research automatic door installers in Temecula',
    'Research Summit Door Service for our software campaign'])
def test_natural_research_is_manual_and_has_no_audience(tmp_path,monkeypatch,phrase):
    monkeypatch.setattr(research,'search',lambda query,prior:[])
    result=campaign.chat(admin(tmp_path),phrase)
    assert result['navigation'][0]['kind']=='research'
    summary=desk.summary(tmp_path)
    assert len(summary['briefs'])==1 and summary['briefs'][0]['cadence']=='Manual' and not summary['drafts']


@pytest.mark.parametrize('answer,used',[
    ('We can check access for the closer repair. Which days work for you?',True),
    ('You are booked for Friday at 8.',False),
    ('The visit is confirmed.',False),
    ('Pay at https://example.test today.',False)])
def test_reply_preserves_schedule_uncertainty_and_signature(monkeypatch,answer,used):
    monkeypatch.setattr(writing,'generate',lambda *a:{'body':answer})
    source=dict(subject='Closer repair visit',body='Can someone look at the closer?',sender='Site <site@example.test>')
    baseline='We can check access. Which days work for you?\n\nMoses\nPriority Door Systems'
    result=writing.reply_copy('pds',source,baseline)
    assert result['generated']==used
    assert result['body']==(answer+'\n\nMoses\nPriority Door Systems' if used else baseline)


def test_scheduled_estimating_visit_is_a_lead_and_filing_keeps_job(ctx):
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    inquiry=row(req,subject='Please visit to quote the rear door',body='Please have someone look at our rear door to provide an estimate.')
    current=decide(req,inquiry,'Approve routing',kind='Estimate request')
    # Historical classified requests also carry the site-visit flag.
    import json
    with center.database(req) as db:
        record=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(current['id'],)).fetchone()[0])
        record['estimate_review']='site_visit'
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(record),current['id']))
    scheduled=decide(req,current,'Approve schedule',schedule_day='2027-01-04',address='44 Shop Way',customer='Example Site',scope='Inspect rear door closer',site_contact='Site office')
    job=req.app.state.calendar_store.get_job(scheduled['job_id'])
    assert job['kind']=='sales_lead' and job['date']=='2027-01-04'
    for folder in ('Reviewed','Inbox'):
        scheduled=center.file_inquiry(req,scheduled['id'],center.InboxFiling(version=scheduled['version'],folder=folder))
        assert scheduled['job_id']==job['id'] and scheduled['state']=='Approved'


@pytest.mark.parametrize('subject,body,kind,po',[
    ('Fw: Example sent a new Purchase Order PO16095','Process this order. UPS shipping terms and tracking information.','Customer purchase order','PO16095'),
    ('Order Received','In reference to: [EXT] Purchase Order PO-00020\nThank you for purchasing. Your purchase order has been submitted for processing.','Order confirmation','PO-00020'),
    ('Order Received','In reference to: PO-00999\nThank you for purchasing. Your purchase order has been\nsubmitted for processing. Have you ordered accessories?','Order confirmation','PO-00999'),
    ('Order received?','Has my order been received?','Question',''),
    ('Shipment confirmation','Your parts have shipped. Tracking number 123456789012.','Shipment','')])
def test_direction_of_purchase_notices(subject,body,kind,po):
    result=center.classify(center.Input(subject=subject,body=body,sender='Office <office@example.test>'),'')
    assert result['kind']==kind
    assert result['po_number']==po


@pytest.mark.parametrize('state,action',[('Review','Moved to Reviewed'),('Resolved','Resolve')])
def test_correction_keeps_folder_history_and_manual_decisions(ctx,state,action):
    import json
    req,_=ctx
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    data=center.Input(subject='Order Received',body='In reference to: PO-00123\n\nThank you for purchasing. Your purchase order has been\nsubmitted for processing. Have you ordered additional hardware?',sender='Vendor <vendor@example.test>')
    ids=[center.store(req,data,uid,auto_route=True) for uid in ('saved','manual')]
    with center.database(req) as db:
        center.prepare_existing_inquiries(db,req)
        for ident,manual in zip(ids,[False,True]):
            record=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
            record.update(kind='Job status inquiry',routing_pending=True,intake_reviewed=manual,
                          state=state,inbox_folder='Reviewed',history=[{'action':action}])
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(record),ident))
        db.execute("DELETE FROM intake_updates WHERE name='purchasing-notices-7942'")
        center.prepare_existing_inquiries(db,req)
        for ident,kind in zip(ids,['Order confirmation','Job status inquiry']):
            record=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
            assert (record['kind'],record['state'],record['inbox_folder'],record['history'])==(kind,state,'Reviewed',[{'action':action}])


def test_saved_campaign_context_and_older_client_edits(tmp_path,monkeypatch):
    monkeypatch.setattr(research,'search',lambda *_:[])
    report=research.run(tmp_path,research.save_brief(tmp_path,'Door service companies in California','Manual'))
    payload=campaign.Draft(subject='Closer replacements',body='Example.',offer='Door service software',
                           direction='For dispatchers',report_id=report['id'])
    saved=desk.save_draft(tmp_path,payload,'Office')
    legacy=campaign.Draft(subject='Edited subject',body='Example.',version=saved['version'])
    desk.save_draft(tmp_path,legacy,'Office',saved['id'])
    current,=desk.summary(tmp_path)['drafts']
    assert (current['offer'],current['direction'],current['report_id'])==(payload.offer,payload.direction,report['id'])


def test_ai_copy_cannot_claim_notes_order_parts(tmp_path,monkeypatch):
    monkeypatch.setattr(writing,'generate',lambda *_:dict(subject='Shop software',body='When the technician completes a job, their notes automatically update the invoice draft and trigger any parts orders.'))
    result=desk.compose(tmp_path,'Door service software')
    assert not result['generated'] and 'trigger' not in result['body']


@pytest.mark.parametrize('footer,approved',[
    ('Casey Smith\nAssistant Property Manager\ncasey@example.test',True),
    ('Casey Smith\nAssistant Property Manager\ncasey@example.test\nWait for the revised scope.',False),
    ('Subject to new pricing\nCasey Smith\ncasey@example.test',False)])
def test_numbered_estimate_reply_above_signature(footer,approved):
    from app.services.pds_estimate_replies import reference
    assert reference('Re: Estimate #RE00123','Approved RE00123\n\n'+footer)==('RE00123',approved)
