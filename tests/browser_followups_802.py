"""Read a newer response from an older draft in a disposable workspace. Never send."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = """
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
for i,body in enumerate(['Can we move the visit from Tuesday to Friday morning?',
                         'Please hold off for now. We will call you.']):
    item=center.Input(sender='Customer <buyer@example.test>',subject='Re: Vendor partnership',body=body)
    center.store(req,item,'thread-demo-'+str(i),auto_route=True,mail=dict(
        received_at=f'2026-11-0{i+1}T14:00:00Z',mail_id=f'<reply{i}@example.test>',
        mail_to=['office@example.test'],mail_refs=['<thread@example.test>']))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport=dict(width=1280,height=860))
        api=context.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        cases=base+'/pds-moses-center/cases'
        newer, older = api.get(cases).json()['items']
        assert older['thread_key']==newer['thread_key']
        assert api.post(cases+'/'+older['id'],data={**older,'action':'Draft reply'}).ok
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(7000)
        def prevent_send(route):
            errors.append('No messages should be sent.')
            route.abort()
        page.route('**/send',prevent_send)
        for width in (1280,390):
            page.set_viewport_size(dict(width=width,height=850))
            page.goto(base+'/ui')
            page.locator('#navReceptionist').evaluate('e=>e.click()')
            page.locator('.moses-queue-tile[data-queue="My replies"]').click()
            page.locator('.moses-inquiry-ticket .moses-case').click()
            box=page.locator('.drawer').last
            expect(box).to_contain_text('A newer email arrived')
            field=box.get_by_label('Reply',exact=True)
            assert 'Friday morning' in field.input_value()
            field.fill('We will check with dispatch.')
            box.get_by_role('button',name='Read latest message').click()
            expect(box.get_by_text('Please hold off for now. We will call you.',exact=True)).to_be_visible()
            expect(field).to_have_value('We will check with dispatch.')
            expect(box.get_by_role('button',name='Approve and send')).to_be_disabled()
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
