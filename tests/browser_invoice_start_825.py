"""Interactive sign-in, load delays and quoted versus reported work on an isolated job."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1400, 'height': 920})
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/pds-van-stock/alerts', lambda r: r.fulfill(json={'alerts': {'vans': 2, 'warehouse': 1}}))
        page.route('**/timeoff?status=Pending*', lambda r: r.fulfill(json={'items': [
            dict(status='pending', end_date='2038-12-31'), dict(status='pending', end_date='2020-01-01'),
            dict(status='approved', end_date='2038-12-31')]}))
        page.goto(base+'/ui')
        page.locator('#usernameInput').fill('documentqa')
        page.locator('#passwordInput').fill(TEST_PASSWORD)
        page.locator('#loginBtn').click()
        page.locator('#pinInput').fill(TEST_PIN)
        page.locator('#pinBtn').click()
        for menu, badge, expected in [('TimeOff', 'TimeOff', '1'), ('VanStock', 'VanStock', '3')]:
            counter = page.locator('#badge'+badge)
            expect(counter).to_have_text(expected)
            expect(counter).to_be_visible()
            link = page.locator('#navForms'+menu)
            link.scroll_into_view_if_needed()
            assert link.locator('span').first.evaluate('e=>getComputedStyle(e,"::before").content==="none"')
            if screenshots:
                link.screenshot(path=str(screenshots/(menu+'.png')))
        page.route('**/pds-van-stock/alerts', lambda r: r.fulfill(json={'alerts': {'vans': 0, 'warehouse': 0}}))
        page.route('**/timeoff?status=Pending*', lambda r: r.fulfill(json={'items': [
            dict(status='pending', end_date='2020-01-01'), dict(status='approved', end_date='2038-12-31')]}))
        with page.expect_response('**/pds-van-stock/alerts'), page.expect_response('**/timeoff?status=Pending*'):
            page.reload()
        for menu in ('TimeOff', 'VanStock'):
            link = page.locator('#navForms'+menu)
            expect(link).to_be_visible()
            expect(page.locator('#badge'+menu)).to_be_hidden()
            assert link.locator('span').first.evaluate('e=>getComputedStyle(e,"::before").content==="none"')
            if screenshots:
                link.screenshot(path=str(screenshots/(menu+'-quiet.png')))
        api = ctx.request
        job = api.get(base+'/calendar/jobs').json()['jobs'][0]
        form = dict(id='report', form_kind='completion', tech_notes='I adjusted the strike. I tested the door.',
                    door_location='Rear', form_date='2026-12-04', time_in='08:00', time_out='09:00')
        assert api.put(base+'/calendar/jobs/'+job['id'],data=dict(status='Complete',completion_forms=[form])).ok
        quote = api.post(base+'/documents/estimate', data=dict(
            job_id=job['id'], job_number=job['job_number'], customer=job['customer'],
            work='Proposal Includes - Rear door\nReplace the guide.', tax_rate=0, terms='Net 45',
            items=[dict(code='G-42', kind='part', qty=2, rate=35, description='Door guide')])).json()['doc']
        delayed = []
        page.route('**/documents/invoice-sources/*',lambda r:delayed.append(r),times=1)
        def open_invoice():
            page.locator('#navAllJobs').click()
            page.locator('.jobrow').filter(has_text=job['customer']).first.click()
            page.locator('.drawer').last.get_by_role('button',name='Invoice',exact=True).click()
        with page.expect_request('**/documents/invoice-sources/*'):
            open_invoice()
        editor = page.locator('.billing-editor')
        expect(editor).to_have_js_property('inert',True)
        expect(page.locator('.pds-invoice-source')).to_contain_text('Checking linked estimates')
        delayed.pop().continue_()
        dialog = page.get_by_role('dialog', name='Invoice from an estimate?')
        expect(dialog).to_contain_text('Quoted $70.00')
        expect(dialog).to_contain_text('Net 45')
        if screenshots:
            dialog.screenshot(path=str(screenshots/'choice.png'))
        dialog.get_by_role('button',name=quote['number']).click()
        expect(dialog).to_have_count(0)
        expect(editor).to_have_js_property('inert',False)
        expect(page.locator('#doc_items [data-k=code]')).to_have_value('G-42')
        text = page.locator('#doc_work').input_value()
        assert 'adjusted the strike' in text.lower() and 'I adjusted' not in text and 'Replaced the guide' not in text, text
        assert page.locator('.pds-invoice-source').bounding_box()['y'] < page.locator('#doc_work').bounding_box()['y']
        page.goto(base+'/ui')
        page.route('**/documents/invoice-sources/*',lambda r:r.fulfill(status=503,json={'detail':'offline'}),times=1)
        open_invoice()
        expect(editor).to_have_js_property('inert',False)
        page.locator('#doc_work').fill('Office text under review.')
        page.get_by_role('button',name='Retry estimate check').click()
        page.get_by_role('button',name='Review linked estimates').click()
        expect(dialog).to_contain_text(quote['number'])
        dialog.get_by_role('button',name='Cancel').click()
        expect(page.locator('#doc_work')).to_have_value('Office text under review.')
        assert not errors, errors
        print('First sign-in badges, source wait, reported work at quoted prices, retry and cancel passed.')
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER, check)
