"""Exercise customer and item status, account choices and refresh using isolated storage."""
from browser_quickbooks_batch_680 import ENV, SEED, expect, run_fixture, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN

DATA = """
from app.routers.data import _parts_path
_parts_path(req).write_text(json.dumps(dict(items=[
    dict(id='a',part_number='Threshold 6',description='Threshold',price=100,supplier_rate=40),
    dict(id='b',part_number='Threshold 8',description='Threshold',price=110,supplier_rate=50),
    dict(id='c',part_number='Closer service',item_type='service',description='Labor',price=130)
])))
record['item_catalog']['account_examples']=[dict(income='Sales',expense='COGS',count=5)]
connector._store(connector._path(req),record)
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1200, 'height': 850})
        api = ctx.request
        route = base + '/pds-quickbooks/desktop/masters'
        assert api.get(route + '?history_only=true').status in (401, 403)
        assert api.post(route, data=dict(kind='customers',local='a',name='Example',revision='0'*64,confirm=True)).status in (401, 403)
        assert api.post(base + '/auth/login', data={'username': 'documentqa', 'password': TEST_PASSWORD}).ok
        assert api.post(base + '/auth/login-pin', data={'pin': TEST_PIN}).ok
        page = ctx.new_page()
        page.set_default_timeout(7500)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(base + '/ui')
        page.get_by_role('button', name='QuickBooks Hub', exact=False).first.click()
        page.locator('[data-qbh-setup]').click()
        page.get_by_role('button', name='New records', exact=True).click()
        host = page.locator('#qbhNewRecord')
        def field(name):
            return host.locator('[data-' + name + ']')
        expect(field('queue-status')).to_contain_text('No recent record')
        page.set_viewport_size(dict(width=390,height=850))
        field('kind').select_option('parts')
        field('term').fill('Threshold')
        field('search').get_by_role('button').click()
        field('results').get_by_text('Review', exact=True).first.click()
        expect(field('part-type')).to_have_value('non_inventory')
        expect(field('asset')).not_to_be_visible()
        expect(field('income')).to_have_value('Sales')
        expect(field('expense')).to_have_value('COGS')
        field('part-type').select_option('inventory')
        expect(field('asset')).to_be_visible()
        expect(field('income')).to_have_value('')
        field('part-type').select_option('non_inventory')
        field('approve').click()
        expect(field('recent')).to_contain_text('Saved in Doorks')
        expect(field('recent')).to_contain_text('Queued ')
        assert api.get(route+'?history_only=true').json()['items'] == []
        field('results').get_by_text('Review', exact=True).click()
        field('expense').fill('COGS override')
        # Emulate the next Desktop receipt without contacting a business or sending a write.
        def received(route):
            original = route.fetch()
            data = original.json()
            data['recent'][0].update(state='created', list_id='QB-EXAMPLE',
                received_at='2026-12-15T14:05:00+00:00', detail='Item confirmed.')
            route.fulfill(response=original, json=data)
        page.route('**/desktop/masters?*history_only=true', received)
        expect(field('recent')).to_contain_text('Created in QuickBooks', timeout=12000)
        expect(field('recent')).to_contain_text('QB-EXAMPLE')
        expect(field('find-status')).to_contain_text('Item confirmed.')
        expect(field('expense')).to_have_value('COGS override')
        page.unroute('**/desktop/masters?*history_only=true', received)
        field('auto').locator('summary').click()
        field('auto-enable').check()
        expect(field('auto-income')).to_have_value('Sales')
        expect(field('auto-expense')).to_have_value('COGS')
        field('auto-type').select_option('inventory')
        field('auto-income').fill('Inventory sales')
        field('auto-expense').fill('Cost of Sales')
        field('auto-asset').fill('Stock')
        field('auto-save').click()
        expect(field('auto-status')).to_have_text('Automatic sync is on.')
        field('search').get_by_role('button').click()
        field('results').get_by_text('Review', exact=True).click()
        expect(field('part-type')).to_have_value('inventory')
        expect(field('asset')).to_have_value('Stock')
        field('term').fill('Closer service')
        field('search').get_by_role('button').click()
        field('results').get_by_text('Review', exact=True).click()
        expect(field('asset')).not_to_be_visible()
        expect(field('income')).to_have_value('Inventory sales')
        expect(field('expense')).to_have_value('')
        expect(host).not_to_contain_text('Invalid Date')
        assert host.evaluate('el=>el.scrollWidth <= el.clientWidth + 1')
        assert not errors, errors
        print('Verified new record workflow in isolated QuickBooks Hub.')
        browser.close()


if __name__ == '__main__':
    run_fixture(ENV + SERVER.replace('uvicorn.run', SEED + DATA + '\nuvicorn.run'), check)
