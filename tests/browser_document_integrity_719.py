"""Exercise two editable scopes and cancel/reopen invoice previews on a disposable job."""
import re
import secrets
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture


TEST_PASSWORD = secrets.token_hex(20)
TEST_PIN = str(secrets.randbelow(9000) + 1000)
SERVER = FIXTURE_SERVER.replace("uvicorn.run", f"s.users_store.create_user(username='documentqa',name='Document QA',role='office_admin',active=True,email='documentqa@example.test',password={TEST_PASSWORD!r},pin={TEST_PIN!r})\nuvicorn.run")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1360,'height':940})
        api=ctx.request
        assert api.post(base+'/auth/login', data={'username':'documentqa','password':TEST_PASSWORD}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':TEST_PIN}).ok
        job=next(j for j in api.get(base+'/calendar/jobs').json()['jobs'] if j['customer']=='Futuristics Machine')
        assert api.put(base+'/calendar/jobs/'+job['id'],data={'status':'Complete/Quote'}).ok
        assert api.post(base+'/documents/invoice',data={'number':'JS00049','customer':'Sample account'}).ok
        page=ctx.new_page()
        page.set_default_timeout(8500)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        def helper(kind):
            page.goto(base+'/ui')
            page.locator('#navAllJobs').evaluate('b=>b.click()')
            page.locator('.jobrow').filter(has_text=job['customer']).first.click()
            page.locator('.drawer').last.get_by_role('button',name=kind,exact=True).click()
        helper('Estimate')
        scope=page.locator('#helper_scopes textarea')
        scope.fill('Replace the closer.')
        page.get_by_role('button',name='+ Estimate',exact=True).click()
        scope.fill('Adjust the rear pivot.')
        page.get_by_role('button',name='Save drafts',exact=True).click()
        expect(page.locator('#helper_scopes')).to_contain_text('Drafts saved.')
        helper('Estimate')
        expect(scope).to_have_value('Replace the closer.')
        page.get_by_role('button',name='Estimate 2',exact=True).click()
        expect(scope).to_have_value('Adjust the rear pivot.')
        page.locator('#helper_continue').click()
        expect(page.locator('#doc_work')).to_have_value(re.compile('Adjust the rear pivot'))
        page.locator('#doc_work').fill('Revised second scope for review.')
        page.get_by_role('button',name='Save draft',exact=True).click()
        expect(page.get_by_text('Estimate draft saved.',exact=True)).to_be_visible()
        helper('Estimate')
        page.get_by_role('button',name='Estimate 2',exact=True).click()
        page.locator('#helper_continue').click()
        expect(page.locator('#doc_work')).to_have_value('Revised second scope for review.')
        assert api.get(base+'/documents?type=estimate').json()['items']==[]
        for _ in range(2):
            helper('Invoice')
            page.locator('#helper_continue').click()
            expect(page.locator('#doc_number')).to_have_value('JS00050')
        assert api.get(base+'/documents/next-number/invoice').json()['number']=='JS00050'
        assert not errors,errors
        browser.close()
        print('Verified independent estimate drafts and invoice cancellation in the desktop editor.')


if __name__=='__main__':
    run_fixture(SERVER,check)
