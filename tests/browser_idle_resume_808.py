"""Exercise PIN unlock and full login fallbacks on an expired test account in an open tab."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

CLOCK = """
from fastapi import Request
from app.services import staff_sessions
@app.post('/fixture/idle')
def make_idle(req:Request):
    req.session['staff_active_at'] -= staff_sessions.IDLE + 1
    req.session['accounting_pin_user']=req.session['user_id']
    return {'ok':True}
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for workspace in ('pds','sdc'):
            ctx=browser.new_context(viewport={'width':1320,'height':860})
            api=ctx.request
            for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
                assert api.post(base+'/auth/'+path,data=data).ok
            if workspace=='sdc':
                assert api.post(base+'/platforms/switch',data={'platform':workspace}).ok
            api.post(base+'/pds-moses-center/morning-review')
            page=ctx.new_page()
            page.set_default_timeout(15000)
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            with page.expect_response(lambda r:r.url.endswith('/auth/bind-tab') and r.ok) as registered:
                page.goto(base+'/ui')
            proof=registered.value.json()['proof']
            if workspace=='pds':
                page.get_by_role('button',name='New Intake',exact=True).click()
                page.get_by_role('button',name='New Dispatch',exact=True).click()
                unsaved=page.locator('#nj_customer')
                unsaved.fill('Unsaved dispatch')
            else:
                page.locator('#sdcOfficeNav').wait_for()
            page.set_viewport_size({'width':390,'height':845})
            page.wait_for_timeout(300)
            assert api.post(base+'/fixture/idle').ok
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            lock=page.get_by_role('dialog',name='Tablet session')
            resume=lock.get_by_role('button',name='Unlock',exact=True)
            expect(resume).to_be_visible()
            assert lock.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            expect(lock.get_by_label('Password',exact=True)).to_have_count(0)
            assert not api.get(base+'/auth/me').json()['logged_in']
            lock.get_by_role('button',name='Continue as Document QA').click()
            pin=lock.get_by_label('Staff PIN',exact=True)
            expect(pin).to_be_focused()
            if screenshots:
                page.screenshot(path=screenshots/('pin-'+workspace+'.png'))
            pin.fill(str((int(TEST_PIN)+1)%10000).zfill(4))
            resume.click()
            expect(lock.get_by_role('status')).to_have_text('Invalid PIN')
            expect(pin).to_have_value('')
            pin.fill(TEST_PIN)
            with page.expect_response(lambda r:r.url.endswith('/auth/bind-tab') and r.ok):
                resume.click()
            expect(lock).to_be_hidden()
            assert api.get(base+'/auth/me').json()['active_platform']==workspace
            assert not page.evaluate("v=>JSON.stringify([sessionStorage,localStorage]).includes(v)",proof)
            if workspace=='pds':
                expect(unsaved).to_have_value('Unsaved dispatch')
            assert api.post(base+'/auth/logout').ok
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            expect(lock.get_by_label('Password',exact=True)).to_be_visible()
            lock.get_by_label('Password',exact=True).fill(TEST_PASSWORD)
            lock.get_by_role('button',name='Sign in',exact=True).click()
            lock.get_by_label('Staff PIN',exact=True).fill(TEST_PIN)
            lock.get_by_role('button',name='Verify PIN').click()
            expect(lock).to_be_hidden()
            assert api.get(base+'/auth/me').json()['active_platform']==workspace
            assert not errors,errors
            ctx.close()
        browser.close()
        print('PDS and SDC tab re-entry verified. Dispatch edits preserved, full password required after logout.')


if __name__=='__main__':
    run_fixture(SERVER.replace("uvicorn.run(",CLOCK+"\nuvicorn.run("),check)
