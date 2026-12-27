"""Synthetic deliveries. A provider observation can never authorize a write to a document."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as chat
from app.services import (center_checks, office_mail_health as health, moses_office_lookup,
    assistant_dialogue as dialogue, public_research, delivery_observations as observations,
    moses_pds_document_email as deliveries)
from test_pds_conversation_615 import ctx
from test_public_research_807 import desk, cite, answer, response


def test_status_cache_does_not_send_and_survives_restart(ctx,monkeypatch):
    req,_=ctx
    root=req.app.state.data_dir
    file=root/'moses_pds_document_delivery_actions.json'
    refs=[str(uuid4()) for _ in range(4)]
    rows=[dict(state='sent',provider_message_id=k,snapshot=dict(kind='invoice',number='JS8150'+str(i),
           subject='private message',to='customer@example.test')) for i,k in enumerate(refs)]
    rows.append(dict(state='uncertain',snapshot=dict(kind='estimate',number='RE90001')))
    file.write_text(json.dumps(rows))
    original=file.read_bytes()
    monkeypatch.setenv('RESEND_API_KEY','synthetic')
    monkeypatch.setattr(health.time,'sleep',lambda x:None)
    check=Mock(side_effect=['bounced','delivered','suppressed','accepted'])
    monkeypatch.setattr(health,'_check',check)
    monkeypatch.setattr(health.requests,'post',Mock(side_effect=AssertionError('No send')))
    first=health.report(req.app,'pds',probe=True)
    assert first['documents']['bounced']==first['documents']['delivered']==1
    req.app.state.office_delivery_observations={}
    view=json.loads(chat.center_delivery('pds',req).body)
    assert '1 bounced' in view['answer']
    assert 'private message' not in str(view) and '@example.test' not in str(view)
    assert {i['number']:i['status'] for i in view['document_checks']}=={
        'JS81503':'bounced','JS81501':'suppressed','RE90001':'uncertain','JS81500':'accepted'}
    assert check.call_count==4
    assert deliveries._delivery_events(req,{refs[3]})=={
        refs[3]:dict(delivery_status='bounced',delivery_event_at=None)}
    assert deliveries._delivery_events(req,{refs[0]})=={}
    assert file.read_bytes()==original and not (root/'moses_resend_delivery_events.json').exists()
    assert b'private message' not in observations.path(root).read_bytes()
    for role in ['tech','office']:
        req.state.auth_role=role
        with pytest.raises(HTTPException):
            health.document_checks(req)


@pytest.mark.parametrize('state', ['failed','bounced','suppressed','complaint'])
def test_later_acceptance_cannot_override_exception(tmp_path,state):
    ref=str(uuid4())
    for candidate in ['delayed','delivered',state,'accepted','delivered','delayed']:
        observations.remember(tmp_path,ref,candidate)
    assert observations.load(tmp_path)=={ref:state}
    assert observations.merge(tmp_path,[ref],{ref:dict(delivery_status='sent_by_provider')})[ref]['delivery_status']==observations.STATES[state]
    assert observations.merge(tmp_path,[ref],{ref:dict(delivery_status='failed')})[ref]==dict(delivery_status='failed')


def test_review_is_optional_one_time_and_cannot_email(ctx,monkeypatch,caplog):
    req,_=ctx
    sent=Mock(side_effect=AssertionError('No messages'))
    monkeypatch.setattr(center_checks.delivery,'submit',sent)
    history=Mock(return_value={})
    monkeypatch.setattr(center_checks,'_history',history)
    prompts=[]
    def public(r,text,platform):
        assert not hasattr(r,'app') and not hasattr(r.state,'auth_user')
        prompts.append((text,platform))
        r.state.web_result='cited'
        return dict(research_sources=[dict(title='private',url='https://example.test')])
    monkeypatch.setattr(dialogue,'public_search',public)
    for key in ('', 'invalid'):
        monkeypatch.setenv('DOORKS_CENTER_REVIEW_816',key)
        center_checks.verify_review(req.app)
    assert not prompts
    key=str(uuid4())
    monkeypatch.setenv('DOORKS_CENTER_REVIEW_816',key)
    with caplog.at_level('INFO'):
        for _ in range(3):
            center_checks.verify_review(req.app)
    assert prompts==[('Search the web for the official W3C HTML standard',p) for p in ['pds','sdc']]
    assert 'cited' in caplog.text and 'private' not in caplog.text and key not in caplog.text
    sent.assert_not_called()
    history.assert_called_once()


@pytest.mark.parametrize("focus",["Find the installation guide online","Find compatible parts online",
                                  "Find examples online","Find the implementation guide online"])
def test_public_followups_keep_subject_only(desk,focus):
    req,p,create=desk
    key=uuid4().hex
    def ask(text):
        return dialogue.research_turn(req,chat.Message(message=text,
            task_context={'thread':key,'turn':uuid4().hex}),p)
    assert ask('Search the web for closer ZX-22')['research_options']
    assert ask(focus)['research_options']
    assert create.call_args.kwargs['input'].startswith('closer ZX-22 ')
    assert create.call_count==2
    assert ask('Check the web for customer invoice JS98712')['internal_lookup']
    assert create.call_count==2


@pytest.mark.parametrize('suffix',['','?utm_source=chatgpt.com'])
def test_markdown_citation_uses_annotations_only(suffix):
    url='https://www.example.test/standard'
    label='[www.example.test]('+url+suffix+')'
    data=response(answer(cite(url),text='Source '+label))
    text,sources=public_research.cited_answer(data)
    assert sources and sources[0]['url']==url and text=='Source [example.test]('+url+')'
    for invalid in ['?other=true','?utm_source=chatgpt.com&other=true','/extra']:
        assert public_research.cited_answer(response(answer(cite(url),text='[valid]('+url+invalid+')')))==('',[])


def test_consulted_links_are_labeled_without_uncited_prose(desk):
    req,p,create=desk
    req.state.web_probe=True
    data=response(answer(text='I sent the messages'))
    data.output[0].action=NS(sources=[NS(type='url',url=k) for k in (
        'http://localhost','https://sec.example.test/page','https://sec.example.test/extra')])
    create.return_value=data
    result=dialogue.public_search(req,'Search the web for standards',p)
    assert result['lookup_status']=='sources_only' and req.state.web_result=='no_annotations'
    assert result['research_sources']==[dict(title='sec.example.test',url='https://sec.example.test/page')]
    assert 'I sent' not in str(result)
    data.output[0].status='failed'
    assert not public_research.search_references(data)


def test_moses_parts_lookup_uses_pds_switch(desk,monkeypatch):
    req,p,create=desk
    monkeypatch.setenv('DOORKS_MOSES_PDS_AGENT_ENABLED','true')
    monkeypatch.setenv('DOORKS_MOSES_WEB_SEARCH_ENABLED','false')
    monkeypatch.setenv('DOORKS_PDS_PUBLIC_SEARCH_ENABLED','true')
    assert moses_office_lookup.web_answer('ZX-22','manufacturer manual')[1]
    monkeypatch.setenv('DOORKS_PDS_PUBLIC_SEARCH_ENABLED','false')
    assert moses_office_lookup.web_answer('ZX-22','manufacturer manual')==('',[])
    create.assert_called_once()
