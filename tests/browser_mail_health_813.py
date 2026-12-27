"""Local only. Both reply transports point to observers and cannot deliver mail."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture

SEED="""
from types import SimpleNamespace
from app.routers import pds_moses_center as center
from app.services import sdc_mail_intake as inbox, sdc_atlas_delivery as delivery, moses_email_transport as transport, office_mail_health as health
from uuid import uuid4
os.environ.update(MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_fixture',PDS_INBOUND_MOSES='moses@fixture.resend.app',SDC_ATLAS_FROM='atlas@example.test',PDS_INBOUND_WEBHOOK_SECRET='fixture')
req=SimpleNamespace(app=app)
ident=inbox.ingest(req,'training',center.Input(subject='Workshop for our team',sender='client@example.test',body='Do you have online AI training?'),[],[])
out=[]
def submit(payload,key):
    assert payload['to']==['client@example.test']
    out.append('atlas')
    return str(uuid4())
def submit_pds(message,**kwargs):
    assert message['to']==['desk@example.test']
    out.append('moses')
    return str(uuid4())
transport.send_resend=submit_pds
delivery.submit=submit
health._check=lambda ref,key:'delivered'
@app.get('/local-out')
def results():
    return out
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        api=ctx.request
        for path,data in [('/auth/login',{'username':'documentqa','password':TEST_PASSWORD}),('/auth/login-pin',{'pin':TEST_PIN})]:
            assert api.post(base+path,data=data).ok
        assert api.post(base+'/pds-moses-center/cases',data=dict(sender='desk@example.test',subject='Entry doors',body='Are the repairs completed?')).ok
        p=ctx.new_page()
        errors=[]
        p.on('pageerror',lambda err:errors.append(str(err)))
        p.set_default_timeout(20000)
        p.set_default_navigation_timeout(60000)
        def click(name):
            p.get_by_role('button',name=name,exact=True).last.click()
        def verify(expected):
            click('Verify delivery')
            expect(p.get_by_text('Delivered to the recipient’s mail server.',exact=False).last).to_be_visible()
            assert api.get(base+'/local-out').json()==expected
        p.goto(base+'/ui',wait_until='networkidle')
        p.locator('#navReceptionist').click()
        click('Email status')
        expect(p.get_by_text('Moses replies ·',exact=False).last).to_be_visible()
        click('Quick reply')
        send=p.get_by_role('button',name='Approve and send',exact=True)
        expect(send).to_be_disabled()
        click('Save for approval')
        expect(send).to_be_enabled()
        assert api.get(base+'/local-out').json()==[]
        click('Approve and send')
        verify(['moses'])
        assert api.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        p.reload(wait_until='networkidle')
        p.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        click('Email status')
        expect(p.get_by_text('Atlas replies ·',exact=False).last).to_be_visible()
        click('Draft reply')
        dialog=p.get_by_role('dialog',name='Atlas ticket')
        expect(dialog.get_by_label('Reply',exact=True)).to_have_value(__import__('re').compile('11 languages'))
        expect(send).to_be_disabled()
        click('Save reply draft')
        expect(send).to_be_enabled()
        assert api.get(base+'/local-out').json()==['moses']
        click('Approve and send')
        p.get_by_text('Reply · Accepted',exact=True).wait_for()
        detail=dialog.locator('details').filter(has_text='Reply · Accepted')
        if not detail.evaluate('e=>e.open'):
            detail.locator('summary').click()
        verify(['moses','atlas'])
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
