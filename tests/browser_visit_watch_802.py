"""Office-only scheduling opt-in and stop on a synthetic sent request."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
import os,json
from types import SimpleNamespace
from app.routers import pds_moses_center as center
from app.services import pds_visit_watch as watch, pds_business_mail as mail
watch.sent_reference=lambda row:watch.digest('<fixture-message@provider.test>')
os.environ['MOSES_EMAIL_PROVIDER']='resend'
os.environ['RESEND_API_KEY']='re_demo'
os.environ['PDS_INBOUND_MOSES']=watch.MOSES
actor=s.users_store.get_by_username('documentqa')
req=SimpleNamespace(app=app,state=SimpleNamespace(auth_user=actor,auth_role='office_admin'),session={'active_platform':'pds'})
client='customer@example.test'
item=center.Input(sender=client,subject='Estimate for automatic door',body='Can we arrange a site visit?')
ident=center.store(req,item,'synthetic-reply-demo',mail=dict(mail_to=[watch.MOSES]))
sent=dict(id='a'*32,case_id=ident,to=[client],cc=['office@prioritydoors.com'],subject='Re: '+item.subject,
  status='submitted',sent_text='Please send the site for an assessment.',body='Please send the site for an assessment.',
  attachments=[],provider_id='fixture',reply_to=watch.MOSES,**{'from':watch.MOSES})
mail.persist(mail.path_for(req,sent['id']),sent)
with center.database(req) as db:
    row=watch._read(db,ident)
    row.update(reply_id=sent['id'],reply_owner=actor['id'],scope='Inspect automatic door.',customer='Example',
               kind='Estimate request',contact=client,acceptance=False,address='')
    db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport=dict(width=1300,height=850))
        api=context.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(6500)
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.locator('.moses-case').filter(has_text='Estimate for automatic door').click()
        box=page.locator('.moses-visit-watch')
        box.get_by_text('Set up one automatic confirmation').click()
        expect(box).to_contain_text('customer@example.test')
        expect(box).to_contain_text('48 hours')
        page.set_viewport_size(dict(width=390,height=844))
        assert box.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
        box.get_by_role('button',name='Enable one visit and reply').click()
        expect(box).to_contain_text('Watching the exact sent email')
        box.get_by_role('button',name='Stop automatic scheduling').click()
        expect(box).to_contain_text('Automatic scheduling off')
        assert not errors, errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
