"""Exercise the real signed cookie and account store with a temporary clock."""
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.routers import auth, platforms
from app.services import staff_sessions as sessions, staff_resume
from app.services.user_store import UsersStore
from app.services.workspace_session import WorkspaceSessionMiddleware


@pytest.fixture
def desk(tmp_path,monkeypatch):
    app=FastAPI()
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    current=[int(time.time())]
    for module in (sessions,staff_resume):
        monkeypatch.setattr(module,'time',SimpleNamespace(time=lambda:current[0]))
    app.state.data_dir=tmp_path
    users=app.state.users_store=UsersStore(tmp_path)
    pin=str(secrets.randbelow(9000)+1000)
    password=secrets.token_urlsafe(18)
    person=users.create_user(email='',username='fixture',role='office_admin',name='Test Admin',password=password,pin=pin)
    app.include_router(auth.router)
    app.include_router(platforms.router)

    @app.middleware('http')
    async def enforce(req,call_next):
        raw=users.get_by_id(req.session.get("user_id",""))
        if sessions.valid(req.session,raw):
            req.state.auth_user=raw
            req.state.auth_role=raw['role']
        elif req.session.get('user_id'):
            req.session.clear()
        return await call_next(req)

    app.add_middleware(WorkspaceSessionMiddleware,secret_key=secrets.token_urlsafe(48))

    @app.get('/grants')
    def grants(req: Request):
        return sorted(req.session)

    @app.post('/lock-test')
    def mark(req: Request):
        req.session.update(accounting_pin_user=person['id'],office_report_unlocked=True)

    browser=TestClient(app)
    def added(client,user=person,platform='pds'):
        assert client.post('/auth/login',json={'username':user['username'],'password':password}).is_success
        assert client.post('/auth/login-pin',json={'pin':pin}).is_success
        if platform!='pds':
            assert client.post('/platforms/switch',json={'platform':platform}).is_success
        response=client.post('/auth/bind-tab',json={'user_id':user['id'],'platform':platform})
        assert response.headers['cache-control']=='private, no-store'
        return response.json()['proof']

    def resume(proof,value=None,client=browser):
        return client.post('/auth/resume-tab',json={'proof':proof,'pin':value})

    return SimpleNamespace(browser=browser,users=users,current=current,person=person,
                          pin=pin,password=password,login=added,resume=resume,app=app)


@pytest.mark.parametrize('platform,role',[('pds','office_admin'),('sdc','office_admin'),('pds','tech'),('pds','hybrid')])
def test_only_idle_tab_with_same_staff_can_resume(desk,platform,role):
    d=desk
    user=d.person
    if role!='office_admin':
        user=d.users.create_user(email='',username='field',role=role,name='Test field',password=d.password,pin=d.pin)
    key=d.login(d.browser,user,platform)
    d.browser.post('/lock-test')
    d.current[0]+=sessions.IDLE-1
    assert d.resume(key,d.pin).status_code==401
    assert d.browser.get('/auth/me').json()['logged_in']
    d.current[0]+=1
    assert not d.browser.get('/auth/me').json()['logged_in']
    assert d.browser.get('/grants').json()==['staff_locked','staff_locked_platform']
    assert d.resume(key).json()==dict(pin_only=True)
    assert d.resume(key,d.pin,TestClient(d.app)).status_code==401
    assert d.resume(secrets.token_urlsafe(32),d.pin).status_code==401
    assert d.browser.post('/auth/login-pin',json={'pin':d.pin}).status_code==401
    assert d.resume(key,d.pin).json()=={'ok':True}
    assert d.resume(key,d.pin).status_code==401
    me=d.browser.get('/auth/me').json()
    assert me['user']['id']==user['id'] and me['active_platform']==platform
    assert not {'accounting_pin_user','office_report_unlocked'}.intersection(d.browser.get('/grants').json())
    proof=d.browser.post('/auth/bind-tab',json={'user_id':user['id'],'platform':platform}).json()['proof']
    d.current[0]+=sessions.LIFETIME-sessions.IDLE
    assert d.resume(proof,d.pin).status_code==401
    assert not d.browser.get('/auth/me').json()['logged_in']


