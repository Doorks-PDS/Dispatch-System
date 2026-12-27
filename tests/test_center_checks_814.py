"""Synthetic-only verification of one-time internal probes and scoped evidence."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.routers import pds_moses_center as center
from app.services import (center_checks as checks, moses_agent, office_mail_health as mail,
                          assistant_dialogue)
from test_sdc_atlas_inbox_772 import req
from test_pds_conversation_615 import ctx


def setup_probe(req,monkeypatch):
    key=str(uuid4())
    monkeypatch.setenv('DOORKS_CENTER_CHECK_814',key)
    monkeypatch.setenv('SDC_INBOUND_ATLAS','atlas@team.resend.app')
    req.app.state.office_delivery_observations={}
    submit=Mock(return_value=str(uuid4()))
    monkeypatch.setattr(checks.delivery,'submit',submit)
    monkeypatch.setattr(mail,'_check',lambda *a:'delivered')
    monkeypatch.setattr(checks,'_web',lambda p:True)
    return key,submit


def test_real_routes_internal_only_once(req,monkeypatch,caplog):
    key,submit=setup_probe(req,monkeypatch)
    with caplog.at_level('INFO'):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _:checks.once(req.app),range(2)))
        submit.assert_called_once()
        payload=submit.call_args.args[0]
        assert payload['to']==['atlas@team.resend.app'] and 'atlas@example.test' in payload['from']
        assert payload['reply_to']==payload['to'][0] and not payload.get('cc')
        monkeypatch.setattr(center,'provider',lambda _:dict(subject=payload['subject'],
            text=payload['text'],to=payload['to'],**{'from':payload['from']}))
        message={'type':'email.received','data':{'email_id':str(uuid4()),'to':payload['to']}}
        for _ in range(2):
            assert center.receive(req,message)=={'tracked':True,'internal_check':True}
    assert 'received by Atlas Center' in caplog.text
    assert key not in caplog.text and '@team.resend.app' not in caplog.text and 'atlas@example.test' not in caplog.text
    with checks.inbox.database(req) as db:
        assert not db.execute('SELECT 1 FROM tickets').fetchone()
        assert not db.execute('SELECT 1 FROM replies').fetchone()
    for sender,body in [('other@example.test',checks.BODY),('atlas@example.test','Need a quote')]:
        assert not checks.returned(req,center.Input(sender=sender,subject=payload['subject'],body=body))


@pytest.mark.parametrize('address',['customer@example.test','atlas@team.resend.app.example.test','moses@team.resend.app'])
def test_never_probe_an_external_or_moses_address(req,monkeypatch,address):
    key,submit=setup_probe(req,monkeypatch)
    monkeypatch.setenv('SDC_INBOUND_ATLAS',address)
    checks.once(req.app)
    submit.assert_not_called()


def test_disabled_by_default_and_no_retry_on_unknown(req,monkeypatch):
    key,submit=setup_probe(req,monkeypatch)
    for invalid in ('','bad','1234'):
        monkeypatch.setenv('DOORKS_CENTER_CHECK_814',invalid)
        checks.once(req.app)
    submit.assert_not_called()
    monkeypatch.setenv('DOORKS_CENTER_CHECK_814',key)
    submit.side_effect=OSError()
    checks.once(req.app)
    checks.once(req.app)
    submit.assert_called_once()


def test_explicit_web_configuration_and_isolated_checks(monkeypatch):
    monkeypatch.delenv('DOORKS_MOSES_WEB_SEARCH_ENABLED',raising=False)
    monkeypatch.setenv('SDC_ATLAS_WEB_SEARCH_ENABLED','false')
    monkeypatch.setenv('DOORKS_PDS_PUBLIC_SEARCH_ENABLED','true')
    assert moses_agent.web_enabled('pds')
    assert not moses_agent.web_enabled('sdc') and not moses_agent.web_enabled('doorks')
    def research(r,text,p):
        from app.services.public_research import topic
        from app.services.assistant_fallback import internal_subject
        assert r.session=={'active_platform':p} and not hasattr(r,'app')
        assert topic(text) and not internal_subject(r,topic(text),p)
        return {'research_sources':[{}]}
    monkeypatch.setattr(assistant_dialogue,'public_search',research)
    assert checks._web('pds') and checks._web('sdc')


def test_history_respects_holds_deduplicates_and_stops_after_errors(req,monkeypatch):
    key,submit=setup_probe(req,monkeypatch)
    refs=[str(uuid4()) for _ in range(10)]
    from pathlib import Path
    path=Path(req.app.state.data_dir)/'moses_pds_document_delivery_actions.json'
    path.write_text(json.dumps([dict(state='sent',provider_message_id=k) for k in refs+refs]+
                               [dict(state='uncertain'),dict(state='pending')]))
    snap=path.read_bytes()
    lookup=Mock(side_effect=['delivered','bounced',None,None,None])
    monkeypatch.setattr(mail,'_check',lookup)
    monkeypatch.setattr(checks.time,'sleep',lambda _:None)
    report=checks._history(req.app)['pds']['documents']
    assert lookup.call_count==5 and path.read_bytes()==snap
    assert report==dict(uncertain=1,draft=1,delivered=1,bounced=1,accepted=8)
    submit.assert_not_called()
