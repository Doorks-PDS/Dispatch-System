"""Check both PO layouts with real data entry, narrow screens and long descriptions."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport=dict(width=1400, height=940))
        api = ctx.request
        assert api.post(base+'/auth/login', data=dict(username='documentqa', password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        page = ctx.new_page()
        page.set_default_timeout(7500)
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(base+'/ui')
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        open_blank_document(page, 'purchase_order')
        editor = page.locator('#upoEditor:visible')
        form = editor.locator('#upoForm')
        supplier = form.get_by_role('combobox', name='Supplier', exact=True)
        supplier.fill('Fixture Hardware')
        rows = form.locator('#upoLines tr')
        description = rows.first.locator('[data-key=description]')
        text = ('Satin aluminum threshold, six feet. Verify the clear width and anchor '
                'spacing before ordering.\nInclude the mounting hardware and installation instructions.')
        for index, price in enumerate(('19.99','21.90')):
            if index:
                form.locator('#upoAddLine').click()
            row = rows.nth(index)
            row.locator('[data-key=item]').fill('FIX-0'+str(index))
            row.locator('[data-key=description]').fill('Deluxe screws' if index else text)
            row.locator('[data-key=rate]').fill(price)
        expect(form.locator('#upoTotal')).to_have_text('$41.89')
        title = form.get_by_role('heading', name='Line items', exact=True)
        estimate = form.locator('#upoEstimateSearch')
        expect(estimate).to_be_visible()

        def layout(label):
            expect(supplier).to_have_value('Fixture Hardware')
            expect(description).to_have_value(text)
            assert abs(supplier.bounding_box()['x'] - form.locator('#upoFields').bounding_box()['x']) < 3, label
            assert 0 < estimate.bounding_box()['y'] - title.bounding_box()['y'] < 80, label
            assert description.evaluate('e=>e.scrollHeight<=e.clientHeight+2'), label
            first, second = [row.bounding_box() for row in rows.all()]
            assert second['y'] >= first['y'] + first['height'] + 6, label
            overflow = editor.evaluate('''editor => [editor,...editor.querySelectorAll(
                 '#upoFields, #upoForm, #upoCatalogTools, #upoLines tr, .upo-options, .upo-totals, .upo-actions'
            )].filter(n=>n.scrollWidth > n.clientWidth+2).map(n=>[n.id||n.className,n.scrollWidth,n.clientWidth])''')
            assert not overflow, (label, overflow)
            if screenshots:
                editor.evaluate('e=>e.scrollTop=0')
                page.screenshot(path=screenshots / ('po-'+str(label)+'.png'))

        layout('panel')
        editor.get_by_role('button', name='Expand editor to full screen').click()
        layout('full')
        editor.get_by_role('button', name='Collapse parts catalog').click()
        layout('no-catalog')
        for width in (925, 820, 740, 625, 570, 430, 390, 350, 320):
            page.set_viewport_size(dict(width=width, height=880))
            layout(width)
        for summary in form.locator('.upo-options summary').all():
            summary.click()
        layout('phone-details')
        expect(form.locator('#upoLines .pds-po-matches:visible')).to_have_count(0)
        rows.first.get_by_role('button', name='Remove line').click()
        expect(rows).to_have_count(1)
        expect(form.locator('#upoTotal')).to_have_text('$21.90')
        assert not errors, errors
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER, check)