@pytest.mark.parametrize('reset',['password','pin','role','restored_role','disabled','reactivated','logout','switch','new_login'])
def test_revoked_trust_falls_back_to_regular_login(desk,reset):
    d=desk
    secondary=d.users.create_user(email='',username='second',role='office_admin',name='Other test',password=d.password,pin=d.pin)
    uid=d.person['id']
    key=d.login(d.browser)
    if reset=='switch':
        assert d.browser.post('/platforms/switch',json={'platform':'sdc'}).is_success
    d.current[0]+=sessions.IDLE+1
    assert not d.browser.get('/auth/me').json()['logged_in']
    cookie=d.browser.cookies.get('session')
    if reset=='password':
        d.users.set_password(uid,secrets.token_urlsafe(14))
    if reset=='pin':
        d.users.set_pin(uid,str((int(d.pin)+1)%10000).zfill(4))
    if reset in ('role','restored_role'):
        d.users.update_user(uid,role='tech')
        if reset=='restored_role':
            d.users.update_user(uid,role='office_admin')
    if reset in ('disabled','reactivated'):
        d.users.set_active(uid,False)
        if reset=='reactivated':
            d.users.set_active(uid,True)
    if reset=='logout':
        assert d.browser.post('/auth/logout').is_success
    if reset=='new_login':
        d.login(d.browser,secondary)
    stale=TestClient(d.app,cookies={'session':cookie})
    assert d.resume(key,None,stale).status_code==401
    assert d.resume(key,d.pin,stale).status_code==401
    assert not stale.get('/auth/me').json()['logged_in']


def test_limited_attempts_apply_across_the_full_and_resume_pin_forms(desk):
    d=desk
    key=d.login(d.browser)
    d.current[0]+=sessions.IDLE
    wrong=str((int(d.pin)+1)%10000).zfill(4)
    for _ in range(3):
        assert d.resume(key,wrong).status_code==401
    assert d.resume(key,d.pin).status_code==429
    assert d.browser.post('/auth/login',json={'username':'fixture','password':d.password}).is_success
    assert d.browser.post('/auth/login-pin',json={'pin':d.pin}).status_code==429


def test_registration_cannot_name_another_person_or_workspace(desk):
    d=desk
    details={'user_id':d.person['id'],'platform':'pds'}
    assert d.browser.post('/auth/bind-tab',json=details).status_code==401
    d.login(d.browser)
    for body in ({'user_id':'other'}, {'platform':'sdc'}, {'platform':'retired'}):
        response=d.browser.post('/auth/bind-tab',json={**details,**body})
        assert response.status_code==401 and 'user' not in response.json()
    d.current[0]+=sessions.IDLE
    assert d.browser.post('/auth/bind-tab',json=details).status_code==401


def test_two_approvals_only_unlock_once(desk):
    d=desk
    key=d.login(d.browser)
    d.current[0]+=sessions.IDLE
    assert d.resume(key).is_success
    cookie=d.browser.cookies.get('session')
    def approve(_):
        client=TestClient(d.app,cookies={'session':cookie})
        return d.resume(key,d.pin,client).status_code
    with ThreadPoolExecutor(3) as pool:
        assert sorted(pool.map(approve,range(3)))==[200,401,401]


def test_signout_still_clears_cookie_if_proof_store_unavailable(desk,monkeypatch):
    d=desk
    d.login(d.browser)
    def outage(_):
        raise OSError('offline')
    monkeypatch.setattr(staff_resume,'forget',outage)
    assert d.browser.post('/auth/logout').is_success
    assert not d.browser.get('/auth/me').json()['logged_in']


def test_no_proof_without_full_password_and_pin(desk):
    d=desk
    assert d.browser.post('/auth/login',json={'username':'fixture','password':d.password}).json()['requires_pin']
    assert d.browser.post('/auth/bind-tab',json={'user_id':d.person['id'],'platform':'pds'}).status_code==401
    d.current[0]+=sessions.IDLE
    assert d.resume(secrets.token_urlsafe(32),d.pin).status_code==401
    assert d.browser.post('/auth/login-pin',json={'pin':d.pin}).status_code==401
