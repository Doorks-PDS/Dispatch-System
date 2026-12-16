import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as assistant, pds_moses_center as center, sdc_accounting as atlas
from app.services import sdc_mail_intake
from test_moses_center_741 import ctx, row
from test_sdc_atlas_inbox_772 import make


def edit_case(req, case, **changes):
    with center.database(req) as db:
        raw, = db.execute('SELECT data FROM cases WHERE id=?', (case['id'],)).fetchone()
        updated = {**json.loads(raw), **changes}
        db.execute('UPDATE cases SET data=? WHERE id=?', (json.dumps(updated), case['id']))
    return updated


def move(req, case, folder, **others):
    return center.file_inquiry(req, case['id'], center.InboxFiling(
        version=case['version'], folder=folder, related_versions=others))


@pytest.mark.parametrize('state', ['Review','Approved','Resolved','Denied'])
def test_file_and_restore_keeps_business_record(ctx, state):
    req, job = ctx
    msg = edit_case(req, row(req), state=state, job_id=job['id'], reply_id='sent-example', reply_owner='reviewer')
    for folder in ('Reviewed', 'Trash', 'Inbox'):
        older = msg
        msg = move(req, msg, folder)
        assert msg['state'] == state and msg['job_id'] == job['id'] and msg['reply_id'] == 'sent-example'
        assert msg['inbox_folder'] == folder and msg['version'] == older['version'] + 1
        with pytest.raises(HTTPException) as err:
            move(req, older, 'Trash')
        assert err.value.status_code == 409
        assert center.index(req)['items'][0]['inbox_folder'] == folder
    req.session['active_platform']='sdc'
    with pytest.raises(HTTPException) as denied:
        move(req,msg,'Reviewed')
    assert denied.value.status_code == 403


def test_only_displayed_thread_messages_filed_together(ctx):
    req,_ = ctx
    a,b,c = [edit_case(req, row(req,source=k), thread_key=k if k=='other' else 'thread')
             for k in ('a','b','other')]
    with pytest.raises(HTTPException):
        move(req,a,'Reviewed',**{b['id']:b['version'],c['id']:c['version']})
    assert all(not m.get('inbox_folder') for m in center.index(req)['items'])
    move(req,a,'Reviewed',**{b['id']:b['version']})
    fresh=edit_case(req,row(req,'later',subject='A new response'),thread_key='thread')
    result=assistant._reviewed_chat(assistant.Message(message="What's still in my review pile?"),req)
    assert '2 messages' in result['answer'] and fresh['subject'] in result['answer']


def test_unique_matching_po_requires_same_customer_and_consistent_jobsite(ctx):
    req, job = ctx
    jobs = req.app.state.calendar_store
    jobs.update_job(job['id'],{'po_number':'ABC-1470'})
    case=edit_case(req,row(req),customer=job['customer'],address=job['address'],po_number='ABC-1470',intake_reviewed=True)
    def match():
        return center.search_po_jobs(req,'ABC-1470',case['id']).get('direct_match_id')
    assert match() == job['id']
    edit_case(req,case,address='9191 Another Street')
    assert not match()
    edit_case(req,case,address=job['address'],customer='Different customer')
    assert not match()
    edit_case(req,case,address=job['address'],customer=job['customer'])
    jobs.create_job({'customer':'Another buyer','date':'2026-12-16','job_number':'1126-78','po_number':'ABC-1470','kind':'dispatch'})
    assert not match()


def test_atlas_inbox_folder_preserves_filed_bill_and_chat(ctx):
    req,_=ctx
    req.session['active_platform']='sdc'
    ident=make(req)
    old=atlas.mail_ticket(req,ident)
    filed=atlas.review_mail(req,ident,atlas.MailReview(**{**old['fields'],'version':old['version'],'action':'file','kind':'Supplier bill'}))
    assert filed['record_id']
    for folder in ('Reviewed','Trash','Inbox'):
        filed=atlas.file_ticket(req,ident,atlas.MailFolder(folder=folder,version=filed['version']))
        assert filed['state']=='Filed' and filed['record_id'] and filed['inbox_folder']==folder
        reply=sdc_mail_intake.chat(req,SimpleNamespace(message='Show my review pile'))
        assert (ident in [r.get('case_id') for r in reply['navigation']]) == (folder=='Inbox')
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException):
        atlas.file_ticket(req,ident,atlas.MailFolder(folder='Trash',version=filed['version']))
