"""Use real private SDC threads, with local drafts and no publishing or provider calls."""
from uuid import uuid4
from unittest.mock import Mock

import pytest

from test_business_assistants_710 import ctx, req, history, studio_chat, assistant_teaching


@pytest.mark.parametrize('prompt,heading,detail,rework', [
    ('Help me design a website for a furniture maker','Website brief','mobile','Add a project gallery above the form.'),
    ('Atlas, please sketch a landing page for onsite workshops','Website brief','mobile','Include a city field.'),
    ('Draft a learning module for supervisors about reviewing estimates','Learning module brief','practice','Add a short quiz on approval.'),
    ('Plan an Atlas Learning course on writing useful instructions','Learning module brief','practice','Remove the quiz and ask learners to compare two answers.'),
    ('Design a storefront page for a local workshop','Website brief','mobile','Use inquiries only for now.'),
])
def test_design_work_stays_in_the_active_draft(req,monkeypatch,prompt,heading,detail,rework):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    dispatch=Mock()
    monkeypatch.setattr(assistant_teaching,'dispatch',dispatch)
    thread=uuid4().hex
    send=studio_chat(req,thread)
    first=send(prompt)
    assert first['workspace']=='sdc' and heading.lower() in first['answer'].lower()
    assert detail in first['answer'].lower()
    turn=uuid4().hex
    revision=send(rework,turn)
    assert send(rework,turn)['answer']==revision['answer']
    assert history(req,thread)['business_design']['requirements']==[prompt,rework]
    recap=send('Read it back')['answer']
    assert heading.lower() in recap.lower() and rework in recap
    send('Undo that')
    assert history(req,thread)['business_design']['requirements']==[prompt]
    assert not first.get('assistant_review')
    dispatch.assert_not_called()


def test_new_creative_brief_keeps_threads_separate(req,monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    a,b=uuid4().hex,uuid4().hex
    course='Plan a training module for new employees on checking totals.'
    site='Design a website for a store selling prints.'
    studio_chat(req,a)(course)
    studio_chat(req,b)(site)
    assert course not in studio_chat(req,b)('Read it back')['answer']
    assert history(req,a)['business_design']['requirements']==[course]
    assert history(req,b)['business_design']['requirements']==[site]
