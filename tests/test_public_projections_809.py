"""Offline contracts for the Atlas storefront, public product guide and staff chats."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import atlas_training, doorks_assistant as assistant, doorks_storefront as storefront
from app.services import jesus_threads
from test_atlas_public_chat_612 import public_chat  # Capturing in-process provider, no live requests.
from test_learning_store_805 import shop


def account(tmp_path, platform, role, staff_id='staff-example'):
    user = dict(id=staff_id, role=role, name='Example Private Staff') if role else None
    return SimpleNamespace(
        session=dict(active_platform=platform, selected_ticket='Example private assignment'),
        state=SimpleNamespace(auth_user=user, auth_role=role), headers={},
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)),
        client=SimpleNamespace(host='testclient'),
    )


def test_product_guide_only_uses_public_conversation(public_chat, tmp_path, monkeypatch):
    client, provider = public_chat
    def staff_only(*args, **kwargs):
        pytest.fail('The public product guide should run independently of staff tools.')
    for name in ('allowed', '_saved_chat', 'chat', 'linked_tickets', 'remember_tickets'):
        monkeypatch.setattr(assistant, name, staff_only)
    question = dict(message='Does Atlas support field scheduling?', history=[
        dict(role='user', content='We run service crews.'),
        dict(role='assistant', content='What would you like to organize?'),
    ])
    result = client.post('/doorks-assistant/public/atlas-chat', json=question)
    assert result.status_code == 200
    expected = dict(answer=provider['answer'], scope='public_product_only')
    assert result.json() == expected
    for platform, role in [('pds','office'), ('sdc','office_admin')]:
        signed_in = account(tmp_path,platform,role)
        actual = asyncio.run(assistant.atlas_public_chat(assistant.AtlasPublicQuestion(**question),signed_in))
        assert actual == expected
    assert len(provider['calls']) == 3
    first = provider['calls'][0]['json']
    assert set(first) == {'model','messages','temperature','max_tokens'}
    assert first['messages'][0]['role'] == 'system'
    assert first['messages'][1:] == question['history'] + [dict(role='user',content=question['message'])]
    assert all(call['json'] == first for call in provider['calls'])
    assert not list(tmp_path.iterdir())


def test_catalog_only_exposes_public_metadata_and_checkout_ids(shop,monkeypatch):
    registry = atlas_training.REG
    published = [p for p in registry['products'] if p.get('salesChannel') != 'inquiry']
    product = published[0]['id']
    local_checkout = 'https://checkout.example.test/private-setting'
    for module in (atlas_training, storefront):
        monkeypatch.setattr(module, 'installed_edition', lambda _:registry['version'])
        monkeypatch.setattr(module, 'checkout_links', lambda _:{product:local_checkout})
    for language in registry['locales']:
        response = shop.get('/api/atlas-learning/catalog',params={'locale': language['id']})
        assert response.status_code == 200
        data = response.json()
        assert set(data) == {'mode','availableProducts','contentEdition','translatedCourses',
                             'locale','locales','courses','products'}
        assert data['locale'] == language['id'] and data['availableProducts'] == [product]
        assert data['products'] == [{k:p[k] for k in ('id','name','courseIds','priceCents')} for p in published]
        assert data['courses'] and all(set(c)=={'id','title','level','durationLabel','shortDescription'}
                                       for c in data['courses'])
        assert all(set(locale)=={'id','native','direction'} for locale in data['locales'])
        assert local_checkout not in response.text
    for url in storefront.PUBLIC_PAGES:
        page = shop.get(url)
        assert page.status_code == 200 and local_checkout not in page.text
    info = shop.get('/api/software/packages').json()
    assert set(info)=={'packages','learning_packages','course_catalog_url','pricing','inquiry_url','message'}
    assert not info['packages'] and info['learning_packages']
    assert all(set(p)=={'code','name','description','checkout_url'} and not p['checkout_url']
               for p in info['learning_packages'])


@pytest.mark.parametrize('workspace,role,staff_id,status', [
    ('pds',None,'anonymous',401),
    (None,'office','staff-example',403),
    ('sdc','tech','staff-example',403),
    ('sdc','office','staff-example',403),
    ('sdc','office_admin','second-admin',403),
    ('sdc','office_admin','staff-example',200),
    ('pds','tech','technician',200),
    ('pds','office','coordinator',200),
])
def test_staff_chat_checks_identity_before_dispatch(tmp_path,monkeypatch,workspace,role,staff_id,status):
    monkeypatch.setenv('DOORKS_ASSISTANT_OWNER_ID','staff-example')
    req = account(tmp_path,workspace,role,staff_id)
    calls = []
    def local_handler(payload, request):
        calls.append(request.session['active_platform'])
        return dict(workspace=calls[-1])
    monkeypatch.setattr(assistant,'_saved_chat',local_handler)
    message = assistant.Message(message='Show my work for today.')
    if status == 200:
        assert assistant.saved_chat(message,req) == dict(workspace=workspace)
        assert calls == [workspace]
    else:
        with pytest.raises(HTTPException) as denied:
            assistant.saved_chat(message,req)
        assert denied.value.status_code == status and not calls


@pytest.mark.parametrize('role',['office_admin','office','lead','tech','hybrid'])
def test_moses_chat_office_views_and_field_views_are_distinct(tmp_path,role):
    req = account(tmp_path,'pds',role)
    assert assistant.chat_workspace('door-records',req)['key']=='door-records'
    for view in ('receivables','payables','invoices','customers'):
        if role in ('office','office_admin'):
            assert assistant.chat_workspace(view,req)['key']==view
        else:
            with pytest.raises(HTTPException) as denied:
                assistant.chat_workspace(view,req)
            assert denied.value.status_code == 403


def test_saved_atlas_chats_are_personal_and_sdc_only(tmp_path,monkeypatch):
    monkeypatch.delenv('DOORKS_ASSISTANT_OWNER_ID',raising=False)
    key='a'*32
    for identity in ('admin-one','admin-two'):
        req=account(tmp_path,'sdc','office_admin',identity)
        folder=jesus_threads.root(req)
        folder.mkdir(parents=True)
        (folder/(key+'.json')).write_text(json.dumps(dict(id=key,title=identity,turns=[])))
    for identity in ('admin-one','admin-two'):
        req=account(tmp_path,'sdc','office_admin',identity)
        assert assistant.jesus_history(key,req)['title']==identity
    for workspace,role in [('sdc','office'),('pds','office_admin')]:
        with pytest.raises(HTTPException) as denied:
            assistant.jesus_history(key,account(tmp_path,workspace,role,'admin-one'))
        assert denied.value.status_code==403
