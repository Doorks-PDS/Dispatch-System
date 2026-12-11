import hashlib
import json

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from app.services import moses_pds_document_email as mail
from app.services import pds_estimate_replies
from test_moses_center_741 import decide
from test_moses_document_email_format_608 import make_context
from test_pds_conversation_615 import ctx


def test_job_created_from_original_estimate_request_uses_issued_pdf(ctx):
    req,_=ctx
    data=center.Input(subject='Quote request',sender='customer@example.test',body='Can you provide a quote for the rear door?')
    key=center.store(req,data,'fixture-estimate')
    row=center.index(req)['items'][0]
    docs=req.app.state.documents_store
    doc=docs.create_pdf('estimate',{'customer':'Example Co','work':'Proposal Includes - Proposed work\n\nReplace two closers.\n\nPlease allow 1-3 weeks for material delivery and scheduling.','save_key':key+'-test'})
    digest=hashlib.sha256((docs.dir/doc['filename']).read_bytes()).hexdigest()
    owner=req.state.auth_user['id']
    reply_id='b'*32
    folder=req.app.state.data_dir/'pds_business_mail'/hashlib.sha256(owner.encode()).hexdigest()
    folder.mkdir(parents=True)
    (folder/(reply_id+'.json')).write_text(json.dumps({'id':reply_id,'case_id':key,'status':'submitted','provider_id':'local-fixture',
        'estimate_file':doc['filename'],'attachments':[{'filename':doc['filename'],'sha256':digest}]}))
    with center.database(req) as db:
        row.update(reply_id=reply_id,reply_owner=owner)
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),key))
    plan=center.preview_job_scope(req,key)['estimate']
    assert plan['description']=='Replace two closers.'
    with pytest.raises(HTTPException,match='changed'):
        decide(req,row,'Approve job',customer='Example Co',address='37 Example Way',estimate_digest='0'*64)
    saved=decide(req,row,'Approve job',customer='Example Co',address='37 Example Way',estimate_digest=digest,
                 job_description='Replace two closers at the rear entry.')
    job=req.app.state.calendar_store.get_job(saved['job_id'])
    assert job['job_notes']==job['description']=='Replace two closers at the rear entry.'
    assert job['estimate_number']==doc['number'] and saved['scope']==row['scope']


@pytest.mark.parametrize('separate', [False,True])
def test_converted_lead_carries_approved_scope_and_preserves_separate_notes(ctx,separate):
    req,_=ctx
    store=req.app.state.calendar_store
    lead=store.create_job({'kind':'sales_lead','pds_register':True,'date':'2026-12-08','customer':'Example Co','status':'Sales Lead','description':'Please quote this.',
                           'job_notes':'Call before arrival.' if separate else 'Please quote this.'})
    doc={'number':'RE49999','job_id':lead['id'],'customer':'Example Co','work':'Replace two closers.'}
    result=pds_estimate_replies.work(req,doc,req.state.auth_user,apply=True)
    assert result['description']=='Replace two closers.' and result['kind']=='dispatch'
    assert result['job_notes']==('Call before arrival.' if separate else result['description'])


@pytest.mark.parametrize(('kind', 'archive'), [('invoice', 'invoice@prioritydoors.com'), ('estimate', 'estimates@prioritydoors.com')])
@pytest.mark.parametrize('additional', ['', 'copy@example.test'])
def test_reviewed_document_sends_with_displayed_cc(make_context, kind, archive, additional):
    ctx = make_context(kind)
    ctx.doc.update(job_id='', job_number='', service_address='100 Example Road')
    draft = mail.propose(ctx.request, kind, ctx.number, {'to': 'billing@example.test', 'cc': additional})['proposal']
    expected = {archive, additional} if additional else {archive}
    assert set(draft['cc_recipients']) == expected
    assert mail.decide(ctx.request, draft['id'], True)['sent']
    assert set(json.loads(ctx.calls[0].data)['cc']) == expected
    with pytest.raises(HTTPException) as repeat:
        mail.decide(ctx.request, draft['id'], True)
    assert repeat.value.status_code == 409 and len(ctx.calls) == 1


def test_approved_scope_keeps_work_below_scheduling_footer():
    work = ('Proposal Includes – Replace closer.\nPlease allow 1–3 weeks for material delivery and scheduling.\n'
            '****EXCLUDES: HIDDEN CONDITIONS OR SPECIAL SCHEDULING ARRANGEMENTS****\nUse existing fasteners.')
    scope = pds_estimate_replies.approved_scope({'work': work})
    assert scope.split() == 'Replace closer. Use existing fasteners.'.split()
