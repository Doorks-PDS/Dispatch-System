"""Save an unnumbered estimate, find it on both boards and resume its editor."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for endpoint,data in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert ctx.request.post(base+'/auth/'+endpoint,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(10000)
        page.goto(base+'/ui')
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        open_blank_document(page,'estimate')
        page.locator('#doc_customer').fill('Recovery Fixture')
        page.locator('#doc_work').fill('Replace the south entrance closer.')
        with page.expect_response(lambda r:'/editor-drafts/' in r.url and r.request.method=='PUT' and r.status==200):
            page.get_by_role('button',name='Save draft',exact=True).click()
        page.reload()
        page.locator('#navMyAssignments').evaluate('b=>b.click()')
        page.get_by_role('button',name='My Draft Board',exact=True).last.click()
        queue=page.locator('#pdsMosesWorkQueue')
        queue.get_by_role('button',name='Estimates',exact=True).click()
        ticket=queue.locator('article').filter(has_text='Recovery Fixture')
        expect(ticket).to_contain_text('Replace the south entrance closer.')
        ticket.get_by_role('button',name='Resume estimate').click()
        expect(page.locator('#doc_work')).to_have_value('Replace the south entrance closer.')
        expect(page.locator('#doc_customer')).to_have_value('Recovery Fixture')
        for personal in ('true','false'):
            data=ctx.request.get(base+'/moses-action-center/pds/billing-board?saved=true&personal='+personal).json()
            assert len([r for r in data['other_drafts'] if r['customer']=='Recovery Fixture'])==1
        print('Saved an estimate, reloaded, found it on both boards and restored the exact scope.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
