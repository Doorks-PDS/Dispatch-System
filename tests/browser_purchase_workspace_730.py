"""Search for estimates and use the parts catalog in both PDS purchase order editors."""
import json

from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context(viewport={'width': 1400, 'height': 900})
        api = context.request

        def post(path, payload):
            reply = api.post(base + path, data=payload)
            assert reply.ok, (path, reply.text())
            return reply.json()

        post('/auth/login', dict(username='documentqa', password=TEST_PASSWORD))
        post('/auth/login-pin', dict(pin=TEST_PIN))
        supplier = post('/pds-purchase-orders/suppliers', {'data': {'name': 'Fixture Supply'}})['item']
        for code in ('AX-49', 'AX-50'):
            post('/data/parts', dict(part_number=code, description='Fixture sensor '+code, price=75,
                                    supplier=supplier['name'], supplier_id=supplier['id'], supplier_rate=28))
        job = post('/calendar/jobs', dict(kind='dispatch', date='2026-12-08', customer='Order Fixture', address='60 Test Avenue'))['job']
        material = dict(kind='part', code='AX-49', qty=2, rate=75, description='Fixture sensor')
        post('/documents/estimate', dict(number='RE09730', customer=job['customer'], job_id=job['id'],
                                         job_number=job['job_number'], items=[material,dict(kind='labor',rate=235,qty=1)]))
        post('/documents/estimate', dict(number='RE09731', customer='Separate sale', address='90 Test Street', items=[material]))
        page = context.new_page()
        page.set_default_timeout(9000)
        errors=[]
        page.on('pageerror', lambda error:errors.append(str(error)))
        page.goto(base+'/ui')
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        open_blank_document(page,'purchase_order')
        editor=page.locator('#upoEditor:visible')
        form=editor.locator('#upoForm')
        catalog=editor.get_by_role('complementary',name='Parts catalog')
        search=form.locator('#upoEstimateSearch')
        expect(catalog).to_be_visible()
        search.fill('90 Test')
        expect(form.locator('#upoEstimateResults button')).to_have_count(1)
        expect(form.locator('#upoEstimateResults button')).to_contain_text('RE09731 · Separate sale · 90 Test Street · 1 part line')
        expect(form.locator('#upoEstimateResults button')).to_contain_text('Not approved')
        search.fill('RE09730')
        result=form.locator('#upoEstimateResults button')
        expect(result).to_contain_text('Order Fixture · 60 Test Avenue · 1 part line')
        result.click()
        expect(form.locator('#upoLines [data-key=item]')).to_have_value('')
        form.locator('#upoUseEstimate').click()
        expect(form.locator('[name=work_order_number]')).to_have_value(job['job_number'])
        expect(form.locator('[name=service_address]')).to_have_value('60 Test Avenue')
        expect(form.get_by_placeholder('Find or enter supplier')).to_have_value('Fixture Supply')
        expect(form.locator('#upoUseEstimate')).to_be_disabled()
        expect(form.locator('#upoLines [data-key=rate]')).to_have_value('28')
        expect(form.locator('#upoLines [data-key=quantity]')).to_have_value('2')
        catalog.get_by_role('searchbox').fill('AX-50')
        catalog.get_by_role('button',name='Add AX-50 to purchase order').click()
        expect(form.locator('#upoTotal')).to_have_text('$84.00')
        editor.get_by_role('button',name='Expand editor to full screen').click()
        expect(catalog).to_be_visible()
        catalog.get_by_role('button',name='Collapse parts catalog').click()
        expect(catalog).to_be_hidden()
        editor.get_by_role('button',name='Parts catalog',exact=True).click()
        expect(catalog).to_be_visible()
        if screenshots: editor.screenshot(path=screenshots/'purchase-workspace.png')
        form.get_by_role('button',name='Save Purchase Order').click()
        expect(editor).to_have_count(0)
        orders=api.get(base+'/pds-purchase-orders').json()['items']
        order,=[item for item in orders if item['job_id']==job['id']]
        lines=json.loads(order['line_items'])
        assert order['supplier_id']==supplier['id'] and [(row['item'],row['quantity']) for row in lines]==[('AX-49',2),('AX-50',1)]
        page.locator('.drawer').last.locator('.drawer-close').click()
        page.locator('#upoEdit').click()
        expect(form.locator('#upoTotal')).to_have_text('$84.00')
        form.locator('#upoCancel').click()
        page.goto(base+'/ui')
        page.locator('#navAllJobs').evaluate('b=>b.click()')
        page.locator('.jobrow').filter(has_text='Order Fixture').first.click()
        page.locator('.drawer').last.get_by_role('button',name='Purchase Order',exact=True).click()
        expect(form.locator('#upoEstimateSelected')).to_contain_text('RE09730 · Order Fixture · 60 Test Avenue · 1 part line · This job')
        expect(form.locator('#upoUseEstimate')).to_be_enabled()
        expect(form.locator('#upoLines [data-key=item]')).to_have_value('')
        expect(catalog).to_be_visible()
        page.get_by_role('dialog',name='Order parts from an estimate?').get_by_role('button',name='No, start blank').click()
        page.set_viewport_size({'width':390,'height':844})
        catalog.get_by_role('button',name='Collapse parts catalog').click()
        editor.get_by_role('button',name='Parts catalog',exact=True).click()
        expect(catalog.get_by_role('button',name='+ New item')).to_be_visible()
        catalog.get_by_role('button',name='+ New item').click()
        new=page.get_by_role('dialog',name='✨ New Part or Service')
        for field,value in [('part_number','CAT-730'),('description','New catalog item'),('price','95'),('supplier_rate','38')]:
            new.locator('[name='+field+']').fill(value)
        new.get_by_role('button',name='Save & Use').click()
        expect(form.locator('#upoLines [data-key=item]')).to_have_value('CAT-730')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert not errors, errors
        browser.close()
        print('Verified estimate search, linked default, catalog, supplier cost, save/reopen, desktop and phone.')


if __name__=='__main__':
    run_fixture(SERVER,check)
