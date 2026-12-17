"""Exercise the compact calendar inbox and its review drawer in an isolated company."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


MAIL = r"""
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
for i,(subject,body) in enumerate([
    ('Service request', 'Customer: Test property\nAddress: 100 Main St, San Diego, CA 92101\nPlease repair the sticking entrance door.'),
    ('Re: Estimate #RE00921', 'Approved. Please call to arrange next steps.'),
    ('Need a quote for a replacement door', 'Please quote a new door at our second location.'),
    ('Tracking for PO 30001', 'Your order has shipped.'),
    ('Re: Invoice #JS00915', 'Please send future invoices to office@example.test.'),
    ('The front entrance is broken', 'Please call us for an estimate.'),
]):
    item=center.Input(sender='Office <office@example.test>',subject=subject,body=body)
    center.store(req,item,'mail-demo-'+str(i),auto_route=True,mail=dict(mail_to=['office@example.test'],mail_trust='office'))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(timezone_id='America/Los_Angeles',viewport=dict(width=1360,height=880))
        api=context.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(7000)
        # Simulate an outstanding QuickBooks sync in an otherwise local workspace.
        def enrich(route):
            response=route.fetch()
            data=response.json()
            for row in data['items']:
                if row['subject'].startswith('Tracking'):
                    row.update(shipment_review=dict(status='waiting',quickbooks_number='30001'),next_step='Waiting for PO 30001')
            route.fulfill(response=response,json=data)
        page.route('**/pds-moses-center/cases',enrich)
        page.goto(base+'/ui')
        rail=page.locator('.pds-office-month>.pds-calendar-rail')
        tab=rail.get_by_role('button',name='Moses Center',exact=True)
        tab.click()
        inbox=rail.locator('.day-mail')
        expect(inbox.get_by_text('Dispatch draft',exact=True)).to_be_visible()
        expect(inbox.get_by_text('Awaiting PO sync',exact=True)).to_be_visible()
        expect(inbox.get_by_text(re.compile(r'^Billing (contact|correction)$'))).to_be_visible()
        expect(rail.locator('.pds-rail-body')).to_be_hidden()
        for width in (1360,1024,800,390,320):
            page.set_viewport_size(dict(width=width,height=880))
            assert rail.evaluate('r=>[r,...r.querySelectorAll(".day-mail,.day-mail-results,.day-mail-card,.day-tabs")].every(e=>e.scrollWidth<=e.clientWidth+2)'),width
            if screenshots:
                rail.screenshot(path=str(screenshots/f'calendar-mail-{width}.png'))
        search=inbox.get_by_role('searchbox')
        search.fill('main')
        expect(inbox.locator('article')).to_have_count(1)
        inbox.get_by_role('button',name='Dispatch draft',exact=False).click()
        expect(page.get_by_text('Review email',exact=True)).to_be_visible()
        expect(page.locator('.moses-ready-summary')).to_contain_text('100 Main St')
        expect(page.locator('.moses-ready-action')).to_have_text('Create dispatch job')
        page.locator('.drawer').last.locator('.drawer-close').click()
        rail.get_by_role('button',name='Open work',exact=True).click()
        expect(inbox).to_be_hidden()
        expect(rail.locator('.pds-rail-body')).to_be_visible()
        page.get_by_role('button',name='Moses inbox',exact=True).click()
        expect(search).to_have_value('main')
        picker=inbox.get_by_label('Message queue')
        picker.select_option('Ready for review')
        expect(search).to_have_value('')
        expect(inbox.locator('article')).to_have_count(1)
        inbox.get_by_role('button',name='Open full Moses Center').click()
        listing=page.locator('.moses-intake[data-moses-inbox]')
        expect(listing.get_by_role('button',name='Review dispatch draft',exact=True)).to_be_visible()
        listing.get_by_role('button',name='Inbox (',exact=False).first.click()
        expect(listing.get_by_role('button',name='View status',exact=True)).to_be_visible()
        for width in (1360,390,320):
            page.set_viewport_size(dict(width=width,height=880))
            assert listing.evaluate('e=>e.scrollWidth<=e.clientWidth+2'),width
            if screenshots:
                page.screenshot(path=str(screenshots/f'inbox-{width}.png'))
        # Save only in this temporary company and verify the second tab refreshes.
        page.goto(base+'/ui')
        tab.click()
        inbox.get_by_role('button',name='Dispatch draft',exact=False).click()
        with page.expect_response(lambda response:'/pds-moses-center/cases/' in response.url and response.request.method=='POST') as sent:
            page.locator('.moses-ready-action').click()
        assert sent.value.ok,sent.value.text()
        job=sent.value.json()
        assert job['job_id'] and job['job_number']
        expect(inbox.get_by_text('Dispatch draft',exact=True)).to_have_count(0)
        page.locator('.drawer').last.locator('.drawer-close').click()
        rail.get_by_role('button',name='Open work',exact=True).click()
        expect(rail.locator('.pds-rail-list')).to_contain_text(job['job_number'])
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',MAIL+'\nuvicorn.run'),check)
