"""Dictated findings should survive a noisy model response and reach the right draft."""
import asyncio
import json
from types import SimpleNamespace as NS

import httpx
import pytest

from app.routers.moses import assist_form
from app.services.pds_field_narrative import proposed_labor
from app.services.pds_moses_batch import build
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def draft(monkeypatch, text):
    # Simulate a model confusing the hours already spent with the return allowance.
    async def respond(request):
        fields = {"recommendations":"Adjust the latch.", "time_required":"4 hours, single tech"}
        return httpx.Response(200, request=request,
                              json={"output":[{"content":[{"type":"output_text","text":json.dumps(fields)}]}]})

    client=httpx.AsyncClient(transport=httpx.MockTransport(respond),trust_env=False)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setenv("OPENAI_API_KEY", "isolated-model-fixture")
    req=NS(state=NS(auth_user={"role":"tech"}))
    fields=asyncio.run(assist_form(req,dict(form_type="recommendation",transcript=text)))["fields"]
    # The document builder uses a different, synchronous client. Keep that offline.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return dict(form_kind="recommendation", recommendations=fields["narrative"], time_required=fields["time_required"])


@pytest.mark.parametrize("statement,hours,crew", [
    ("Need two and a half hours for two guys.",2.5,True),
    ("Time required is forty-five minutes for one tech.",.75,False),
    ("Allow 1 hour and forty five minutes, crew.",1.75,True),
    ("We need a crew for 1 hr 30 min.",1.5,True),
    ("Two guys for 3 hours.",3,True),
    ("Budget a half hour for one tech.",.5,False),
    ("Allow a quarter of an hour with a single tech.",.25,False),
])
def test_quoted_time_reaches_estimate_without_past_visit_hours(invoice,monkeypatch,statement,hours,crew):
    req,job=invoice
    form=draft(monkeypatch,"Spent four hours onsite. Adjust the latch. "+statement)
    assert proposed_labor([form])[0] == dict(hours=hours,crew=crew)
    editor,_=build(req,dict(job,recommendation_forms=[form]),'estimate')
    labor=[(i['code'],i['qty']) for i in editor['items'] if i['code'] in {'CREW','LABOR'}]
    assert labor == [('CREW' if crew else 'LABOR',hours)]


@pytest.mark.parametrize('statement',[
    'Spent four hours yesterday.', 'Do not quote 2 hours for two technicians.',
    'Allow an hour per opening, two techs.', 'Need 1 hour or two hours with a crew.',
    'Allow 1 hour and ninety minutes, crew.', 'Allow 2 hours, actually 3 for two guys.',
    'We need three techs for two hours.', "Allow 1.5 hours plus 45 minutes with two guys.",
    'Allow a crew for 1 to 3 hours.', 'Only allow 2 hours with a crew if the parts are available.',
    'Worked 4 hours today. The lock needs replacing.', 'One person worked 2 hours yesterday.',
])
def test_unstated_or_conflicting_labor_never_gets_a_model_rate(invoice,monkeypatch,statement):
    req,job=invoice
    form=draft(monkeypatch,statement)
    assert proposed_labor([form])[0] is None
    editor,issues=build(req,dict(job,recommendation_forms=[form]),'estimate')
    assert not editor['items']
    assert any('labor' in issue.lower() for issue in issues)
