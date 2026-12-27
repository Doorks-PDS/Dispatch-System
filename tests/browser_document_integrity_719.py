"""Exercise two editable scopes and cancel/reopen invoice previews on a disposable job."""
import re
import secrets
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture


TEST_PASSWORD = secrets.token_hex(20)
TEST_PIN = str(secrets.randbelow(9000) + 1000)
SERVER = FIXTURE_SERVER.replace("uvicorn.run", f"s.users_store.create_user(username='documentqa',name='Document QA',role='office_admin',active=True,email='documentqa@example.test',password={TEST_PASSWORD!r},pin={TEST_PIN!r})\nuvicorn.run")

CENTER_PIN = str(secrets.randbelow(9000)+1000)
SERVER = "import os\nos.environ['PDS_MOSES_CENTER_PIN']="+repr(CENTER_PIN)+"\n"+SERVER


def open_blank_document(page, kind):
    label = {"estimate":"Estimates", "invoice":"Invoices", "purchase_order":"Purchase Orders"}[kind]
    page.locator("#pdsBusinessCards").get_by_text(label, exact=True).click()
    page.locator("#upoNew" if kind == "purchase_order" else "#doc_new_button").click()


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
        page.set_default_timeout(30000)
        page.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        def helper(kind):
            page.goto(base+'/ui')
            page.locator('#navAllJobs').evaluate('b=>b.click()')
            page.locator('.jobrow').filter(has_text=job['customer']).first.click()
            page.locator('.drawer').last.get_by_role('button',name=kind,exact=True).click()
        helper('Estimate')
        page.locator('summary').filter(has_text='Multiple estimates').click()
        scope=page.locator('.doc-work-options textarea')
        scope.fill('Replace the closer.')
        page.get_by_role('button',name='+ Estimate',exact=True).click()
        scope.fill('Adjust the rear pivot.')
        page.get_by_role('button',name='Save drafts',exact=True).click()
        expect(page.locator('.doc-work-options')).to_contain_text('Drafts saved.')
        helper('Estimate')
        page.locator('summary').filter(has_text='Multiple estimates').click()
        expect(scope).to_have_value('Replace the closer.')
        page.get_by_role('button',name='Estimate 2',exact=True).click()
        expect(scope).to_have_value('Adjust the rear pivot.')
        page.get_by_role('button',name='Open selected draft').click()
        expect(page.locator('#doc_work')).to_have_value(re.compile('adjust the rear pivot',re.I))
        page.locator('#doc_work').fill('Revised second scope for review.')
        path='/documents/estimate-tabs/'+job['id']
        with page.expect_response(lambda res:res.url==base+path and res.request.method=='PUT') as saved:
            page.get_by_role('button',name='Save draft',exact=True).click()
        assert saved.value.ok,saved.value.text()
        expect(page.locator('#doorks-operation-feedback')).to_have_text('Estimate saved to the Draft Board.')
        expect(page.locator('#doorks-operation-feedback')).to_be_visible()
        both=api.get(base+path).json()
        assert both['revision']==saved.value.json()['revision']
        assert both['rows'][0]['text']=='Replace the closer.'
        assert both['rows'][1]['editor']['work']=='Revised second scope for review.'
        helper('Estimate')
        page.locator('summary').filter(has_text='Multiple estimates').click()
        page.get_by_role('button',name='Estimate 2',exact=True).click()
        page.get_by_role('button',name='Open selected draft').click()
        expect(page.locator('#doc_work')).to_have_value('Revised second scope for review.')
        assert api.get(base+'/documents?type=estimate').json()['items']==[]
        for _ in range(2):
            helper('Invoice')
            expect(page.locator('#doc_number')).to_have_value('JS00050')
        assert api.get(base+'/documents/next-number/invoice').json()['number']=='JS00050'
        helper('Estimate')
        page.locator('summary').filter(has_text='Multiple estimates').click()
        count=page.get_by_role('spinbutton',name='Number of estimates required')
        count.fill('3')
        page.get_by_role('button',name='Set count').click()
        expect(page.locator('.doc-work-options')).to_contain_text('0 of 3 estimates sent')
        request=api.get(base+'/documents/estimate-tabs/'+job['id']).json()
        assert request['progress']['required']==3
        count.fill('1')
        page.get_by_role('button',name='Set count').click()
        expect(page.locator('.pds-estimate-tabs button').filter(has_text='Optional')).to_have_count(2)
        expect(page.locator('.doc-work-options')).to_contain_text('Drafts saved.')
        saved_plan=api.get(base+'/documents/estimate-tabs/'+job['id']).json()
        assert saved_plan['progress']['required']==1 and len(saved_plan['rows'])==3
        assert not errors,errors
        browser.close()
        print('Verified independent estimate drafts and invoice cancellation in the desktop editor.')


if __name__=='__main__':
    run_fixture(SERVER,check)
