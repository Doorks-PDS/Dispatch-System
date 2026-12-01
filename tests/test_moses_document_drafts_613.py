"""Persistent working drafts are isolated from official documents and actions."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.services import moses_pds_document_drafts_613 as service
from app.services import moses_pds_document_sources_613 as sources


@pytest.fixture
def setup(tmp_path, monkeypatch):
    job = {'id':'job-613', 'job_number':'1126-613', 'customer':'Example Customer', 'address':'100 Main Street'}
    calendar = tmp_path / 'calendar_jobs.json'
    calendar.write_text(json.dumps({'jobs':[job]}))
    data = tmp_path / 'runtime'
    state = SimpleNamespace(data_dir=data, calendar_store=SimpleNamespace(path=calendar))
    calls = []

    def builder(request, current, kind, details):
        calls.append(deepcopy(getattr(request.state,'moses_user_inputs',[])))
        if details.get('bad'): raise HTTPException(422,'Invalid source selection')
        return {'editor':{'job_id':current['id'], 'job_number':current['job_number'],
                          'customer':current['customer'], 'work':details.get('scope','Reviewed scope'),
                          'items':[{'code':'8600','qty':1,'rate':None}]},
                'missing_fields':['Confirm the exact device and selling price'], 'summary':'Draft estimate',
                'sources':{'job':deepcopy(current), 'price':getattr(state,'price_version',1)},
                'recommendations':[{'field':'labor_type','suggested_value':'single','reason':'Hardware work requires review','requires_confirmation':True}]}

    monkeypatch.setattr(sources,'build_document',builder)

    def request(role='office_admin', workspace='pds'):
        return SimpleNamespace(app=SimpleNamespace(state=state),
                               state=SimpleNamespace(auth_user={'id':'admin-613'},auth_role=role,
                                                     moses_user_inputs=['Furnish and install one exit device.']),
                               session={'active_platform':workspace})
    return request, state, calendar, calls


def test_durable_draft_survives_new_request_without_touching_source_or_numbering(setup):
    request,state,calendar,_=setup
    before=calendar.read_bytes()
    result=service.prepare(request(),'estimate','job-613',{'scope':'Furnish and install an exit device.'})
    saved=result['draft']
    assert result['saved'] and result['created'] and not result['numbered'] and not result['sent']
    assert saved['editor']['items'][0]['rate'] is None
    assert saved['missing_fields']
    reloaded=service.get_draft(request(),saved['id'])['draft']
    assert reloaded == saved
    assert service.list_drafts(request())['count']==1
    assert calendar.read_bytes()==before
    assert sorted(p.name for p in Path(state.data_dir).rglob('*.json'))==['document_drafts_613.json']


def test_retries_and_concurrent_identical_requests_reuse_one_draft(setup):
    request,*_=setup
    with ThreadPoolExecutor(max_workers=6) as pool:
        results=list(pool.map(lambda _: service.prepare(request(),'estimate','job-613',{'scope':'Same scope'}),range(12)))
    assert len({r['draft']['id'] for r in results})==1
    assert sum(r['created'] for r in results)==1
    assert service.list_drafts(request())['count']==1


def test_save_evidence_is_recorded_before_return_and_duplicate_result_returns_card(setup):
    request,*_=setup
    req=request()
    first=service.prepare(req,'estimate','job-613',{})
    assert req.state.moses_document_drafts[0]['id']==first['draft']['id']
    assert not req.state.moses_document_drafts[0]['numbered']
    service.prepare(req,'estimate','job-613',{})
    assert len(req.state.moses_document_drafts)==1


def test_version_conflict_preserves_first_users_edit(setup):
    request,*_=setup
    draft=service.prepare(request(),'estimate','job-613',{'scope':'Original'})['draft']
    update=service.update_draft(request(),draft['id'],1,{'scope':'Reviewed revision'})['draft']
    assert update['version']==2
    with pytest.raises(HTTPException) as error:
        service.update_draft(request(),draft['id'],1,{'scope':'Stale editor'})
    assert error.value.status_code==409
    assert service.get_draft(request(),draft['id'])['draft']['editor']['work']=='Reviewed revision'


def test_changed_source_or_price_blocks_handoff_until_explicit_refresh(setup):
    request,state,calendar,_=setup
    draft=service.prepare(request(),'estimate','job-613',{})['draft']
    assert service.handoff(request(),draft['id'])['verified']
    state.price_version=2
    with pytest.raises(HTTPException) as error: service.handoff(request(),draft['id'])
    assert error.value.status_code==409
    refreshed=service.update_draft(request(),draft['id'],1,{})['draft']
    packet=service.handoff(request(),draft['id'])
    assert packet['version']==refreshed['version']==2
    data=json.loads(calendar.read_text());data['jobs'][0]['address']='200 Changed Street';calendar.write_text(json.dumps(data))
    with pytest.raises(HTTPException) as error: service.handoff(request(),draft['id'])
    assert error.value.status_code==409


def test_saved_user_evidence_reused_for_handoff_not_assistant_claims(setup):
    request,_,_,calls=setup
    req=request();req.state.moses_user_inputs=['Use crew labor for 2 hours.']
    draft=service.prepare(req,'estimate','job-613',{})['draft']
    next_request=request();next_request.state.moses_user_inputs=[]
    service.handoff(next_request,draft['id'])
    assert calls[-1]==['Use crew labor for 2 hours.']
    assert next_request.state.moses_user_inputs==[]
    assert 'evidence' not in draft


def test_invalid_rebuild_does_not_overwrite_existing_draft(setup):
    request,*_=setup
    draft=service.prepare(request(),'estimate','job-613',{})['draft']
    before=service._path(request()).read_bytes()
    with pytest.raises(HTTPException): service.update_draft(request(),draft['id'],1,{'bad':True})
    assert service._path(request()).read_bytes()==before


def test_archive_affects_only_working_copy_and_blocks_old_handoff(setup):
    request,_,calendar,_=setup
    draft=service.prepare(request(),'estimate','job-613',{})['draft']; before=calendar.read_bytes()
    assert service.archive_draft(request(),draft['id'],1)['archived']
    assert service.list_drafts(request())['count']==0
    assert service.get_draft(request(),draft['id'])['draft']['state']=='archived'
    with pytest.raises(HTTPException) as error: service.handoff(request(),draft['id'])
    assert error.value.status_code==409 and calendar.read_bytes()==before


@pytest.mark.parametrize('role,workspace',[('tech','pds'),('office','pds'),('office_admin','sdc'),('office_admin','doorks')])
def test_every_access_is_scoped_before_storage_write(setup,role,workspace):
    request,state,*_=setup
    req=request(role,workspace)
    for operation in (lambda:service.prepare(req,'estimate','job-613',{}),lambda:service.list_drafts(req),lambda:service.get_draft(req,'a'*32),lambda:service.handoff(req,'a'*32),lambda:service.update_draft(req,'a'*32,1,{}),lambda:service.archive_draft(req,'a'*32,1)):
        with pytest.raises(HTTPException) as error:operation()
        assert error.value.status_code==403
    assert not Path(state.data_dir).exists()


@pytest.mark.parametrize('broken',['not json','{}','[{"id":"invalid"}]'])
def test_corrupt_ledger_is_preserved(setup,broken):
    request,*_=setup
    path=service._path(request());path.parent.mkdir(parents=True);path.write_text(broken)
    with pytest.raises(HTTPException) as error: service.prepare(request(),'estimate','job-613',{})
    assert error.value.status_code==503 and path.read_text()==broken


def test_missing_duplicate_or_malformed_job_does_not_create_draft(setup):
    request,_,calendar,_=setup
    data=json.loads(calendar.read_text());data['jobs'].append(data['jobs'][0]);calendar.write_text(json.dumps(data))
    with pytest.raises(HTTPException) as error: service.prepare(request(),'estimate','job-613',{})
    assert error.value.status_code==503
    assert not service._path(request()).exists()


@pytest.mark.parametrize('details',[{'rate':float('nan')},{'scope':'x'*24001},['not an object']])
def test_invalid_payload_never_enters_ledger(setup,details):
    request,*_=setup
    with pytest.raises(HTTPException) as error: service.prepare(request(),'estimate','job-613',details)
    assert error.value.status_code==422 and not service._path(request()).exists()


def test_official_document_link_requires_same_job_and_type_and_is_idempotent(setup):
    request,state,_,_=setup
    draft=service.prepare(request(),'estimate','job-613',{})['draft']
    docs={'RE00613.pdf':{'filename':'RE00613.pdf','number':'RE00613','type':'estimate','job_id':'job-613'},
          'wrong.pdf':{'number':'JS00614','type':'invoice','job_id':'job-613'},
          'other.pdf':{'number':'RE00615','type':'estimate','job_id':'other-job'}}
    state.documents_store=SimpleNamespace(get_document=lambda name:deepcopy(docs.get(name)))
    for name in ['wrong.pdf','other.pdf','../RE00613.pdf']:
        with pytest.raises(HTTPException):service.link_saved_document(request(),draft['id'],1,name)
    first=service.link_saved_document(request(),draft['id'],1,'RE00613.pdf')
    retry=service.link_saved_document(request(),draft['id'],1,'RE00613.pdf')
    assert first['saved_document']['verified'] and not first['duplicate'] and retry['duplicate']
    assert service.list_drafts(request())['count']==0
    public=service.get_draft(request(),draft['id'])['draft']
    assert public['state']=='filed' and public['numbered'] and not public['sent']
    assert public['saved_document']['number']=='RE00613'
    with pytest.raises(HTTPException):service.handoff(request(),draft['id'])
    docs.clear()
    with pytest.raises(HTTPException):service.get_draft(request(),draft['id'])


def test_manual_field_attestation_survives_handoff_but_model_patch_cannot_inherit_it(setup,monkeypatch):
    request,_,_,_=setup
    original=sources.build_document
    attestations=[]
    def builder(req,job,kind,details):
        attestations.append(deepcopy(getattr(req.state,'moses_document_human_details',{})))
        return original(req,job,kind,details)
    monkeypatch.setattr(sources,'build_document',builder)
    req=request();req.state.moses_document_human_details={'labor_hours':2,'freight_amount':25}
    draft=service.prepare(req,'estimate','job-613',{'labor_hours':2,'freight_amount':25})['draft']
    service.handoff(request(),draft['id'])
    assert attestations[-1]=={'labor_hours':2,'freight_amount':25}
    service.update_draft(request(),draft['id'],1,{'freight_amount':500})
    assert attestations[-1]=={'labor_hours':2}
    assert 'human_details' not in service.get_draft(request(),draft['id'])['draft']
