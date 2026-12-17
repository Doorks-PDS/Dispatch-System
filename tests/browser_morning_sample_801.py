"""A sample should never touch the delivery checkpoint or open production-like records."""
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture
from browser_calendar_inbox_801 import MAIL
from playwright.sync_api import sync_playwright, expect


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(timezone_id='America/Los_Angeles',viewport={'width':1300,'height':880})
        api=context.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        page=context.new_page()
        page.set_default_timeout(8500)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        hits=[]
        page.on('request',lambda r:hits.append(r.url) if '/morning-' in r.url else None)
        page.clock.install(time='2026-12-17T07:59:35-08:00')
        page.goto(base+'/ui?morning=sample')
        box=page.locator('#pdsMorningReview')
        expect(box.get_by_text('Moses Center · Sample only')).to_be_visible()
        expect(box.get_by_text('Jobs in Open Work')).to_be_visible()
        expect(box.get_by_text('Sales lead drafts')).to_be_visible()
        for width in (1300,390,320):
            page.set_viewport_size(dict(width=width,height=845))
            assert box.evaluate('r=>r.scrollWidth<=r.clientWidth+1')
            if screenshots:box.screenshot(path=str(screenshots/f'morning-{width}.png'))
        box.get_by_text('Jobs in Open Work').click()
        expect(box.locator('.morning-item').filter(visible=True)).to_have_count(4)
        expect(box.locator('button.morning-item')).to_have_count(0)
        box.get_by_role('button',name='Dismiss').click()
        assert hits==[]
        page.clock.fast_forward(61000)
        expect(box.get_by_text('Morning review',exact=True)).to_be_visible(timeout=8500)
        assert len(hits)==1 and hits[0].endswith('/morning-review')
        expect(box.get_by_text('Dispatch draft',exact=True)).to_be_visible()
        box.get_by_text('Dispatch draft',exact=True).click()
        box.get_by_text('Test property',exact=False).click()
        expect(page.get_by_text('Review email',exact=True)).to_be_visible()
        assert api.post(base+'/pds-moses-center/morning-review').json()=={'show':False}
        for kind in ('invoice','estimate'):
            page.set_viewport_size(dict(width=1300,height=880))
            page.goto(base+'/ui')
            page.locator('#navEstimateInvoice').click()
            open_blank_document(page,kind)
            select=page.locator('#doc_completed_by')
            expect(select).to_have_value('Document QA')
            select.select_option(label='Jason QA')
            expect(select).to_have_value('Jason QA')
            saved=api.post(base+'/documents/'+kind,data=dict(customer='Example',completed_by=''))
            assert saved.ok and saved.json()['doc']['completed_by']=='Document QA',saved.text()
            saved=api.post(base+'/documents/'+kind,data=dict(customer='Former preparer',completed_by='Previous Staff'))
            assert saved.ok and saved.json()['doc']['completed_by']=='Previous Staff',saved.text()
            page.goto(base+'/ui')
            page.locator('#navEstimateInvoice').click()
            label='Estimates' if kind=='estimate' else 'Invoices'
            page.locator('#pdsBusinessCards').get_by_text(label,exact=True).click()
            page.locator('.jobrow').filter(has_text='Former preparer').get_by_role('button',name='Edit',exact=True).click()
            expect(select).to_have_value('Previous Staff')
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    fixed=MAIL+"""
from datetime import datetime,timezone
class Morning(datetime):
    @classmethod
    def now(cls,tz=None):
        return datetime(2026,12,17,16,tzinfo=timezone.utc).astimezone(tz)
center.datetime=Morning
"""
    run_fixture(SERVER.replace('uvicorn.run',fixed+'\nuvicorn.run'),check)
