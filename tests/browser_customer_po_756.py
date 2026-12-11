"""Link a customer PO through the office ticket without creating another job."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        jobs=api.get(base+'/calendar/jobs').json()['jobs']
        job=next(j for j in jobs if j['customer']=='Futuristics Machine')
        po=job.get('po_number') or 'EX-7100'
        assert api.post(base+'/pds-moses-center/manual',multipart=dict(lane='Reception',subject='Customer purchase order',
            sender='buyer@example.test',body='Please proceed. Our purchase order # '+po+' for job '+job['job_number'])).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        page.get_by_role('button',name='Approve to Purchase orders').click()
        page.locator('.moses-queue-tile[data-queue="Office"]').click()
        page.get_by_role('button',name='Purchase orders (1)',exact=True).click()
        page.locator('.moses-case').filter(has_text='Customer purchase order').click()
        expect(page.get_by_role('button',name='Existing job',exact=True)).to_have_attribute('aria-pressed','true')
        expect(page.get_by_label('Find existing job')).to_have_value(job['job_number'])
        page.locator('.moses-po-matches').get_by_role('button',name=job['job_number']+' · '+job['customer'],exact=False).click()
        page.get_by_role('button',name='Approve PO link to '+job['job_number'],exact=True).click()
        expect(page.get_by_role('button',name='Open job '+job['job_number'],exact=True)).to_be_visible()
        current=api.get(base+'/calendar/jobs').json()['jobs']
        assert len(current)==len(jobs)
        saved=next(j for j in current if j['id']==job['id'])
        assert saved['po_number']==po and saved['date']==job['date']
        browser.close()


if __name__=='__main__':run_fixture(SERVER,check)
